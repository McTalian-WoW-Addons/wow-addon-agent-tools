---
name: ingame-tests
description: Add in-game smoke and integration tests to a WoW addon repo with LibGameTest-1.0 — embed the library for alpha builds only, lay out the GameTesting files, save results to the SavedVariables for the flavor matrix, wait for items to load, and run long checks from debug buttons. Use when a repo has no in-game tests yet or a new suite is needed.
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

One slash command runs every scripted step with nobody playing. Meet `docs/contract.md` §Verify contract in the plugin repo.

```lua
local verify = LibStub("LibGameTest-1.0"):NewVerify(store, {
	suite = "Verify",
	printLine = function(text) MyAddon:Print(text) end,
})
verify:Step({
	name = "Money: public events",
	tags = { "money" },
	run = function(ctx)
		ctx:isTrue(C_Timer ~= nil, "Money: timer API")
	end,
})
```

- Register steps in one file, `GameTesting/VerifyAll.lua`. Pass the words typed after the command to `verify:Run(words)`.
- `ctx`: `check(actual, expected, name)`, `isTrue(value, name)`, `skip(name, reason)`, `note(text)`, `undo:set(tbl, key, value)`. An `async = true` step calls `ctx:done()` within its `timeout` (seconds).
- Change settings only through `ctx.undo:set`. A missing item, API or atlas is `ctx:skip`.
- Tags are one lowercase word per area (`money`, `icons`). `core` and `recent` run on a plain command; drop `recent` once that release ships. `list`, `all` and `noreload` are not tag names.
- Add the `verify` key to `.claude/repo.json` (`command`, `suite`, `endsWith`, `stepsFile` required; sub-keys in §Verify contract).
- Write `docs/agent/verification.md` from `${CLAUDE_PLUGIN_ROOT}/skills/onboard-repo/templates/verification.md.tmpl`.

## 7. Check

```bash
make toc_check
make test
make all_checks
```

`make test` does not run the alpha-only GameTesting code, so a passing run says nothing about the new assertions; they first execute in game. `all_checks` scans for hard-coded strings; list the GameTesting files in the i18n ignore list. Then verify in game with `/wow-dev:flavor-verify`.

## Never

- Call the library outside an alpha block.
- Ship a suite that saves personal data.
- Run suites at load in release builds.
