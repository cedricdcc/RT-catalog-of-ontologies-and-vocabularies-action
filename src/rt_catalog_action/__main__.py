"""Module entrypoint for `python -m rt_catalog_action`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
