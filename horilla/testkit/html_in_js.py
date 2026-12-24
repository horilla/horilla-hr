"""Find values that JavaScript writes into HTML without escaping.

Used by ``horilla/tests/security/test_release_a_wp4_html_in_javascript.py``. It reads the
inline scripts and event attributes of the templates and the first-party ``.js`` files, and
reports every value that is placed inside a string of HTML and is not known to be harmless:

* ``${value}`` inside a template literal that holds HTML;
* ``'<b>' + value + '</b>'``;
* a value given to ``innerHTML``, ``.html()``, ``insertAdjacentHTML()`` and the like, when it
  is built on the spot from something other than HTML text.

Harmless means: wrapped in ``escHtml()``, a number or a comparison, a literal, a choice
between harmless values, a list joined from harmless pieces, or a name that is only ever given
harmless values in the same file.

This is a reader, not a JavaScript engine. It does not follow a value from one file to another.
"""

import re
from collections import namedtuple

Tok = namedtuple("Tok", "kind start end text parts")
# kind: word, num, str, tpl, regex, op, group

DJANGO = re.compile(r"\{%.*?%\}|\{\{.*?\}\}|\{#[^\n]*?#\}", re.DOTALL)
COMMENT_BLOCK = re.compile(
    r"\{%\s*comment(?:\s[^%]*)?%\}.*?\{%\s*endcomment\s*%\}", re.DOTALL
)
WORD = re.compile(r"[A-Za-z_$\u00a1-\uffff][\w$\u00a1-\uffff]*")
NUM = re.compile(r"(?:0[xX][\da-fA-F]+|\d[\d_]*\.?\d*(?:[eE][+-]?\d+)?|\.\d+)n?")
OPS = re.compile(
    r"=>|\.\.\.|===|!==|\*\*=|<<=|>>=|&&=|\|\|=|\?\?=|==|!=|<=|>=|&&|\|\||\?\?|"
    r"\?\.(?!\d)|\+\+|--|\+=|-=|\*=|/=|%=|\*\*|<<|>>|[-+*/%&|^!~?:=<>.,;@#\\]"
)
TAG = re.compile(r"</?[a-zA-Z!]")
OPEN = {"(": ")", "[": "]", "{": "}"}
KEYWORDS_BEFORE_REGEX = {
    "return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else",
    "do", "instanceof",
}  # fmt: skip
DJANGO_VALUE = "DJANGO"


def hide_django(text):
    """Same length, same lines: a template tag becomes blanks, a value becomes a word."""

    def hidden(match):
        tag = match.group(0)
        if tag.startswith("{{"):
            return DJANGO_VALUE[: len(tag)] + re.sub(
                r"[^\n]", "_", tag[len(DJANGO_VALUE) :]
            )
        return re.sub(r"[^\n]", " ", tag)

    text = COMMENT_BLOCK.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    return DJANGO.sub(hidden, text)


class Lexer:
    def __init__(self, code):
        self.code = code
        self.i = 0

    def tokens(self, closer=None):
        code, out = self.code, []
        n = len(code)
        while self.i < n:
            c = code[self.i]
            start = self.i
            if c.isspace():
                self.i += 1
            elif code.startswith("//", start) or code.startswith("<!--", start):
                end = code.find("\n", start)
                self.i = n if end < 0 else end
            elif code.startswith("/*", start):
                end = code.find("*/", start)
                self.i = n if end < 0 else end + 2
            elif c in "'\"":
                self._string(c)
                out.append(Tok("str", start, self.i, code[start : self.i], None))
            elif c == "`":
                out.append(self._template())
            elif c in OPEN:
                self.i += 1
                inner = self.tokens(OPEN[c])
                out.append(Tok("group", start, self.i, c, inner))
            elif c in ")]}":
                self.i += 1
                if c == closer:
                    return out
                # A closer that does not match: {% if %}/{% else %} branches can open a
                # bracket twice. Leave the innermost group only for its own closer.
                if closer is not None:
                    self.i = start
                    return out
            elif c == "/" and self._regex_allowed(out):
                match = re.compile(
                    r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*"
                ).match(code, start)
                if match:
                    self.i = match.end()
                    out.append(Tok("regex", start, self.i, match.group(0), None))
                else:
                    self.i += 1
                    out.append(Tok("op", start, self.i, c, None))
            else:
                for kind, pattern in (("num", NUM), ("word", WORD), ("op", OPS)):
                    match = pattern.match(code, start)
                    if match:
                        self.i = match.end()
                        out.append(Tok(kind, start, self.i, match.group(0), None))
                        break
                else:
                    self.i += 1
        return out

    @staticmethod
    def _regex_allowed(out):
        if not out:
            return True
        last = out[-1]
        if last.kind == "op":
            return last.text not in ("++", "--")
        return last.kind == "word" and last.text in KEYWORDS_BEFORE_REGEX

    def _string(self, quote):
        code, n = self.code, len(self.code)
        self.i += 1
        while self.i < n:
            c = code[self.i]
            if c == "\\":
                self.i += 2
                continue
            self.i += 1
            if c == quote or c == "\n":
                return

    def _template(self):
        code, n = self.code, len(self.code)
        start = self.i
        self.i += 1
        text, values = [], []
        piece = self.i
        while self.i < n:
            c = code[self.i]
            if c == "\\":
                self.i += 2
            elif c == "`":
                text.append(code[piece : self.i])
                self.i += 1
                break
            elif code.startswith("${", self.i):
                text.append(code[piece : self.i])
                at = self.i
                self.i += 2
                values.append((at, self.tokens("}")))
                piece = self.i
            else:
                self.i += 1
        return Tok("tpl", start, self.i, "\0".join(text), values)


def lex(code):
    lexer = Lexer(code)
    out = []
    while lexer.i < len(code):
        before = lexer.i
        out += lexer.tokens()
        if lexer.i == before:
            lexer.i += 1
    return out


def split(tokens, ops):
    parts, current = [], []
    for tok in tokens:
        if tok.kind == "op" and tok.text in ops:
            parts.append(current)
            current = []
        else:
            current.append(tok)
    parts.append(current)
    return parts


def is_op(tok, *texts):
    return tok.kind == "op" and tok.text in texts


def is_word(tok, *texts):
    return tok.kind == "word" and tok.text in texts


def is_group(tok, bracket):
    return tok.kind == "group" and tok.text == bracket


STATEMENT_WORDS = {
    "return", "const", "let", "var", "if", "else", "for", "while", "function", "case",
    "throw", "break", "continue", "do", "switch", "try", "catch", "finally", "class",
}  # fmt: skip


def ends_operand(tok):
    return tok.kind in ("num", "str", "tpl", "regex", "group") or (
        tok.kind == "word" and tok.text not in KEYWORDS_BEFORE_REGEX
    )


def segments(tokens, code):
    """Split a run of tokens into expressions: at , ; = and at ends of statements."""
    current = []
    for index, tok in enumerate(tokens):
        cut = is_op(
            tok,
            *(
                ",",
                ";",
                "=",
                "+=",
                "=>",
                ":",
                "||=",
                "??=",
                "&&=",
                "?",
                "||",
                "&&",
                "??",
            ),
        ) or (tok.kind == "word" and tok.text in STATEMENT_WORDS)
        if cut:
            yield current
            current = []
            continue
        if (
            current
            and ends_operand(current[-1])
            and tok.kind in ("word", "num", "str", "tpl")
        ):
            yield current
            current = []
        current.append(tok)
    yield current


# Functions whose result cannot carry markup, or that escape it.
SAFE_CALLS = {
    "escHtml", "encodeURIComponent", "Number", "parseInt", "parseFloat", "Boolean",
    "gettext", "ngettext", "pgettext",
}  # fmt: skip
SAFE_METHODS = {"toFixed", "indexOf", "getTime", "getFullYear", "getMonth", "getDate"}
# These cannot add markup to a harmless value.
SAME_TEXT_METHODS = {
    "trim", "toUpperCase", "toLowerCase", "slice", "charAt", "repeat", "toLocaleString",
    "padStart",
}  # fmt: skip
SAFE_WORDS = {"true", "false", "null", "undefined", "NaN", "i", "j", "idx", "index"}
NUMBER_OPS = {"-", "*", "/", "%", "**", "<", ">", "<=", ">=", "==", "===", "!=", "!=="}


class File:
    """One script: knows which names only ever hold harmless text."""

    def __init__(self, code, allowed=()):
        self.code = code
        self.tokens = lex(code)
        self.allowed = set(allowed)
        self.values = {}  # name -> list of token lists (None: a value we cannot see)
        self.returns = {}  # function name -> list of token lists
        self._judging = set()
        self._collect(self.tokens)

    # -- names -----------------------------------------------------------------

    def _unknown(self, tokens):
        for tok in tokens:
            if tok.kind == "word":
                self.values.setdefault(tok.text, []).append(None)
            elif tok.kind == "group":
                self._unknown(tok.parts)

    def _params(self, group):
        for param in split(group.parts, {","}):
            self._unknown(split(param, {"="})[0])

    @staticmethod
    def _expression(tokens, at):
        """Tokens of the expression that starts at ``at``."""
        out = []
        for tok in tokens[at:]:
            if is_op(tok, ",", ";") or (
                tok.kind == "word" and tok.text in STATEMENT_WORDS - {"function"}
            ):
                break
            if (
                out
                and ends_operand(out[-1])
                and tok.kind in ("word", "num", "str", "tpl")
                and not is_word(out[-1], "function", "async", "new", "await")
                and not is_word(tok, "in", "of", "instanceof")
                and not is_group(out[-1], "(") | is_word(tok, "function")
            ):
                break
            if out and is_group(out[-1], "(") and tok.kind == "word":
                break
            out.append(tok)
        return out

    def _collect(self, tokens):
        for index, tok in enumerate(tokens):
            after = tokens[index + 1] if index + 1 < len(tokens) else None
            before = tokens[index - 1] if index else None
            if tok.kind == "group":
                self._collect(tok.parts)
                if after is not None and is_op(after, "=>"):
                    self._params(tok)
            elif tok.kind == "tpl":
                for _, value in tok.parts:
                    self._collect(value)
            elif is_word(tok, "function"):
                name = None
                rest = tokens[index + 1 : index + 5]
                if rest and rest[0].kind == "word":
                    name, rest = rest[0].text, rest[1:]
                if rest and is_group(rest[0], "("):
                    self._params(rest[0])
                    if name and len(rest) > 1 and is_group(rest[1], "{"):
                        self.returns.setdefault(name, []).extend(
                            self._returned(rest[1].parts)
                        )
            elif is_word(tok, "catch") and after is not None and after.kind == "group":
                self._params(after)
            elif tok.kind == "word" and after is not None and is_op(after, "=>"):
                self._unknown([tok])
            elif is_word(tok, "const", "let", "var") and after is not None:
                if after.kind == "group":
                    self._unknown(after.parts)
                elif index + 2 < len(tokens) and is_word(tokens[index + 2], "of", "in"):
                    self._unknown([after])
            elif (
                tok.kind == "word"
                and after is not None
                and is_op(after, "=", "+=", "||=", "??=")
                and not (before is not None and is_op(before, ".", "?."))
            ):
                value = self._expression(tokens, index + 2)
                body = self._function_returns(value)
                if body is not None:
                    self.returns.setdefault(tok.text, []).extend(body)
                    self.values.setdefault(tok.text, []).append(None)
                else:
                    self.values.setdefault(tok.text, []).append(value)

    def _returned(self, tokens):
        """Expressions returned by a function body, nested functions left out."""
        out, skip = [], False
        for index, tok in enumerate(tokens):
            if is_word(tok, "return"):
                out.append(self._expression(tokens, index + 1))
            elif is_word(tok, "function") or is_op(tok, "=>"):
                skip = True
            elif is_group(tok, "{"):
                if not skip:
                    out += self._returned(tok.parts)
                skip = False
            elif is_op(tok, ";", ","):
                skip = False
        return out

    def _function_returns(self, value):
        """What a function expression returns, or None when ``value`` is no function."""
        value = [t for t in value if not is_word(t, "async")]
        for index, tok in enumerate(value[:3]):
            if is_op(tok, "=>") and index == 1:
                body = value[2:]
                if len(body) == 1 and is_group(body[0], "{"):
                    return self._returned(body[0].parts)
                return [body]
        if value and is_word(value[0], "function"):
            for tok in value[1:4]:
                if is_group(tok, "{"):
                    return self._returned(tok.parts)
        return None

    # -- is it harmless? ---------------------------------------------------------

    def safe(self, tokens):
        tokens = [t for t in tokens if not is_op(t, ";")]
        if not tokens:
            return True
        if self.code[tokens[0].start : tokens[-1].end].strip() in self.allowed:
            return True
        question = next((k for k, t in enumerate(tokens) if is_op(t, "?")), None)
        if question is not None:
            depth, colon = 0, None
            for k in range(question + 1, len(tokens)):
                if is_op(tokens[k], "?"):
                    depth += 1
                elif is_op(tokens[k], ":"):
                    if depth == 0:
                        colon = k
                        break
                    depth -= 1
            if colon is None:
                return False
            return self.safe(tokens[question + 1 : colon]) and self.safe(
                tokens[colon + 1 :]
            )
        for ops in ({"||", "??"}, {"&&"}):
            parts = split(tokens, ops)
            if len(parts) > 1:
                parts = parts[1:] if "&&" in ops else parts
                return all(self.safe(p) for p in parts)
        if any(t.kind == "op" and t.text in NUMBER_OPS for t in tokens):
            if not any(is_op(t, "+") for t in tokens):
                return True
        parts = split(tokens, {"+"})
        if len(parts) > 1:
            return all(self.safe(p) for p in parts)
        if is_op(tokens[0], "!", "-", "++", "--"):
            return True
        if is_word(tokens[0], "typeof", "await", "new"):
            return is_word(tokens[0], "typeof")
        if len(tokens) == 1:
            return self._safe_atom(tokens[0])
        return self._safe_chain(tokens)

    def _safe_atom(self, tok):
        if tok.kind in ("num", "str", "regex"):
            return True
        if tok.kind == "tpl":
            if TAG.search(tok.text):
                return True  # its own values are looked at where it stands
            return all(self.safe(value) for _, value in tok.parts)
        if is_group(tok, "("):
            return self.safe(split(tok.parts, {","})[-1])
        if tok.kind == "word":
            return self._safe_name(tok.text, self.values)
        return False

    def _safe_name(self, name, where):
        if name.startswith(DJANGO_VALUE) or name in SAFE_WORDS or name in self.allowed:
            return True
        values = where.get(name)
        if not values:
            return False
        if name in self._judging:
            return True  # html = html + ...
        self._judging.add(name)
        try:
            return all(value is not None and self.safe(value) for value in values)
        finally:
            self._judging.discard(name)

    def _safe_callback(self, group):
        args = split(group.parts, {","})
        value = group.parts
        returns = self._function_returns(value)
        if returns is None:
            if len(args) == 1 and len(args[0]) == 1 and args[0][0].kind == "word":
                name = args[0][0].text
                return name in SAFE_CALLS or self._safe_name(name, self.returns)
            return False
        return all(self.safe(r) for r in returns)

    def _safe_chain(self, tokens):
        last = tokens[-1]
        if is_word(last, "length", "size") and is_op(tokens[-2], ".", "?."):
            return True
        if is_group(last, "[") and is_group(tokens[0], "{"):
            # { a: '..', b: '..' }[key]
            return all(
                self.safe(split(entry, {":"})[-1])
                for entry in split(tokens[0].parts, {","})
            )
        if not is_group(last, "("):
            return False
        chain = tokens[:-1]
        if not chain or chain[-1].kind != "word":
            return False
        name = chain[-1].text
        if len(chain) == 1:
            return (
                name in SAFE_CALLS
                or name in self.allowed
                or self._safe_name(name, self.returns)
            )
        if not is_op(chain[-2], ".", "?."):
            return False
        if is_word(chain[0], "Math") or name in SAFE_METHODS:
            return True
        subject = chain[:-2]
        if name in SAME_TEXT_METHODS:
            return self.safe(subject)
        if name in ("replace", "replaceAll"):
            return self.safe(subject) and self.safe(split(last.parts, {","})[-1])
        if name in ("filter", "reverse", "concat"):
            return self._safe_list(subject)
        if name == "join":
            return self.safe(last.parts) and self._safe_list(subject)
        return False

    def _safe_list(self, tokens):
        if not tokens:
            return False
        last = tokens[-1]
        if len(tokens) == 1:
            if is_group(last, "["):
                return all(self.safe(p) for p in split(last.parts, {","}))
            return False
        if is_group(last, "(") and tokens[-2].kind == "word":
            name = tokens[-2].text
            if name in ("map", "from", "flatMap"):
                parts = last.parts
                if name == "from":
                    pieces = split(parts, {","})
                    if len(pieces) < 2:
                        return False
                    parts = parts[len(pieces[0]) + 1 :]
                return self._safe_callback(
                    Tok("group", last.start, last.end, "(", parts)
                )
            if name in ("slice", "filter", "reverse", "sort"):
                return self._safe_list(tokens[:-3])
        return False

    # -- the report ----------------------------------------------------------------

    def problems(self):
        out = []
        self._scan(self.tokens, out)
        return sorted(set(out))

    def _report(self, out, kind, tokens, at=None):
        text = " ".join(self.code[tokens[0].start : tokens[-1].end].split())
        out.append((at if at is not None else tokens[0].start, kind, text))

    def _scan(self, tokens, out):
        for tok in tokens:
            if tok.kind == "group":
                self._scan(tok.parts, out)
            elif tok.kind == "tpl":
                html = TAG.search(tok.text)
                for at, value in tok.parts:
                    if html and value and not self.safe(value):
                        self._report(out, "value", value, at)
                    self._scan(value, out)
        self._scan_sums(tokens, out)
        self._scan_sinks(tokens, out)

    def _scan_sums(self, tokens, out):
        for segment in segments(tokens, self.code):
            parts = split(segment, {"+"})
            if len(parts) < 2:
                continue
            if any(
                t.kind in ("str", "tpl") and TAG.search(t.text)
                for p in parts
                if len(p) == 1
                for t in p
            ):
                for part in parts:
                    if part and not self.safe(part):
                        self._report(out, "sum", part)

    SINK_CALLS = {
        "html", "append", "prepend", "after", "before", "replaceWith", "insertAdjacentHTML",
        "write", "writeln", "createContextualFragment",
    }  # fmt: skip

    def _scan_sinks(self, tokens, out):
        for index, tok in enumerate(tokens):
            if (
                tok.kind != "word"
                or index == 0
                or not is_op(tokens[index - 1], ".", "?.")
            ):
                continue
            if index + 1 >= len(tokens):
                continue
            after = tokens[index + 1]
            if tok.text in ("innerHTML", "outerHTML") and is_op(after, "=", "+="):
                value = self._expression(tokens, index + 2)
            elif tok.text in self.SINK_CALLS and is_group(after, "("):
                args = split(after.parts, {","})
                value = args[-1] if tok.text == "insertAdjacentHTML" else args[0]
            else:
                continue
            if value and not self.safe(value):
                self._report(out, "sink:" + tok.text, value, tok.start)


# -- where the scripts are ---------------------------------------------------------

SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.DOTALL | re.IGNORECASE)
SCRIPT_TYPE = re.compile(r"""\btype\s*=\s*["']?([^"'\s>]*)""", re.IGNORECASE)
JAVASCRIPT_TYPES = {"", "text/javascript", "application/javascript", "module"}
EVENT = re.compile(
    r"""[\s"'](?:on[a-z]+|hx-on[:\w-]*|@[\w:.-]+|x-(?:data|init|html|text|on[:\w.-]*|bind[:\w.-]*|effect|show))\s*=\s*(["'])""",
    re.IGNORECASE,
)


def scripts(text, is_template=True):
    """(offset, code) of every piece of JavaScript in a file; Django tags still in place."""
    if not is_template:
        return [(0, text)]
    out = []
    hidden = COMMENT_BLOCK.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    hidden = re.sub(
        r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m.group(0)), hidden, flags=re.S
    )
    # `>` inside a tag's own Django code must not end the tag
    flat = DJANGO.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), hidden)
    for match in SCRIPT.finditer(flat):
        kind = SCRIPT_TYPE.search(match.group(1))
        if (kind.group(1).lower() if kind else "") in JAVASCRIPT_TYPES:
            out.append((match.start(2), hidden[match.start(2) : match.end(2)]))
    outside = SCRIPT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), flat)
    for match in EVENT.finditer(outside):
        end = outside.find(match.group(1), match.end())
        if end > 0:
            out.append((match.end(), hidden[match.end() : end]))
    return out


def problems_in(text, is_template=True, allowed=()):
    """(line, kind, code) for every value that reaches HTML without escaping."""
    out = []
    for offset, code in scripts(text, is_template):
        code = hide_django(code)
        for at, kind, found in File(code, allowed).problems():
            out.append((text.count("\n", 0, offset + at) + 1, kind, found))
    return sorted(set(out))
