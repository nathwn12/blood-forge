#!/usr/bin/env python3
"""editpy-write (edit-gauntlet SPEC implementation, Python write tool).

Thin entry script: the implementation lives in the sibling `forgers_pkg`
package (common/read/write/regex/glob/cli). The script directory is
inserted into sys.path so the package also imports when invoked by
absolute path from another cwd. Dispatch goes through the per-tool gate
in forgers_pkg.cli.main_for, which refuses commands this tool does not own.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from forgers_pkg.cli import main_for

if __name__ == "__main__":
    sys.exit(main_for("write"))
