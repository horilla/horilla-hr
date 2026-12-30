"""
The process that runs one tax formula.

``safe_tax_code.run_tax_formula`` checks the formula and starts this file with
a plain Python: no Django, no settings, no environment and no database
connection. It reads the formula and the income from its standard input, limits
its own time, memory and files, runs the formula and writes the answer. When a
limit is reached the operating system ends this process, and nothing else.

Only the standard library may be used here. The names below are also imported
by ``safe_tax_code``, so both sides have one set of rules.
"""

import json
import sys

# Ceiling on anything that can manufacture a long iteration. A tax formula
# walks a handful of brackets; nothing legitimate needs a million steps.
MAX_ITERATIONS = 1_000_000

# Largest exponent allowed to ``pow``. Big enough for any rate maths, small
# enough that the result cannot become a multi-megabyte integer.
MAX_POW_EXPONENT = 64

# The single required entry-point function.
ENTRY_POINT = "calculate_federal_tax"

# The longest text that is handed back.
MAX_TEXT = 2_000


class TaxCodeValidationError(ValueError):
    """Raised when user-supplied tax code violates the sandbox policy."""


def _guarded_range(*args):
    """``range`` that refuses to produce an absurd number of steps."""
    result = range(*args)
    if len(result) > MAX_ITERATIONS:
        raise TaxCodeValidationError(
            f"range() of {len(result):,} steps exceeds the {MAX_ITERATIONS:,} "
            "allowed in a tax formula."
        )
    return result


def _guarded_pow(base, exponent, *args):
    """``pow`` that refuses exponents big enough to be a memory bomb."""
    if isinstance(exponent, (int, float)) and abs(exponent) > MAX_POW_EXPONENT:
        raise TaxCodeValidationError(
            f"pow() exponent {exponent} exceeds the maximum of {MAX_POW_EXPONENT} "
            "allowed in a tax formula."
        )
    return pow(base, exponent, *args)


def _noop(*args, **kwargs):
    """Stand-in for the debug helpers of older templates, which print."""
    return None


# Builtins that are safe to expose to the formula. Deliberately minimal:
# numeric/sequence helpers only, nothing that touches the filesystem,
# imports, evaluation, or introspection.
SAFE_BUILTINS = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "sum": sum,
    "len": len,
    "range": _guarded_range,
    "float": float,
    "int": int,
    "bool": bool,
    "dict": dict,
    "list": list,
    "tuple": tuple,
    "set": set,
    "enumerate": enumerate,
    "sorted": sorted,
    "zip": zip,
    "map": map,
    "filter": filter,
    "pow": _guarded_pow,
    "divmod": divmod,
}


class OtherValue:
    """A result that is no number, text or None: only its text comes back."""

    def __init__(self, text):
        self.text = text

    def __repr__(self):
        return self.text


def pack(value):
    """A value as [kind, text], so that a number arrives exactly as it was."""
    if value is None:
        return ["none", ""]
    if isinstance(value, bool):
        return ["bool", "1" if value else ""]
    if isinstance(value, int):
        return ["int", str(int(value))]
    if isinstance(value, float):
        return ["float", repr(float(value))]
    if isinstance(value, str):
        return ["str", value[:MAX_TEXT]]
    if type(value).__name__ == "Decimal":
        return ["decimal", str(value)]
    return ["other", repr(value)[:MAX_TEXT]]


def unpack(packed):
    kind, text = packed
    if kind == "decimal":
        from decimal import Decimal

        return Decimal(text)
    return {
        "none": lambda _text: None,
        "bool": bool,
        "int": int,
        "float": float,
        "str": str,
    }.get(kind, OtherValue)(text)


def _limit_process(memory_mb, seconds):
    """Give up what a formula does not need. A system may not offer all of it."""
    try:
        import resource
    except ImportError:  # Windows
        return
    for name, most in (
        ("RLIMIT_AS", memory_mb * 1024 * 1024),
        # The timer is exact; this holds even if it were stopped.
        ("RLIMIT_CPU", int(seconds) + 2),
        ("RLIMIT_CORE", 0),
        ("RLIMIT_FSIZE", 0),
        ("RLIMIT_NPROC", 0),
        ("RLIMIT_NOFILE", 0),
    ):
        try:
            kind = getattr(resource, name)
            _soft, hard = resource.getrlimit(kind)
            if hard != resource.RLIM_INFINITY:
                most = min(most, hard)
            resource.setrlimit(kind, (most, most))
        except (AttributeError, ValueError, OSError):
            continue


def _start_timer(seconds):
    """The system ends this process after so many seconds, whatever it does."""
    import signal

    if hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
        signal.setitimer(signal.ITIMER_REAL, seconds)


def _evaluate(code, income):
    # The code was checked before it was sent here: no imports, no dunder names,
    # no attributes but those of plain containers.
    #
    # One namespace, deliberately: a function body looks up free names in the
    # globals, so a helper next to the entry point has to be there as well.
    names = {
        "__builtins__": dict(SAFE_BUILTINS),
        "print": _noop,
        "pass_print": _noop,
        "formated_result": _noop,
    }
    exec(compile(code, "<tax_code>", "exec"), names)  # noqa: S102 - see above
    function = names.get(ENTRY_POINT)
    if not callable(function):
        raise TaxCodeValidationError(
            f"Tax code did not define a callable '{ENTRY_POINT}'."
        )
    return function(income)


def main():
    order = json.loads(sys.stdin.buffer.read())
    income = unpack(order["income"])
    _start_timer(order["seconds"])
    # Last: no module can be opened after this.
    _limit_process(order["memory_mb"], order["seconds"])
    try:
        answer = {"result": pack(_evaluate(order["code"], income))}
    except Exception as error:  # noqa: BLE001 - the caller shows it
        first = error.args[0] if len(error.args) == 1 else None
        text = first if isinstance(first, str) else str(error)
        answer = {"error": type(error).__name__, "text": text[:MAX_TEXT]}
    sys.stdout.write(json.dumps(answer))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
