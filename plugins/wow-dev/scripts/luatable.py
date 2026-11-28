# /// script
# requires-python = ">=3.12"
# ///
"""Read and write the Lua table literals WoW saves in SavedVariables files.

Stdlib only; imported by deck.py, never run directly. A SavedVariables file is a list
of ``Name = <value>`` assignments whose values are table literals, so that is the subset
handled: tables, strings, numbers, booleans, nil, line and block comments.

A Lua table becomes a ``dict``. Array items get the integer keys 1..n, exactly as Lua
numbers them, so a round trip through ``loads``/``dumps`` keeps the structure.
"""

from __future__ import annotations

import re
from typing import Any

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<blockcomment>--\[(?P<bceq>=*)\[.*?\](?P=bceq)\])
  | (?P<comment>--[^\n]*)
  | (?P<longstring>\[(?P<lseq>=*)\[.*?\](?P=lseq)\])
  | (?P<string>"(?:[^"\\\n]|\\.|\\\n)*"|'(?:[^'\\\n]|\\.|\\\n)*')
  | (?P<number>0[xX][0-9a-fA-F]+|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<punct>[{}\[\]=,;()-])
    """,
    re.VERBOSE | re.DOTALL,
)

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


class LuaSyntaxError(ValueError):
    """Raised when the text is not a Lua table literal this module understands."""


def _unescape(body: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        nxt = body[i] if i < len(body) else ""
        if nxt in _ESCAPES:
            out.append(_ESCAPES[nxt])
            i += 1
        elif nxt.isdigit():
            j = i
            while j < len(body) and j < i + 3 and body[j].isdigit():
                j += 1
            out.append(chr(int(body[i:j])))
            i = j
        elif nxt == "z":
            i += 1
            while i < len(body) and body[i].isspace():
                i += 1
        else:
            out.append(nxt)
            i += 1
    return "".join(out)


def _tokens(text: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if m is None:
            snippet = text[pos : pos + 30].replace("\n", " ")
            raise LuaSyntaxError(f"unexpected text at offset {pos}: {snippet!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind in ("ws", "comment", "blockcomment"):
            continue
        # lastgroup names the innermost group; map the sub-groups back.
        if m.group("string") is not None:
            raw = m.group("string")
            out.append(("string", _unescape(raw[1:-1])))
        elif m.group("longstring") is not None:
            raw = m.group("longstring")
            level = len(m.group("lseq"))
            body = raw[level + 2 : len(raw) - level - 2]
            out.append(("string", body[1:] if body.startswith("\n") else body))
        elif m.group("number") is not None:
            raw = m.group("number")
            if raw.lower().startswith("0x"):
                out.append(("number", int(raw, 16)))
            elif re.fullmatch(r"\d+", raw):
                out.append(("number", int(raw)))
            else:
                out.append(("number", float(raw)))
        elif m.group("name") is not None:
            out.append(("name", m.group("name")))
        else:
            out.append(("punct", m.group("punct")))
    return out


class _Parser:
    def __init__(self, tokens: list[tuple[str, Any]]) -> None:
        self.tokens = tokens
        self.i = 0

    def peek(self) -> tuple[str, Any] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self) -> tuple[str, Any]:
        tok = self.peek()
        if tok is None:
            raise LuaSyntaxError("unexpected end of input")
        self.i += 1
        return tok

    def expect(self, value: str) -> None:
        kind, got = self.take()
        if kind != "punct" or got != value:
            raise LuaSyntaxError(f"expected {value!r}, got {got!r}")

    def at_punct(self, value: str) -> bool:
        tok = self.peek()
        return tok is not None and tok[0] == "punct" and tok[1] == value

    def value(self) -> Any:
        kind, val = self.take()
        if kind == "string" or kind == "number":
            return val
        if kind == "punct" and val == "-":
            nkind, nval = self.take()
            if nkind != "number":
                raise LuaSyntaxError("expected a number after '-'")
            return -nval
        if kind == "punct" and val == "{":
            return self.table()
        if kind == "name":
            if val == "true":
                return True
            if val == "false":
                return False
            if val == "nil":
                return None
        raise LuaSyntaxError(f"unexpected token {val!r}")

    def table(self) -> dict:
        out: dict = {}
        next_index = 1
        while not self.at_punct("}"):
            tok = self.peek()
            if tok is None:
                raise LuaSyntaxError("unterminated table")
            if tok == ("punct", "["):
                self.take()
                key = self.value()
                self.expect("]")
                self.expect("=")
                out[key] = self.value()
            elif (
                tok[0] == "name"
                and self.i + 1 < len(self.tokens)
                and self.tokens[self.i + 1] == ("punct", "=")
            ):
                self.take()
                self.take()
                out[tok[1]] = self.value()
            else:
                out[next_index] = self.value()
                next_index += 1
            if self.at_punct(",") or self.at_punct(";"):
                self.take()
        self.expect("}")
        return {k: v for k, v in out.items() if v is not None}


def loads(text: str) -> dict[str, Any]:
    """Parse ``Name = value`` assignments into ``{"Name": value}``."""
    parser = _Parser(_tokens(text))
    out: dict[str, Any] = {}
    while parser.peek() is not None:
        kind, name = parser.take()
        if kind != "name":
            raise LuaSyntaxError(f"expected a variable name, got {name!r}")
        parser.expect("=")
        out[name] = parser.value()
    return out


def _quote(s: str) -> str:
    parts = ['"']
    for ch in s:
        if ch == "\\":
            parts.append("\\\\")
        elif ch == '"':
            parts.append('\\"')
        elif ch == "\n":
            parts.append("\\n")
        elif ch == "\r":
            parts.append("\\r")
        elif ord(ch) < 32:
            parts.append(f"\\{ord(ch):03d}")
        else:
            parts.append(ch)
    parts.append('"')
    return "".join(parts)


def _number(n: int | float) -> str:
    if isinstance(n, float) and n.is_integer() and abs(n) < 1e15:
        return str(int(n))
    return repr(n)


def _sort_key(k: Any) -> tuple[int, Any]:
    if isinstance(k, bool):
        return (2, str(k))
    if isinstance(k, (int, float)):
        return (0, k)
    return (1, str(k))


def _value(v: Any, indent: str) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return _number(v)
    if isinstance(v, str):
        return _quote(v)
    if isinstance(v, dict):
        if not v:
            return "{}"
        lines = ["{"]
        for key in sorted(v, key=_sort_key):
            if isinstance(key, bool):
                key_text = "[true]" if key else "[false]"
            elif isinstance(key, (int, float)):
                key_text = f"[{_number(key)}]"
            else:
                key_text = f"[{_quote(str(key))}]"
            lines.append(f"{indent}\t{key_text} = {_value(v[key], indent + chr(9))},")
        lines.append(f"{indent}}}")
        return "\n".join(lines)
    raise TypeError(f"cannot write {type(v).__name__} as a Lua value")


def dumps(variables: dict[str, Any]) -> str:
    """Write ``{"Name": value}`` as ``Name = value`` assignments, keys sorted."""
    return "".join(f"{name} = {_value(value, '')}\n" for name, value in variables.items())


def as_list(table: dict) -> list:
    """The items of an array-like table (keys 1..n) in order; raises if it is not one."""
    keys = sorted(table)
    if keys != list(range(1, len(keys) + 1)):
        raise ValueError("not an array-like table")
    return [table[k] for k in keys]
