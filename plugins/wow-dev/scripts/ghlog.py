# /// script
# requires-python = ">=3.12"
# ///
"""Read-only summary of the per-session ``gh`` call log. Makes no GitHub calls.

Usage: ghlog.py summary [--since ISO] [--session KEY] [--json]
       ghlog.py path

Turn the log on (it is off until this file exists), then off:
  mkdir -p "${XDG_CACHE_HOME:-$HOME/.cache}/wow-dev" && touch "${XDG_CACHE_HOME:-$HOME/.cache}/wow-dev/gh-log.on"
  rm "${XDG_CACHE_HOME:-$HOME/.cache}/wow-dev/gh-log.on"

Each line holds a time, a session key, a quota bucket (graphql, rest, other),
the command and whether a rate limit was hit. The command is a command group
and subcommand (pr view), just the name for other commands (browse), or just
"api" for gh api; never a path, repository or other argument. The log rotates at 1 MB and keeps one old file, which is also read.
Exit 0 on success, 1 when the log cannot be read, 2 on bad usage.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _ghlog


def read_lines(path: Path | None = None) -> list[dict]:
    path = path or _ghlog.log_path()
    rows: list[dict] = []
    for p in (path.with_suffix(".jsonl.1"), path):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("ts"), str) and isinstance(row.get("session"), str):
                rows.append(row)
    return rows


def parse_time(text: str) -> datetime.datetime:
    """ISO 8601 to an aware UTC time; a trailing Z or an offset is honoured, naive input is UTC.
    Raises ValueError."""
    when = datetime.datetime.fromisoformat(text.strip())
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.astimezone(datetime.timezone.utc)


def summarize(rows: list[dict], since: str | None = None, session: str | None = None) -> dict:
    sessions: dict[str, dict] = {}
    floor = parse_time(since) if since else None
    for row in rows:
        if floor:
            try:
                if parse_time(row["ts"]) < floor:
                    continue
            except ValueError:
                continue
        if session and row["session"] != session:
            continue
        s = sessions.setdefault(
            row["session"],
            {"calls": 0, "buckets": {}, "commands": {}, "limited": 0, "first": row["ts"], "last": row["ts"]},
        )
        s["calls"] += 1
        b = str(row.get("bucket"))
        s["buckets"][b] = s["buckets"].get(b, 0) + 1
        c = str(row.get("cmd"))
        s["commands"][c] = s["commands"].get(c, 0) + 1
        s["limited"] += 1 if row.get("limited") else 0
        s["first"] = min(s["first"], row["ts"])
        s["last"] = max(s["last"], row["ts"])
    ordered = dict(sorted(sessions.items(), key=lambda kv: kv[1]["first"]))
    total = sum(s["calls"] for s in ordered.values())
    firsts = [s["first"] for s in ordered.values()]
    lasts = [s["last"] for s in ordered.values()]
    return {
        "total": total,
        "first": min(firsts) if firsts else None,
        "last": max(lasts) if lasts else None,
        "sessions": ordered,
    }


def _text(result: dict) -> None:
    print(f"{result['total']} calls, {result['first']} .. {result['last']}")
    for key, s in result["sessions"].items():
        buckets = " ".join(f"{k}={v}" for k, v in sorted(s["buckets"].items()))
        print(f"{key}: {s['calls']} ({buckets}) limited={s['limited']} {s['first']} .. {s['last']}")
        for cmd, n in sorted(s["commands"].items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"  {n:4d}  {cmd}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("summary", help="calls per session by bucket and command")
    p.add_argument("--since", metavar="ISO", help="only calls at or after this ISO 8601 time, e.g. 2026-12-22T10:00:00Z or with an offset; no zone means UTC")
    p.add_argument("--session", metavar="KEY", help="only this session key")
    p.add_argument("--json", action="store_true")
    sub.add_parser("path", help="print the marker and log paths")
    args = parser.parse_args(argv)
    if args.command == "path":
        print(f"marker: {_ghlog.marker()} ({'on' if _ghlog.marker().exists() else 'off'})\nlog: {_ghlog.log_path()}")
        return C.OK
    try:
        rows = read_lines()
    except OSError as exc:
        print(f"cannot read the gh log: {exc}", file=sys.stderr)
        return C.FAIL
    try:
        result = summarize(rows, args.since, args.session)
    except ValueError:
        parser.error(f"--since is not an ISO 8601 time: {args.since!r}")
    C.emit(result, args.json, _text)
    return C.OK


if __name__ == "__main__":
    sys.exit(main())
