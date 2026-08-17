"""Entry point for the packaged build.

PyInstaller freezes a script, not a `python -m package` invocation, so this is
the shim that `desktop/__main__.py` would otherwise be reached through. It
exists only to give the spec file something to point at, and deliberately does
nothing else: everything the app does still lives in `desktop/`.
"""

import sys

from desktop.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
