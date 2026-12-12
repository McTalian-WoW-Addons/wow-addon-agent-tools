**76. `pr.py commit-push` runs the commit guard itself — a script call hides its git commands from the hook.**
The PreToolUse hook sees only the Bash command line, so `pr.py commit-push` alone would commit and push unjudged. The script therefore pipes each git command, as a hook payload, to `guard_commit.py` and stops on its block, after staging (R4 compares the checks record with the staged files) and before running the command. The hook's rules stay in one place.
Rejected: a second copy of the rules in `pr.py`, which would drift from the hook.

The rule-by-rule list of hook gates moved from the git-workflow `SKILL.md` to its `REFERENCE.md` to keep the skill inside its byte budget; the skill keeps one summary paragraph.
