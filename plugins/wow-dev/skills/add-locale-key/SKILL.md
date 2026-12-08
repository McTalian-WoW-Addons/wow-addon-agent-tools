---
name: add-locale-key
description: Add a user-facing string as a locale key in the repo's enUS.lua inside the --#region next placeholder block, reference it via the repo's L table, format, and run the i18n checks. Before editing an existing key, check translations; add a new key if found. Use whenever new user-visible text is added or a hardcoded-string/missing-key check fails. Trigger on /wow-dev:add-locale-key <Key> "<English text>", or "localize this string", "add a locale key".
argument-hint: <Key> "<English text>"
---

# /wow-dev:add-locale-key — add a locale key and check i18n

New keys never carry a version. They go in `--#region next` (closed by `--#endregion`) at
the top of `enUS.lua`; the script creates the region when it is missing. The PR step in
`/wow-dev:git-workflow` §Resolve the locale placeholder rewrites `next` to the real version.

## Pick the addon

Each addon folder owns its `locale/enUS.lua`. `add` and `translations` default to the core.
For a string used by another `addons` entry (`repo_profile.py`), append `--addon <name>`.

## Add a new key

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/i18n.py" add --key "<Key>" --text "<text>"
```

Then verify:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/i18n.py" check
```

Pass `--version X.Y.Z` only to force a versioned region (backfills); never for new work.

## Change an existing key's text

Before editing any `L["Key"]` value in `enUS.lua`, look for translations:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/i18n.py" translations --key "<Key>"
```

| Exit | Meaning | Action |
|---|---|---|
| 0 | no other locale translates it | edit the value in place |
| 1 | stdout lists locales with an uncommented line | do NOT edit; add a new key with `add`, point the code at it, leave the old key |

Editing a translated value leaves translators' text describing the old English. The PR CI check
(wow-build-tools, when the repo sets `locale-changes-ref`) fails changed values that have translations.

## In code

Reference the key through the repo's L table, not the raw string. The exact form
(`G_RLF.L["Key"]`, `ns.L["Key"]`, `L["Key"]`, …) comes from the repo's
`docs/agent/conventions.md` §Strings — read that file before writing the reference.

## Key style

Use the English text itself as the key when it is short and stable. Otherwise use a
PascalCase noun phrase. Never reuse an existing key with new text — add a new key
instead.

## Non-enUS

Do not add translations for other locales at key-add time. The missing-translation
check reports them separately; leave that to the localization reviewer.
