### Why `checks.py` runs `./trunk check --no-fix`
`./trunk check` prompts "Apply formatting (Y/n/all/none)" and, when stdin is not a TTY, defaults to applying every fix. Run under an agent that silently rewrites files during what should be a read-only check. `--no-fix` keeps the check step side-effect free; `checks.py --fmt` is the explicit opt-in that runs `./trunk fmt`.
