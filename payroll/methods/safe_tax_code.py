from django.utils.translation import gettext_lazy as _

"""
payroll.methods.safe_tax_code

Sandboxed evaluation of the user-supplied federal-tax formula stored on
``FilingStatus.python_code``.

Historically the ``python_code`` field was executed with a bare ``exec()`` and
only a couple of string replacements as "sanitisation". That allowed any user
able to create/edit a filing status to run arbitrary Python (and therefore OS
commands) on the server whenever a payslip was generated -- a CWE-94 code
injection / RCE.

This module replaces that with a dependency-free sandbox that:

* parses the code with :func:`ast.parse` and rejects any disallowed construct
  (imports, attribute access to dunders, calls to dangerous builtins, lambdas
  that reach into internals, etc.) *before* anything is executed;
* executes the validated code with ``__builtins__`` reduced to a tiny, safe
  allow-list (numeric/sequence helpers only);
* runs it in a process of its own with a limit for time and memory (see
  ``tax_formula_child.py``), so a formula can neither hold up nor bring down
  the server that generates the payslips;
* exposes a single :func:`validate_tax_code` entry point used at *save time*
  (so bad code is rejected before it is ever stored) and a
  :func:`run_tax_code` entry point used at *evaluation time* (defence in
  depth).

The sandbox is intentionally strict: the contract is simply that the code
defines ``calculate_federal_tax(yearly_income)`` returning a number. No
imports, file access, attribute introspection, or I/O are permitted.
"""

import ast
import builtins
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys

from payroll.methods.tax_formula_child import (  # noqa: F401 - MAX_* for callers
    ENTRY_POINT,
    MAX_ITERATIONS,
    MAX_POW_EXPONENT,
    TaxCodeValidationError,
    pack,
    unpack,
)

logger = logging.getLogger(__name__)

__all__ = [
    "PYTHON_FORMULAS_OFF_MESSAGE",
    "python_formulas_enabled",
    "same_formula",
    "TaxCodeValidationError",
    "TaxFormulaError",
    "TaxFormulaTimeout",
    "validate_tax_code",
    "run_tax_code",
    "run_tax_formula",
]

# The longest formula that is looked at.
MAX_CODE_LENGTH = 100_000

# Time for the process of a formula to start, on top of the time for the formula.
START_SECONDS = 10

PYTHON_FORMULAS_OFF_MESSAGE = _(
    "Python formulas are turned off on this server. Use tax slabs, or ask whoever "
    "runs Horilla to set HORILLA_ALLOW_PYTHON_TAX_FORMULAS=True."
)


def python_formulas_enabled() -> bool:
    """Whether new Python tax formulas may be created, saved or test-run.

    Gates *new* code only. Evaluating a formula that is already stored does not
    consult this, so switching it off cannot stop a payroll run.
    """
    from django.conf import settings

    return bool(getattr(settings, "HORILLA_ALLOW_PYTHON_TAX_FORMULAS", False))


def same_formula(first, second) -> bool:
    """Whether two formula texts are the same, ignoring line endings and the
    whitespace at either end. A browser submits a textarea with Windows line
    endings, so a formula re-saved untouched would otherwise look edited."""

    def normalise(text):
        return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()

    return normalise(first) == normalise(second)


class TaxFormulaTimeout(Exception):
    """Raised when a tax formula exceeds its execution time budget."""


class TaxFormulaError(Exception):
    """Raised when a tax formula was stopped or could not be run at all."""


# AST node types a tax formula may contain. Anything not listed here is
# rejected, so a construct nobody thought about is refused rather than allowed.
#
# This is an allow-list on purpose. The previous policy listed what was
# forbidden, which meant every newly discovered way around it needed another
# entry and the next one was always one report away. Classes, imports,
# global/nonlocal, async, generators/yield, ``with`` and ``match`` are simply
# absent: a federal-tax formula is arithmetic, branching and a loop over
# brackets.
_ALLOWED_NODES = (
    ast.Module,
    # Statements
    ast.FunctionDef,
    ast.Return,
    ast.Assign,
    ast.AugAssign,
    ast.AnnAssign,
    ast.If,
    ast.For,
    ast.While,
    ast.Break,
    ast.Continue,
    ast.Pass,
    ast.Expr,
    ast.Try,
    ast.ExceptHandler,
    ast.Raise,
    ast.Assert,
    ast.Delete,
    # Expressions
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.IfExp,
    ast.Call,
    ast.keyword,
    ast.Name,
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Set,
    ast.Dict,
    ast.Subscript,
    ast.Slice,
    ast.Starred,
    ast.Lambda,
    ast.NamedExpr,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.comprehension,
    ast.Attribute,  # further restricted to _ALLOWED_ATTRIBUTES below
    ast.arguments,
    ast.arg,
    # Contexts and operators carry no behaviour of their own.
    ast.expr_context,
    ast.operator,
    ast.unaryop,
    ast.boolop,
    ast.cmpop,
)

# The only attribute names a formula may use. Plain container methods: they
# cannot lead from a value to the interpreter, a frame, a module or a class.
# Attribute access is the one construct that reaches *from* a value *to*
# something else, so it is checked by name against this list rather than by
# looking for known-bad names (dunders, ``format``, frame and generator
# internals, and whatever turns up next).
_ALLOWED_ATTRIBUTES = frozenset(
    {
        "append",
        "extend",
        "insert",
        "pop",
        "get",
        "items",
        "keys",
        "values",
        "update",
        "setdefault",
        "copy",
        "count",
        "index",
        "sort",
        "reverse",
    }
)

# Names that must never appear as identifiers, calls, or string-built
# attribute lookups -- these are the classic sandbox-escape primitives.
_FORBIDDEN_NAMES = frozenset(
    {
        "exec",
        "eval",
        "compile",
        "open",
        "__import__",
        "input",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "hasattr",
        "breakpoint",
        "memoryview",
        "classmethod",
        "staticmethod",
        "super",
        "type",
        "object",
    }
)

_DUNDER_IN_STRING = re.compile(r"__\w+__")


class _PolicyVisitor(ast.NodeVisitor):
    """Walks the parsed AST and records any policy violation."""

    def __init__(self):
        self.errors = []

    def _fail(self, node, message):
        lineno = getattr(node, "lineno", "?")
        self.errors.append(f"line {lineno}: {message}")

    def generic_visit(self, node):
        if not isinstance(node, _ALLOWED_NODES):
            self._fail(
                node,
                f"{type(node).__name__} is not allowed in tax code "
                "(only arithmetic, branching, loops and simple functions).",
            )
            return
        super().generic_visit(node)

    def visit_FunctionDef(self, node):
        if node.name.startswith("__"):
            self._fail(node, f"function name '{node.name}' is not allowed.")
        # Decorators and return annotations run arbitrary expressions at
        # definition time; a tax formula needs neither.
        if node.decorator_list:
            self._fail(node, "decorators are not allowed in tax code.")
        self.generic_visit(node)

    def visit_arg(self, node):
        if node.arg.startswith("__"):
            self._fail(node, f"argument name '{node.arg}' is not allowed.")
        self.generic_visit(node)

    def visit_Attribute(self, node):
        # Attribute access is checked against a short allow-list of plain
        # container methods. Everything else -- dunders, str.format, frame and
        # generator internals, module members -- is refused by name, not by
        # being on a list of known-bad names.
        if node.attr not in _ALLOWED_ATTRIBUTES:
            self._fail(node, f"attribute '.{node.attr}' is not allowed in tax code.")
        # Assigning to or deleting an attribute is never needed.
        if not isinstance(node.ctx, ast.Load):
            self._fail(node, "assigning to an attribute is not allowed in tax code.")
        self.generic_visit(node)

    def visit_Constant(self, node):
        # str.format()/format_map() walk attributes named inside the *string*
        # ("{0.__class__.__subclasses__}".format(x)), which visit_Attribute
        # never sees. Refuse any string constant that spells a dunder.
        if isinstance(node.value, str) and _DUNDER_IN_STRING.search(node.value):
            self._fail(node, "dunder names are not allowed inside string literals.")
        self.generic_visit(node)

    def visit_Name(self, node):
        if node.id in _FORBIDDEN_NAMES:
            self._fail(node, f"use of '{node.id}' is not allowed.")
        if node.id.startswith("__") and node.id.endswith("__"):
            self._fail(node, f"use of dunder name '{node.id}' is not allowed.")
        self.generic_visit(node)


def _check(code: str):
    """Parse ``code`` and return the parsed module, raising on any violation."""
    if not isinstance(code, str) or not code.strip():
        raise TaxCodeValidationError(_("Tax code is empty."))
    if len(code) > MAX_CODE_LENGTH:
        raise TaxCodeValidationError(
            f"Tax code is longer than {MAX_CODE_LENGTH:,} characters."
        )

    visitor = _PolicyVisitor()
    try:
        tree = ast.parse(code, mode="exec")
        visitor.visit(tree)
    except (SyntaxError, ValueError) as exc:
        raise TaxCodeValidationError(f"Syntax error in tax code: {exc}") from exc
    except (RecursionError, MemoryError) as exc:
        raise TaxCodeValidationError("Tax code is nested too deeply.") from exc
    if visitor.errors:
        raise TaxCodeValidationError(
            "Tax code rejected by sandbox policy:\n  " + "\n  ".join(visitor.errors)
        )

    defines_entry = any(
        isinstance(node, ast.FunctionDef) and node.name == ENTRY_POINT
        for node in tree.body
    )
    if not defines_entry:
        raise TaxCodeValidationError(
            f"Tax code must define a top-level function '{ENTRY_POINT}(yearly_income)'."
        )

    return tree


def validate_tax_code(code: str) -> None:
    """Validate user-supplied tax code without executing it.

    Use this at *save time*. Raises :class:`TaxCodeValidationError` describing
    every policy violation found, or returns ``None`` if the code is safe.
    """
    _check(code)


_CHILD = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "tax_formula_child.py"
)

# The signals that end a process at its time limit.
_TIME_IS_UP = {
    int(getattr(signal, name))
    for name in ("SIGALRM", "SIGXCPU")
    if hasattr(signal, name)
}


def _python():
    """The Python to start. Some servers are a program of their own that embeds it."""
    names = ("python3", "python")
    if os.path.basename(sys.executable or "").lower().startswith("python"):
        return sys.executable
    folder = "Scripts" if os.name == "nt" else "bin"
    for name in names:
        found = shutil.which(name, path=os.path.join(sys.prefix, folder))
        if found:
            return found
    return next(filter(None, map(shutil.which, names)), None)


def _formula_error(name, text):
    """The exception a formula raised in its process, for the caller."""
    if name == TaxCodeValidationError.__name__:
        return TaxCodeValidationError(text)
    if name == "MemoryError":
        return TaxFormulaError("The formula needs more memory than it may use.")
    kind = getattr(builtins, name, None)
    if (
        isinstance(kind, type)
        and issubclass(kind, Exception)
        and not issubclass(kind, (OSError, UnicodeError, ExceptionGroup))
    ):
        return kind(text)
    return TaxFormulaError(f"{name}: {text}")


def run_tax_formula(code: str, yearly_income, timeout: float | None = None):
    """Validate, sandbox-execute, and call the tax formula under a time limit.

    Returns the numeric result of ``calculate_federal_tax(yearly_income)``.
    Raises :class:`TaxCodeValidationError` if the code violates the sandbox
    policy, :class:`TaxFormulaTimeout` if it does not finish within ``timeout``
    seconds (HORILLA_TAX_FORMULA_SECONDS), :class:`TaxFormulaError` if it was
    stopped for another reason, or whatever the formula itself raised.

    The AST allow-list above bounds what the code may *reach*, but nothing in
    it bounds how long the code may *run* or how much memory it takes. A thread
    cannot be stopped inside one long calculation, and it holds up every other
    request of the server meanwhile. So the formula runs in a process of its
    own, which the operating system ends at the limit.

    The process is a new Python that runs ``tax_formula_child.py``. It is not a
    copy of this one: copying a server that has threads can lock up, and the
    copy would hold its settings and database connections.
    """
    from django.conf import settings

    _check(code)
    seconds = settings.HORILLA_TAX_FORMULA_SECONDS if timeout is None else timeout
    order = json.dumps(
        {
            "code": code,
            "income": pack(yearly_income),
            "seconds": seconds,
            "memory_mb": settings.HORILLA_TAX_FORMULA_MEMORY_MB,
        }
    )
    too_slow = TaxFormulaTimeout(
        f"Tax formula did not finish within {seconds}s and was stopped."
    )
    python = _python()
    if not python:
        raise TaxFormulaError("No Python was found to run the formula with.")
    try:
        done = subprocess.run(
            # Isolated, and without the packages of the server.
            [python, "-I", "-S", _CHILD],
            input=order.encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            # Windows cannot start a program without its own folder.
            env={k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ},
            timeout=seconds + START_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise too_slow from None
    except OSError as exc:
        logger.exception("The process for a tax formula could not be started")
        raise TaxFormulaError("The formula could not be started.") from exc

    if -done.returncode in _TIME_IS_UP:
        raise too_slow
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        logger.error("A tax formula ended with code %s", done.returncode)
        raise TaxFormulaError("The formula was stopped before it finished.") from None
    if "error" in answer:
        raise _formula_error(answer["error"], answer["text"])
    return unpack(answer["result"])


def run_tax_code(code: str, yearly_income):
    """Backwards-compatible alias for :func:`run_tax_formula`.

    Deliberately delegates rather than keeping its own untimed ``exec``: an
    unbounded runner that still exists is one a caller can still reach, and
    this one was reachable from ``tax_calc.calculate_taxable_amount`` on every
    payslip. There is now no code path that executes a formula without a
    timeout.
    """
    return run_tax_formula(code, yearly_income)
