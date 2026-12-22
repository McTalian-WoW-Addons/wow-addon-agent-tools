# /// script
# requires-python = ">=3.12"
# ///
"""Per-session ``gh`` call log: opt-in by marker file, one JSON line per call.

Stdlib only; imported, never run directly. Decision: docs/decisions/84-rate-limit-budget.md.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

MAX_BYTES = 1_000_000


def _dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "wow-dev"


def marker() -> Path:
    return _dir() / "gh-log.on"


def log_path() -> Path:
    return _dir() / "gh-log.jsonl"


_REPO_FLAGS = ("-R", "--repo")


def _words(argv: list[str]) -> list[str]:
    """The non-flag words after ``gh``; ``-R``/``--repo`` and its value are skipped."""
    out: list[str] = []
    skip = False
    for w in argv[1:]:
        if skip:
            skip = False
        elif w in _REPO_FLAGS:
            skip = True
        elif not w.startswith("-"):
            out.append(w)
    return out


# ``gh api`` flags that take their value as the next word (``--flag=value`` and ``-XGET`` need no skip).
_API_VALUE_FLAGS = frozenset(
    "-X --method -H --header -f --raw-field -F --field -q --jq -t --template --input --hostname --cache -p --preview".split()
)


def _api_endpoint(argv: list[str]) -> str | None:
    """The endpoint of a ``gh api`` call: its first non-flag word after ``api``, skipping the value
    of flags that take one (``--jq .x``, ``-H h``, ``-f k=v``). None when it is not ``gh api``."""
    seen_api = False
    skip = False
    for w in argv[1:]:
        if skip:
            skip = False
        elif not seen_api:
            if w in _REPO_FLAGS:
                skip = True
            elif not w.startswith("-"):
                if w != "api":
                    return None
                seen_api = True
        elif w in _API_VALUE_FLAGS:
            skip = True
        elif not w.startswith("-"):
            return w
    return None


# Commands whose second word is a subcommand, not an argument (`gh browse src/x.lua` is not one).
_GROUPS = frozenset(
    "alias auth cache config extension gist issue label pr project release repo ruleset run stack workflow".split()
)


def command(argv: list[str]) -> str:
    """What is logged of the command: ``api`` alone for ``gh api`` (its path names a repository);
    a command group and its subcommand (``pr view``); any other command, its name only."""
    words = _words(argv)
    if words[:1] == ["api"]:
        return "api"
    return " ".join(words[:2] if words[:1] and words[0] in _GROUPS else words[:1])


def bucket(argv: list[str]) -> str:
    """Which quota *argv* spends: ``gh api graphql`` and ``gh pr``/``repo``/``issue``/``label`` use
    GraphQL; other ``gh api`` calls are REST; the rest is ``other``. Global flags before the command
    (``-R o/r``) do not change it."""
    words = _words(argv)
    if words[:1] == ["api"]:
        return "graphql" if "graphql" in words[1:] else "rest"
    return "graphql" if words[:1] in (["pr"], ["repo"], ["issue"], ["label"]) else "other"


def session_key() -> str:
    """``CLAUDE_CODE_SESSION_ID`` when the harness sets it, else ``ppid:<parent pid>``."""
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or f"ppid:{os.getppid()}"


def limited(stderr: str) -> bool:
    text = stderr.lower()
    return "rate limit" in text and ("exceeded" in text or "secondary" in text or "abuse" in text) or "(http 429)" in text


def record(argv: list[str], stderr: str = "", session: str | None = None) -> None:
    """Append one line for *argv* (a ``gh`` argv) if the marker exists. Never raises."""
    try:
        if not marker().exists():
            return
        endpoint = _api_endpoint(argv)
        if endpoint is not None and endpoint.lstrip("/") == "rate_limit":  # GitHub does not count it
            return
        entry = {
            "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "session": session or session_key(),
            "bucket": bucket(argv),
            "cmd": command(argv),
            "limited": limited(stderr),
        }
        path = log_path()
        try:
            if path.stat().st_size > MAX_BYTES:
                os.replace(path, path.with_suffix(".jsonl.1"))
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except Exception:
        return
