"""Split a shell command string into the simple commands it would run.

Not a shell: just enough quoting, operator, comment, substitution and heredoc
handling for ``guard_commit.py`` to tell which words belong to which command.
Expansions are left as written.
"""

from __future__ import annotations

_SEPARATORS = ";&|"


class _Splitter:
    def __init__(self, text: str, backslash_escapes: bool) -> None:
        self.text = text
        self.pos = 0
        self.escapes = backslash_escapes
        self.commands: list[list[str]] = []
        # Per command: the operators written before it, or None inside ``$( ... )``.
        self.joins: list[str | None] = []
        self.gap = ""

    def at(self, prefix: str) -> bool:
        return self.text.startswith(prefix, self.pos)

    def scan(self, nested: bool = False) -> None:
        """Collect commands until end of input, or the unmatched ``)`` when *nested*."""
        words: list[str] = []
        word: list[str] | None = None
        heredocs: list[tuple[str, bool]] = []
        # Set after a redirection or `<<`: the next word is a target, not an argument.
        pending: str | None = None
        depth = 0

        def end_word() -> None:
            nonlocal word, pending
            if word is None:
                return
            value = "".join(word)
            word = None
            if pending is None:
                words.append(value)
                return
            if pending in ("<<", "<<-"):
                heredocs.append((value, pending == "<<-"))
            pending = None

        def end_command() -> None:
            nonlocal words
            end_word()
            if words:
                self.commands.append(words)
                self.joins.append(self.gap)
                self.gap = ""
                words = []

        def add(piece: str) -> None:
            nonlocal word
            if word is None:
                word = []
            word.append(piece)

        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch in " \t\r":
                end_word()
                self.pos += 1
            elif ch == "\n":
                end_command()
                self.gap += ch
                self.pos += 1
                for delimiter, strip_tabs in heredocs:
                    self.skip_heredoc(delimiter, strip_tabs)
                heredocs.clear()
            elif ch == "#" and word is None:
                newline = self.text.find("\n", self.pos)
                self.pos = len(self.text) if newline < 0 else newline
            elif ch == "\\" and self.escapes:
                escaped = self.text[self.pos + 1 : self.pos + 2]
                if escaped != "\n":
                    add(escaped)
                self.pos += 2
            elif ch == "'":
                close = self.text.find("'", self.pos + 1)
                if close < 0:
                    raise ValueError("unterminated single quote")
                add(self.text[self.pos + 1 : close])
                self.pos = close + 1
            elif ch == '"':
                add(self.double_quoted())
            elif self.at("$((") or (word is None and self.at("((")):
                add(self.arithmetic())
            elif self.at("$("):
                add(self.substitution())
            elif ch in "<>" or self.at("&>"):
                if word is not None and "".join(word).isdigit():
                    word = None
                end_word()
                for operator in ("<<<", "<<-", "<<", "&>>", "&>", ">>", ">&", "<&", ">|", "<>", ">", "<"):
                    if self.at(operator):
                        break
                self.pos += len(operator)
                pending = operator
            elif ch in _SEPARATORS:
                end_command()
                self.gap += ch
                self.pos += 1
            elif ch == "(":
                end_command()
                self.gap += ch
                depth += 1
                self.pos += 1
            elif ch == ")":
                end_command()
                self.gap += ch
                self.pos += 1
                if depth:
                    depth -= 1
                elif nested:
                    return
            else:
                add(ch)
                self.pos += 1
        if nested:
            raise ValueError("unterminated command substitution")
        end_command()

    def skip_heredoc(self, delimiter: str, strip_tabs: bool) -> None:
        while self.pos < len(self.text):
            newline = self.text.find("\n", self.pos)
            end = len(self.text) if newline < 0 else newline
            line = self.text[self.pos : end].rstrip("\r")
            self.pos = end + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                return

    def substitution(self) -> str:
        """Consume ``$( ... )``, collecting its commands, and return it as written."""
        start = self.pos
        self.pos += 2
        outer, first = self.gap, len(self.commands)
        self.gap = ""
        self.scan(nested=True)
        self.gap = outer
        self.joins[first:] = [None] * (len(self.commands) - first)
        return self.text[start : self.pos]

    def arithmetic(self) -> str:
        """Consume ``(( ... ))`` so that a ``<<`` shift is not read as a heredoc."""
        start = self.pos
        close = self.text.find("))", self.pos)
        if close < 0:
            raise ValueError("unterminated arithmetic")
        self.pos = close + 2
        return self.text[start : self.pos]

    def double_quoted(self) -> str:
        self.pos += 1
        out: list[str] = []
        while self.pos < len(self.text):
            ch = self.text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(out)
            if ch == "\\" and self.escapes:
                escaped = self.text[self.pos + 1 : self.pos + 2]
                if escaped in ('"', "\\", "$", "`"):
                    out.append(escaped)
                elif escaped != "\n":
                    out.append(ch + escaped)
                self.pos += 2
            elif self.at("$(("):
                out.append(self.arithmetic())
            elif self.at("$("):
                out.append(self.substitution())
            else:
                out.append(ch)
                self.pos += 1
        raise ValueError("unterminated double quote")


def split_chain(text: str, backslash_escapes: bool = True) -> list[tuple[list[str], str | None]]:
    """Return (argv, join) for each simple command in *text*.

    *join* is the run of separator characters (``;``, ``&``, ``|``, newline,
    parentheses) between the previous command and this one, or None for a
    command inside ``$( ... )``, which is listed before the command that
    contains it. Heredoc bodies, comments and redirections are dropped. Pass
    ``backslash_escapes=False`` for PowerShell, where ``\\`` is a path character.
    Raises ValueError on unterminated quoting.
    """
    splitter = _Splitter(text, backslash_escapes)
    splitter.scan()
    return list(zip(splitter.commands, splitter.joins))


def split_commands(text: str, backslash_escapes: bool = True) -> list[list[str]]:
    """Return only the argv of each command in :func:`split_chain`."""
    return [words for words, _join in split_chain(text, backslash_escapes)]
