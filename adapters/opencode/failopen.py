#!/usr/bin/env python3
"""Fail-open guard for forgers adapters. Stdlib only.

Contract: adapters NEVER block a prompt. Every hook runs through
run_failopen(); any exception or timeout returns the caller's default
(allow/no-op). Test hooks: FORGERS_ADAPTER_FORCE_THROW=1 raises inside
the guarded body; FORGERS_ADAPTER_FORCE_TIMEOUT=1 sleeps past the timeout.
Both must still produce the default result (proven by smoke_test.py).
"""
import os
import threading
import time

ALLOW = "allow"


def timeout_s(default=2.0):
    try:
        v = float(os.environ.get("FORGERS_ADAPTER_TIMEOUT_S") or default)
    except Exception:
        return default
    return min(10.0, max(0.05, v))


def maybe_force():
    if os.environ.get("FORGERS_ADAPTER_FORCE_THROW") == "1":
        raise RuntimeError("forgers adapter forced throw (test)")
    if os.environ.get("FORGERS_ADAPTER_FORCE_TIMEOUT") == "1":
        time.sleep(30)


def run_failopen(fn, default=None, limit=None):
    """Run fn() in a daemon thread; throw/timeout -> default (fail-open)."""
    box = {}

    def run():
        try:
            maybe_force()
            box["v"] = fn()
        except BaseException as exc:  # every failure fails open
            box["e"] = exc

    try:
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout_s() if limit is None else limit)
    except BaseException:
        return default
    if t.is_alive() or "e" in box:
        return default
    return box.get("v", default)
