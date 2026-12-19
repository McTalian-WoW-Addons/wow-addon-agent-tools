---
name: file-issue
description: File a well-formed GitHub issue in the repo where the work lands — conventional title, standard body sections, labels, parent tracker and blockers linked natively across repos — after the owner approves the draft, and report any link that failed. Trigger on /wow-dev:file-issue [repo] [title], or "file an issue", "open a ticket for this".
argument-hint: "[repo] [title]"
disable-model-invocation: true
---

# /wow-dev:file-issue — file one linked issue

`issues.py` is the single entry point for creating and linking:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/issues.py" --help
```

Run the stages in order. Each one stops on a gap: ask, and do not continue until it is filled.

## 1. Repo

Pick the `O/R` where the code change lands, not where the problem was noticed. Ask when more than one repo changes.

## 2. Parent and blockers

Ask for the parent tracker and the blockers, each as `O/R#N`; "none" is an answer. A repo outside the McTalian-WoW-Addons org: tell the owner that linking there is untested, before running.

## 3. Gather

A conventional title (`type: description`) and a body with these sections:

`## Problem`, `## Goal`, `## Scope`, `## Design`, `## Acceptance criteria`, `## Out of scope`, `## Dependencies`, `## References`

`## Dependencies` holds only what cannot be linked natively, such as an outside release or an owner action; the stage 2 links are not repeated in the body.

Fill the sections from the conversation and the code. Ask for anything missing; never invent content. A section with nothing in it says `None.` only when the owner confirms that. Write the body to a new temporary file.

## 4. Labels

```bash
gh label list --repo O/R --limit 1000
```

Show the list and propose from it. A label not in the list needs the owner's OK; only then pass `--create-labels`.

## 5. Approve

Show the final title, repo, labels (marking new ones), parent, blockers and body. Wait for the owner's OK. Any change means showing it again.

## 6. Create

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/issues.py" create --repo O/R --title "<title>" --body-file <file> \
  --label <label> --parent O/R#N --blocked-by O/R#N --json
```

Repeat `--label` and `--blocked-by` as needed; leave out the flags that do not apply.

| Exit | Meaning | Do |
|---|---|---|
| 0 | created, all links made | report |
| 1 with a `url` | created, at least one link failed | report; never run `create` again |
| 1 without a `url` | a `gh` call failed | check `gh issue list --repo O/R` for the title before any retry |
| 2 | bad title, reference or body file; nothing sent | fix and return to stage 5 |

Report the issue URL, then each failed link with its `error`. Retry a failed link only when the owner asks:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/issues.py" link --issue O/R#N --blocked-by O/R#M
```

`link` takes `--parent` or `--blocked-by`, one per call. To read a tracker's sub-issues and their blockers:

```bash
uv run --no-config --no-project "${CLAUDE_PLUGIN_ROOT}/scripts/issues.py" tree --issue O/R#N
```

## Never

- Create an issue without the owner's OK on the exact draft.
- Replace a failed link with a body line or a label.
- Edit or close an existing issue beyond adding the links asked for.
- Answer a `rate limit hit` error by retrying or writing via `gh api`: stop and report its reset time.
