# Flavor pitfalls

Client traps that `wow-dev:verify-scenario-proposer` matches against a PR diff. Add a line
for every miss found in game.

Line format: ``- <flavors> — `<id>`: <pitfall> — <check: tag/step or eyeball>``. `<flavors>`
is `all` or a comma list of profile flavor names; `<id>` is unique and never renamed.
File paths here are relative to the plugin root, not the checked-out tree.

- forever — `forever-gaps`: Forever lacks Blizzard addons tagged `standard` or excluding `camelot`; a symbol documented only there is absent although `origin/forever` lists it (`skills/wow-api/SKILL.md` §Forever gaps) — check: step that calls the changed path on forever, skipping what it lacks
- classic_era — `era-atlas-info`: the client has no `C_Texture.GetAtlasInfo` even where wow-ui-source documents it; an atlas existence check cannot answer, and a missing atlas draws nothing — check: eyeball the textures on classic_era
- all — `register-event-throws`: `RegisterEvent` throws for an event the client lacks; inside `OnEnable` it also skips every later registration — check: step that drives an event registered after the changed one, on each flavor lacking the new one
- all — `cold-item-cache`: item info is not cached at login, so item checks are skipped, not run — check: step that waits for the item to load; re-read results after the client exits
- all — `protected-reload`: `ReloadUI` is protected and works only from a click; `StaticPopup_Show` for the prompt taints on a gamepad client — check: eyeball the prompt with a gamepad, then BugGrabber errors
- retail — `secret-values`: restricted content hands addons secret values; comparing, concatenating or saving one in logged data errors or stores a placeholder — check: eyeball in restricted content; read `deck.py log`
- all — `alpha-stripped`: `--@alpha@` blocks are stripped from a build on a release tag; code or a library loaded only there is missing in release — check: eyeball a non-alpha build when a changed line sits near an alpha marker
