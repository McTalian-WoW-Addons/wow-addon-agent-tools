# /// script
# requires-python = ">=3.12"
# ///
"""Secret scanning and push protection status for every repository of an organization.

Read-only: one paginated repository listing, whose ``security_and_analysis`` block
answers for each repository. A repository whose block is absent (no admin rights)
is ``unknown``; nothing is fetched per repository. A rate limit stops the run, with
no retry (``_gh`` then makes one uncounted ``gh api rate_limit`` read for the reset time). Nothing is changed on GitHub.
Exit codes: 0 every active repository has both on, 1 something is off, unknown or
the call failed, 2 usage or a reply that is not a repository list.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _common as C
import _gh

DEFAULT_ORG = "McTalian-WoW-Addons"
_FEATURES = {"secretScanning": "secret_scanning", "pushProtection": "secret_scanning_push_protection"}


def _state(security: dict | None, key: str) -> str:
    """``enabled``, ``disabled`` or ``unknown`` for one feature of a repository."""
    status = ((security or {}).get(key) or {}).get("status")
    return status if status in ("enabled", "disabled") else "unknown"


def report(org: str, raw: list[dict]) -> dict:
    """The status of each repository in *raw* (from ``_gh.org_security``), sorted by name."""
    rows = []
    for r in sorted(raw, key=lambda r: r["repo"].lower()):
        row = {"repo": r["repo"], "archived": r["isArchived"], "private": r["private"]}
        row.update({name: _state(r["security"], key) for name, key in _FEATURES.items()})
        rows.append(row)
    active = [r for r in rows if not r["archived"]]
    off = [r["repo"] for r in active if "disabled" in (r["secretScanning"], r["pushProtection"])]
    unknown = [r["repo"] for r in active if r["repo"] not in off and "unknown" in (r["secretScanning"], r["pushProtection"])]
    return {"org": org, "repos": rows, "off": off, "unknown": unknown, "ok": not off and not unknown}


def _text(result: dict) -> None:
    print(f"{result['org']}: secret scanning / push protection")
    for r in result["repos"]:
        note = " (archived)" if r["archived"] else ""
        print(f"  {r['repo']}: {r['secretScanning']} / {r['pushProtection']}{note}")
    print(f"off: {', '.join(result['off']) or 'none'}")
    print(f"unknown: {', '.join(result['unknown']) or 'none'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--org", default=DEFAULT_ORG)
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    args = parser.parse_args(argv)
    try:
        result = report(args.org, _gh.org_security(args.org))
    except _gh.RateLimitError as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return C.FAIL
    except _gh.GhError as exc:
        print(exc, file=sys.stderr)
        # A reply gh sent with exit 0 that is not a repository list is not a status.
        return C.USAGE if exc.returncode == 0 else C.FAIL
    C.emit(result, args.json, _text)
    return C.OK if result["ok"] else C.FAIL


if __name__ == "__main__":
    sys.exit(main())
