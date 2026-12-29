#!/usr/bin/env python3
"""UserPromptSubmit hook: fail-open, never blocks a prompt. Stdlib only.

Reads the hook payload on stdin, probes the bundled core (ping) under a
short timeout, then ALWAYS allows: exit 0 with no stdout. Any error,
throw, or timeout is swallowed and the prompt proceeds unchanged.
This hook enriches nothing and writes nothing outside this adapter dir.
Verify live with the harness's own hook test (see README).
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _probe():
    from failopen import run_failopen
    from forgers_pkg.cli import execute_op
    return run_failopen(lambda: execute_op({"op": "ping"}), default=None)


def main():
    try:
        try:
            sys.stdin.buffer.read(65536)  # drain payload, bounded
        except Exception:
            pass
        _probe()
    except BaseException:
        pass  # fail-open: prompt proceeds
    return 0


if __name__ == "__main__":
    sys.exit(main())
