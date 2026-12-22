# /// script
# requires-python = ">=3.12"
# ///
"""PreToolUse hook: log a ``gh`` command the model runs in Bash to the gh call log.

Does nothing, after one stat, unless the marker file exists (see ``_ghlog.py``).
Logs the quota bucket and the first two words only, never arguments. Never
blocks and never raises: always exits 0.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _ghlog

_SKIP = {"!", "{", "do", "elif", "else", "if", "then", "time", "until", "while", "command", "env", "sudo"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")


def _gh_words(words: list[str]) -> list[str] | None:
    i = 0
    while i < len(words) and (words[i] in _SKIP or _ASSIGN.match(words[i])):
        i += 1
    if i < len(words) and words[i].rsplit("/", 1)[-1] == "gh":
        return ["gh", *words[i + 1 :]]
    return None


def main() -> int:
    try:
        if not _ghlog.marker().exists():
            return 0
        import _common as C
        from _shell import split_commands

        payload = C.hook_input()
        if not payload or payload.get("tool_name") not in ("Bash", "PowerShell"):
            return 0
        command = (payload.get("tool_input") or {}).get("command")
        if not isinstance(command, str) or "gh" not in command:
            return 0
        session = payload.get("session_id")
        session = session if isinstance(session, str) and session else None
        try:
            chain = split_commands(command)
        except ValueError:
            chain = []
        for words in chain:
            argv = _gh_words(words)
            if argv:
                _ghlog.record(argv, session=session)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
