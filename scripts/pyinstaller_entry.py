"""Entry point frozen by PyInstaller (see scripts/build_binary.py)."""

import sys

from parakeet_batch.cli import main

if __name__ == "__main__":
    sys.exit(main())
