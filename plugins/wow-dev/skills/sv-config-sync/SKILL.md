---
name: sv-config-sync
description: Copy chosen addon settings from one game flavor's saved variables into other flavors on the device — diff the configs, pick the keys, back up each target, write only while that client is closed, verify. Use when a new flavor install starts with default settings, or to carry tuned settings between flavors. Trigger on /wow-dev:sv-config-sync <from-flavor> <to-flavor,...>, or "copy my settings to another flavor".
argument-hint: <from-flavor> <to-flavor,...>
disable-model-invocation: true
---

# /wow-dev:sv-config-sync — carry settings between flavors

Run every `deck.py <args>` below as `uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/deck.py" <args>`.

## 1. Targets must be closed

```bash
deck.py status
```

A target shown `running` is skipped by `sync-config`. The user closes that client completely; logging out of the character is not enough, since the client writes its saved variables again when it exits and replaces the copy. `--force` overrides the check; use it only when the user says the client is closed.

## 2. See what differs

```bash
deck.py diff-config --from forever --to retail --keys global
```

`--keys` takes dotted paths under the saved-variables table of the core addon (`addonDir`); `--skip` leaves paths out (default `global.testResults`). Read the output with the user and decide, per difference, which side to keep.

## 3. Choose keys

Copy settings the user tuned: layout, styling, feature switches, per-feature options.

Leave out:
- character data and profile mappings;
- caches filled by the game (faction, item, name caches);
- test results, notification flags, minimap position;
- lists seeded for one flavor only (a feature that exists on one flavor).

When a source has values the user wants from another flavor too, copy the base flavor first and then run `sync-config` again from the second flavor with only those keys. Ask the user before layering.

A key the target needs but may lack, such as a schema version, goes in `--seed-keys`: it is copied only when the target has none.

## 4. Dry run, then write

```bash
deck.py sync-config --from forever --to retail,classic_era --keys global.frames,global.misc --seed-keys global.migrationVersion --dry-run
deck.py sync-config --from forever --to retail,classic_era --keys global.frames,global.misc --seed-keys global.migrationVersion
```

Each target's existing file is copied to `<file>.pre-config-copy-<UTC time>` first. The merged text is parsed back before it is written. A flavor with no file yet gets a new one holding only the copied keys.

## 5. Verify

```bash
deck.py diff-config --from forever --to retail --keys global.frames,global.misc
```

Only differences the user chose to keep may remain. Tell the user to launch the target and check that the settings loaded.

## Restore

Over SSH, copy the `.pre-config-copy-*` file back over the original while that client is closed.

## Never

- Write while the client runs without the user saying it is closed.
- Copy a key the user did not approve.
- Delete a backup.
