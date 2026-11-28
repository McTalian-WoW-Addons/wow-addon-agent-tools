---
name: flavor-verify
description: Verify a build on every game flavor installed on the device — deploy, have the user run the in-game checks per flavor, read the saved test results and BugGrabber errors over SSH, and report one matrix of suites, failures and errors per flavor. Use before a release or after any change that touches flavor-specific API use.
argument-hint: [flavor,flavor,...]
disable-model-invocation: true
---

# /wow-dev:flavor-verify — one verification pass across flavors

Needs `/wow-dev:deck-setup` done and in-game test suites that save to `<DB>.global.testResults` (see the `deck.py` docstring for the shape).

Run every `deck.py <args>` below as `uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/deck.py" <args>`.

## 1. Start

```bash
START=$(date -u +%Y-%m-%dT%H:%M:%SZ)
deck.py status
deck.py deploy
```

Keep `START`; every later read filters errors to times after it. Name any flavor that is not installed: it cannot be verified from the device.

## 2. Per flavor, with the user

Ask the user to do these on one flavor, then say which flavor it was:
1. Launch it, tick the addon at character select, log in.
2. `/reload`. The suites that run at login finish a few seconds later.
3. Run the integration check and any extra checks the repo has.
4. `/reload` once more. Saved variables reach the disk only on a reload or logout.

Never ask the user to copy chat text; read the saved file instead.

## 3. Read it

```bash
deck.py results --flavor <name> --quiet
deck.py bugs --flavor <name> --since "$START"
```

Both read the file as the game last wrote it. A suite whose `addonVersion` differs from the version `deck.py status` shows for that flavor ran on an older build: report it as stale and ask the user to repeat step 2.

Exit 1 from `results` means a suite has failures; from `bugs`, an error naming the addon since `START`. Print the `FAILED:` lines and each error message in full.

## 4. When every flavor is done

```bash
deck.py matrix --since "$START"
```

Exit 0 prints `all clean`. Report as a table: flavor, each suite's pass/fail counts, errors naming the addon. Add one line per flavor for anything the numbers cannot show (how a row looked, a click-through the suites do not cover) and ask the user about those.

## Reading a failure

- A suite missing from a flavor's results: the suite did not run there; check the flavor's `notes` entries.
- Notes in the saved results carry the diagnostic lines the suites printed; read them before guessing.
- A bug that only one flavor shows: look the symbol up with `/wow-dev:wow-api`; a flavor that lacks it needs a guard.

## Never

- Treat a stale or missing result as a pass.
- Call a flavor verified without reading its saved results.
- Edit saved variables from this skill.
