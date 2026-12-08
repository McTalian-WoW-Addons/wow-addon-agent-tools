# Verify command

One slash command runs every scripted step on the current client with nobody playing. It needs steps 1, 2 and 5 of `SKILL.md`, and LibGameTest-1.0 at `MINOR` 4 or later.

## 1. Share the store

At the end of `TestResults.lua`, inside its alpha block:

```lua
local _, ns = ...
ns.testStore = store
```

## 2. Register steps

`<AddonDir>/GameTesting/VerifyAll.lua`:

```lua
--@alpha@
local _, ns = ...

local function say(text)
	MyAddon:Print(text)
end

local verify = LibStub("LibGameTest-1.0"):NewVerify(ns.testStore, {
	suite = "Verify",
	printLine = say,
	printHeader = say,
})

verify:Step({
	name = "Globals",
	tags = { "core" },
	run = function(ctx)
		ctx:isTrue(C_Timer, "Globals: C_Timer exists")
		if C_Bank then
			ctx:isTrue(C_Bank.CanViewBank, "Globals: bank API")
		else
			ctx:skip("Globals: bank API", "this client has no C_Bank")
		end
	end,
})

verify:Step({
	name = "Settings: undo",
	tags = { "settings", "recent" },
	async = true,
	timeout = 10,
	run = function(ctx)
		ctx.undo:set(MyAddonDB.global, "verifyProbe", true)
		C_Timer.After(1, function()
			ctx:check(MyAddonDB.global.verifyProbe, true, "Settings: probe is set")
			ctx:done()
		end)
	end,
})

SLASH_MYADDONVERIFY1 = "/myaddonverify"
SlashCmdList.MYADDONVERIFY = function(words)
	verify:Run(words)
end
--@end-alpha@
```

In `testing.xml`, inside the alpha markers, after `TestResults.lua`:

```xml
<Script file="VerifyAll.lua"/>
```

## Steps

| `ctx` call | Effect |
| --- | --- |
| `ctx:check(actual, expected, name)` | passes when the two are equal |
| `ctx:isTrue(value, name)` | passes unless `nil` or `false` |
| `ctx:skip(name, reason)` | this client cannot check it; not a failure |
| `ctx:note(text)` | prints and saves a diagnostic line |
| `ctx:done()` | ends an `async = true` step; `timeout` is in seconds, default 25 |
| `ctx.undo:set(tbl, key, value)` | sets a key and puts the old value back after the step |

- Assertion names read `Area: what` and are unique across steps; a repeated name overwrites the earlier case.
- Change settings only through `ctx.undo:set`. It restores the value, not what was drawn from it; redraw or hide that in the step.
- A missing item, API or atlas is `ctx:skip`.
- An error in an async step's later callback shows as a timeout.
- Saved results hold no character or realm names.
- One run saves 500 cases at most; beyond that, set `maxCases` on the store.

## Words and tags

| Typed after the command | Runs |
| --- | --- |
| nothing | steps tagged `core` or `recent` |
| tags | steps with any of those tags, and only those |
| `all` | every step |
| `list` | nothing; prints each step with its tags |
| `noreload` | added to a run: no reload button |

A tag is one lowercase word per area; `all`, `list` and `noreload` are not tags. An unknown tag runs nothing. Tag at least one step `core`: a run that picks no step fails. Drop `recent` from a step once its release ships.

## How the run ends

| `endsWith` | Code | Ending |
| --- | --- | --- |
| `reload-click` | as above | the library shows a **Reload** button |
| `reload-typed` | `verify:Run(words .. " noreload")` | the user types `/reload` |

Never call `ReloadUI` or `StaticPopup_Show` for this.

## 3. Declare it

Merge into `.claude/repo.json`:

```json
{
  "verify": {
    "command": "/myaddonverify",
    "suite": "Verify",
    "endsWith": "reload-click",
    "stepsFile": "MyAddon/GameTesting/VerifyAll.lua",
    "full": "all",
    "list": "list",
    "noReload": "noreload",
    "doc": "docs/agent/verification.md"
  }
}
```

| Sub-key | Required | Value |
| --- | --- | --- |
| `command` | yes | the slash command, starting with `/` |
| `suite` | yes | the `suite` given to `NewVerify` |
| `endsWith` | yes | `reload-click` or `reload-typed` |
| `stepsFile` | yes | repo-relative path of an existing file: `<AddonDir>/GameTesting/VerifyAll.lua` |
| `alsoRead` | no | list of other suite names to read after the run |
| `full`, `list`, `noReload` | no | the words above |
| `doc` | no | path of the verification doc |

Any other sub-key is an error.

## 4. Document it and check

1. Write `docs/agent/verification.md` as `${CLAUDE_PLUGIN_ROOT}/skills/onboard-repo/SKILL.md` §Verification doc says.
2. Confirm `addonVersion` in the store returns the build tool's version string (`@project-version@`), so a dev build's results name the commit (`-g<sha7>`).
3. Run, expecting the `verify` object in the output:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/repo_profile.py" --json
```
