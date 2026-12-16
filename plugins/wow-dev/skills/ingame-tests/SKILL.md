---
name: ingame-tests
description: Add in-game smoke and integration tests to a WoW addon repo with LibGameTest-1.0 — embed the library for alpha builds only, lay out the GameTesting files, save results to the SavedVariables for the flavor matrix, wait for items to load, and run long checks from debug buttons. Use when a repo has no in-game tests yet or a new suite is needed. Trigger on /wow-dev:ingame-tests, or "add in-game tests", "set up LibGameTest".
disable-model-invocation: true
---

# /wow-dev:ingame-tests — in-game tests that save their results

Suites run inside the game on every flavor and save their outcome, so `/wow-dev:flavor-verify` can read it with no copying. The library is `https://github.com/McTalian-WoW-Addons/LibGameTest-1.0`; its README has the API.

## 1. Embed the library, alpha only

`.pkgmeta`, next to the other externals:

```yml
  Libs/LibGameTest-1.0: https://github.com/McTalian-WoW-Addons/LibGameTest-1.0/LibGameTest-1.0
```

`embeds.xml`, inside alpha markers:

```xml
<!--@alpha@-->
<Include file="Libs\LibGameTest-1.0\lib.xml"/>
<!--@end-alpha@-->
```

Release builds still package the library files; no TOC chain references them, so nothing loads.

## 2. Layout

Everything lives under `<AddonDir>/GameTesting/`, listed in a `testing.xml` that the TOC chain includes:

```xml
<Ui xsi:schemaLocation="http://www.blizzard.com/wow/ui/ ..\FrameXML\UI.xsd">
  <!--@alpha@-->
  <Script file="TestResults.lua"/>
  <Script file="SmokeTest.lua"/>
  <Script file="IntegrationTest.lua"/>
  <Script file="DebugButtons.lua"/>
  <!--@end-alpha@-->
</Ui>
```

Each Lua file wraps its whole body in `--@alpha@` … `--@end-alpha@`. A call to `LibStub("LibGameTest-1.0")` outside an alpha block errors in every release build.

`TestResults.lua` creates the store; `root` returns nil until the DB exists:

```lua
local store = LibStub("LibGameTest-1.0"):NewResultsStore({
	root = function()
		if not MyAddonDB then return nil end
		MyAddonDB.global.testResults = MyAddonDB.global.testResults or {}
		return MyAddonDB.global.testResults
	end,
	addonVersion = function() return MyAddon.version end,
	printLine = function(text) MyAddon:Print(text) end,
})
```

Name the option `printLine`; an option named `print` trips the repo's print lint.

## 3. Suites

- One runner per suite: `NewRunner("Smoke Test", store:RunnerOptions(...))`. Call `store:Begin(name)` first; it creates `root()[name]` holding `time`, `addonVersion`, `interface`, `build` and an empty `notes` table. The library source is fetched at build time and is not in the repo, so rely on this shape.
- One `runner:section("Area")` per concern. A new concern gets its own section; add to an existing section only for the same concern.
- Smoke: that the APIs, events and globals the addon needs exist on this client. Integration: push real data through the addon's pipeline.
- Assertion names read `Area: what`. Never assert a hand-typed total.
- Reading item info or a tooltip needs the item loaded: `WhenItemsLoaded(items, callback, { timeout = 10, settle = 1 })`, then assert inside the callback as its own suite.
- Every detection check gets a positive and a negative control, so a check that always answers one way fails.
- Diagnostic lines go through `store:Emitter(suite)` so they are saved with the run.
- Saved results hold no character or realm names.

## 4. Buttons, not typed commands

`NewDebugButtons({ {"Integration", fn}, ... })` shows after a `/reload`, hides when the character moves, and ends with Reload UI. Add a slash branch that calls `:Toggle()`. Long text cannot be typed into chat on every device.

## 5. Dev builds must be alpha

A build exactly on a release tag counts as a release and comments out the alpha blocks. The dev build target passes the build tool's force-alpha flag (`wow-build-tools build -d … --force-alpha`).

## 6. Verify command

For one slash command that runs tagged steps and ends in a reload, follow `${CLAUDE_PLUGIN_ROOT}/skills/ingame-tests/VERIFY.md`: `NewVerify`, `VerifyAll.lua`, the `verify` key of `.claude/repo.json` and `docs/agent/verification.md`.

## 7. Check

```bash
make toc_check
make test
make all_checks
```

`make test` does not run the alpha-only GameTesting code, so a passing run says nothing about the new assertions; they first execute in game. `all_checks` scans for hard-coded strings; list the GameTesting files in the i18n ignore list. Then verify in game with `/wow-dev:flavor-verify`.

## 8. On an open PR

In-game status lives in the PR's one verify comment, never in its body. When the branch has an open PR (`gh pr view --json number`), after the push, in a `review.py work` dir:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/verify.py" extract --pr <n> > <plan-file>
```

When that fails or its `sha` is not the head, follow `${CLAUDE_PLUGIN_ROOT}/skills/flavor-verify/REFERENCE.md` §Planning with this checkout as `TREE`, writing `<plan-file>`. Then create or update the comment:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/verify.py" post --pr <n> --plan <plan-file>
```

Results reach the same comment through `/wow-dev:flavor-verify --pr <n>`.

## Never

- Call the library outside an alpha block.
- Ship a suite that saves personal data.
- Run suites at load in release builds.
