#!/usr/bin/env python3

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from forgers_pkg.cli import main_for

if __name__ == "__main__":
    sys.exit(main_for("regex"))
