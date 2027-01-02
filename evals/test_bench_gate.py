#!/usr/bin/env python3
import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BENCH = HERE / "bench" / "run_honest_bench.py"
spec = importlib.util.spec_from_file_location("run_honest_bench", BENCH)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


class BenchGateTests(unittest.TestCase):
    def test_startup_parity_allows_no_digest(self):
        self.assertTrue(bench.parity_ok("startup_help", None))
        self.assertTrue(bench.parity_ok("startup_help", True))

    def test_timed_ops_require_explicit_true_parity(self):
        for op in ("read_small", "write_large", "regex_replace", "glob_tree"):
            self.assertTrue(bench.parity_ok(op, True))
            self.assertFalse(bench.parity_ok(op, False))
            self.assertFalse(bench.parity_ok(op, None))


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    sys.exit(0 if result.wasSuccessful() else 1)
