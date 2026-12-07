### Why the i18n script is `i18n.py`, not `locale.py`
A script named `locale.py` in the scripts directory shadows the standard library `locale` module (the script's own directory is first on `sys.path`), which breaks `argparse` in every sibling script.
