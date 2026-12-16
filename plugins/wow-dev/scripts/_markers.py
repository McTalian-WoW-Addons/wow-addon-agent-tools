# /// script
# requires-python = ">=3.12"
# ///
"""Hidden HTML-comment markers that carry wow-dev state in PR comments.

Stdlib only; imported, never run directly. Two shapes:

  <!-- wow-dev:<name> k=v k=v -->
  <!-- wow-dev:<name>
  {json}
  -->

Names used by wow-dev: review-pr, review-pr:in-progress, review-pr:superseded,
reviewed, unreviewed, verify-plan, verify, verify-result, verify-link, verify-note,
address-comments, fix-ci.
"""

from __future__ import annotations

import json
import re

# A comment from the owner's account that starts with this asks for an unattended
# change. Nothing wow-dev posts may start with it.
OWNER_COMMAND = "/address"
# Likewise `/dismiss F<n> <reason>`: the owner's account says a report finding is
# accepted. Nothing wow-dev posts may start with it.
DISMISS_COMMAND = "/dismiss"
OWNER_COMMANDS = (OWNER_COMMAND, DISMISS_COMMAND)

_NAME_RE = re.compile(r"[a-z0-9]+(?:[-:][a-z0-9]+)*")
_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
# `str.splitlines` breaks on these, and json.dumps leaves them raw without ensure_ascii.
_LINE_BREAKS = {ord(c): f"\\u{ord(c):04x}" for c in "\x85\u2028\u2029"}
_FIELDS = r"(?P<fields>(?:[ \t]+[A-Za-z][A-Za-z0-9_-]*=\S+?)*)[ \t]*-->"


def _checked_name(name: str) -> str:
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"invalid marker name: {name!r}")
    return name


def _pattern(name: str) -> re.Pattern[str]:
    return re.compile(r"<!--[ \t]*wow-dev:" + re.escape(_checked_name(name)) + _FIELDS)


def render(name: str, **fields: object) -> str:
    """Render a one-line marker; fields keep their keyword order.

    Raises ValueError for a value that is empty, holds whitespace or holds
    ``-->``: none of those survive a parse.
    """
    parts = [f"wow-dev:{_checked_name(name)}"]
    for key, value in fields.items():
        text = str(value)
        if not _KEY_RE.fullmatch(key):
            raise ValueError(f"invalid marker key: {key!r}")
        if not text or any(c.isspace() for c in text) or "-->" in text:
            raise ValueError(f"invalid marker value for {key}: {text!r}")
        parts.append(f"{key}={text}")
    return f"<!-- {' '.join(parts)} -->"


def _fields(match: re.Match[str]) -> dict[str, str]:
    return dict(token.split("=", 1) for token in match.group("fields").split())


def parse(text: str, name: str) -> dict[str, str] | None:
    """Return the fields of the first *name* marker in *text*, or None."""
    match = _pattern(name).search(text)
    return None if match is None else _fields(match)


def first_line_is(body: str, name: str) -> bool:
    """True when line 1 of *body* is exactly one *name* marker."""
    lines = body.splitlines()
    return bool(lines) and _pattern(name).fullmatch(lines[0].strip()) is not None


def render_json(name: str, obj: object) -> str:
    """Render *obj* as a JSON block marker; raise ValueError if it holds ``-->``."""
    payload = json.dumps(obj, indent=2, ensure_ascii=False).translate(_LINE_BREAKS)
    if "-->" in payload:
        raise ValueError(f"payload for wow-dev:{name} contains '-->'")
    return f"<!-- wow-dev:{_checked_name(name)}\n{payload}\n-->"


def parse_json(text: str, name: str) -> object | None:
    """Return the payload of the first *name* JSON block, or None if absent or invalid."""
    pattern = r"<!--[ \t]*wow-dev:" + re.escape(_checked_name(name)) + r"[ \t]*\n(.*?)-->"
    match = re.search(pattern, text.replace("\r\n", "\n"), re.DOTALL)
    if match is None:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
