---
name: deck-setup
description: Set an addon repo up to deploy builds to a device that runs the game (a Steam Deck over SSH) and read back what the in-game tests saved — .env settings, SSH key check, flavor folders, BugGrabber and BugSack in every flavor, first deploy. Use once per repo and device, or when a new game flavor is installed on it. Trigger on /wow-dev:deck-setup, or "set up the deck", "connect this repo to the device".
disable-model-invocation: true
---

# /wow-dev:deck-setup — connect a repo to the device that runs the game

All commands below run from the addon repo root. `deck.py` is the single entry point:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/deck.py" --help
```

## 1. Settings

Create `.env` (git-ignored; confirm `.gitignore` lists it) with:

```
DECK_HOST=deck@mydeck.local
```

Optional keys: `DECK_WOW_DIR` (game root relative to the remote home, default `World of Warcraft`), `DECK_ACCOUNT` (WTF account folder; needed only when the device has several), `DECK_BUILD_TARGET` (make target that builds the addon, default `dev`), `DECK_LOG_PATH` (dotted path of the addon's own saved log, read by `deck.py log`; set only if the addon keeps one).

## 2. SSH

```bash
ssh -o BatchMode=yes "$DECK_HOST" true
```

A failure means the key is not installed. Stop and tell the user to run `ssh-copy-id "$DECK_HOST"` themselves; never ask for or type a password.

## 3. See what is installed

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/deck.py" status
```

One line per flavor: installed or not, running or closed, core addon version, companion addons; each further addon folder gets its own version line. Flavor folders: `forever=_forever_`, `classic_era=_classic_era_`, `tbc_anniversary=_anniversary_`, `mop_classic=_classic_`, `retail=_retail_`; `deck.py flavors` prints the table.

## 4. Error capture in every flavor

A flavor listed without `!BugGrabber, BugSack` cannot report Lua errors. Copy them from one that has them:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/deck.py" companions --from retail --to classic_era,tbc_anniversary,mop_classic
```

Both addons list every flavor's interface version, so one copy serves all. In a new install the user must tick them in the AddOns list at character select.

## 5. First deploy

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/deck.py" deploy --dry-run
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/deck.py" deploy
```

`deploy` runs `make <DECK_BUILD_TARGET>`, then syncs `.release/<AddonDir>/` of every addon folder into each installed flavor's `Interface/AddOns/`; a missing build output stops it before anything syncs. `--flavors a,b` limits it; `--no-build` reuses the last build. A flavor not installed is skipped.

Tell the user:
- `/reload` picks up changed Lua files.
- A full game restart is needed when files were added or removed or the TOC changed.
- A new flavor install may have no `Interface/AddOns` folder yet; `deploy` creates it, and the user ticks each addon at character select.

## Result

Report: the flavors found, which have the companion addons, the deployed version per flavor, and anything the user still has to do by hand.

## Never

- Write to a flavor's `WTF/` folder from this skill — that is `/wow-dev:sv-config-sync`.
- Edit `.env` values the user already set.
- Deploy to a device the user did not name in `DECK_HOST`.
