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

If the repo documents its own one-command check (look for `docs/agent/verification.md` or a mention in `CLAUDE.md`, for example RPGLootFeed's `/rlf verify`), read that file and follow it instead of the generic steps below. It names the command, how the run ends, and which suites to read in step 3. Some commands cannot reload the UI from code (`ReloadUI` is protected), so the run ends with a click by the user; wait for them to say it is done.

Otherwise ask the user to do these on one flavor, then say which flavor it was:
1. Launch it, tick every addon `deck.py status` lists at character select, log in.
2. `/reload`. The suites that run at login finish a few seconds later.
3. Run the integration check and any extra checks the repo has.
4. `/reload` once more. Saved variables reach the disk only on a reload or logout.

Never ask the user to copy chat text; read the saved file instead.

## 3. Read it

```bash
deck.py results --flavor <name> --quiet
deck.py bugs --flavor <name> --since "$START"
```

Both read the file as the game last wrote it. An item cache that was cold at login can leave checks skipped (a note says so); the count rises once the client has been exited, so re-read after the user logs out when a note reports a skipped check. A suite whose `addonVersion` differs from the core version `deck.py status` shows for that flavor ran on an older build: report it as stale and ask the user to repeat step 2. `results` reads the core addon's saved variables.

Exit 1 from `results` means a suite has failures; from `bugs`, an error naming any of the repo's addons since `START`. Print the `FAILED:` lines and each error message in full.

If the addon keeps its own log in saved variables (`DECK_LOG_PATH` in `.env`, or a path the repo documents), read it when a result needs explaining or a bug does not reproduce on demand:

```bash
deck.py log --flavor <name> --since "$START" --match "<text>"
```

When `DECK_LOG_PATH` is unset, add `--path <dotted.path>`.

It holds only what the last reload or logout wrote. Repeat its `warning:` lines to the user; no matching entry is not a pass.

## 4. When every flavor is done

```bash
deck.py matrix --since "$START"
```

Exit 0 prints `all clean`. Report as a table: flavor, each suite's pass/fail counts, errors naming the addon. Add one line per flavor for anything the numbers cannot show (how a row looked, a click-through the suites do not cover) and ask the user about those.

## Reading a failure

- A suite missing from a flavor's results: the suite did not run there; check the flavor's `notes` entries.
- Notes in the saved results carry the diagnostic lines the suites printed; read them before guessing.
- A bug that only one flavor shows: look the symbol up with `/wow-dev:wow-api`; a flavor that lacks it needs a guard.

## Recording it

When the work is a PR, never write counts or results into the PR body. Run `verify.py <args>` as `uv run --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/verify.py" <args>`:

```bash
verify.py extract --pr <n> > <plan-file>
deck.py check --plan <plan-file> --since "$START" --json > <check-file>
verify.py record --pr <n> --sha <plan sha> --plan <plan-file> --check <check-file>
```

`record` writes the PR's record comment; run it when `check` reports failures too. When `extract` finds no plan, or `record` refuses the commit, post each flavor's counts, build version and errors as a PR comment with `gh pr comment --body-file`, only from results read on the matching build. Tell the user what did not run (an addon that is not installed, an API the client lacks).

## Never

- Treat a stale or missing result as a pass.
- Call a flavor verified without reading its saved results.
- Edit saved variables from this skill.
