#!/usr/bin/env python3
"""One-command truthful bench for forgers (Wave 2 / T5).

REPRODUCE (verbatim, from the repo root Q:\\PROJECTS\\PERSONAL\\public\\forgers):

  python evals/bench_all.py

What it does, sequentially:
  1. evals/bench/run_bench.py -- forgers engines (rust/go/blood/python,
     built dist binaries) vs PowerShell + Python-stdlib baselines on the
     same seeded fixtures, warm-read protocol, medians over >=5 rounds,
     errors asserted zero. Writes evals/bench/results.json (machine
     truth) and evals/bench/summary.md generated FROM results.json
     (main table, cold-spawn table, honest-losses table).
  2. Per-home regen: evals/{rust,go,blood,python}/bench_<home>.py
     --json evals/<home>/bench-<home>.json (existing runners, unchanged).
     A runner that reports MISSING binaries is skipped with reason.

Options: --quick (3 rounds; small corpus/hash/huge everywhere),
         --skip-per-home (step 1 only).
"""
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR / "bench"))

PER_HOME = [
    ("rust", SCRIPT_DIR / "rust" / "bench_rust.py", SCRIPT_DIR / "rust" / "bench-rust.json"),
    ("go", SCRIPT_DIR / "go" / "bench_go.py", SCRIPT_DIR / "go" / "bench-go.json"),
    ("blood", SCRIPT_DIR / "blood" / "bench_blood.py", SCRIPT_DIR / "blood" / "bench-blood.json"),
    ("python", SCRIPT_DIR / "python" / "bench_python.py", SCRIPT_DIR / "python" / "bench-python.json"),
]


def per_home_totals(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data.get("cases", {})
    errors = sum(len(errs) for case in cases.values() for errs in case.get("errors", {}).values())
    med_sum = 0.0
    for case in cases.values():
        for v in case.get("median_ms", {}).values():
            if v is not None:
                med_sum += v
    return {"rounds": data.get("rounds"), "cases": len(cases), "errors": errors,
            "median_sum_ms": round(med_sum, 3), "missing_tools": data.get("missing_tools")}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    quick = "--quick" in argv
    skip_per_home = "--skip-per-home" in argv
    import run_bench
    rc = run_bench.main(["--quick"] if quick else [])
    if rc != 0:
        print(f"bench_all: main bench FAILED rc={rc} (see evals/bench/results.json)")
        return rc
    if skip_per_home:
        print("bench_all: --skip-per-home set; per-home regen skipped")
        return 0
    failures = []
    for home, script, out_json in PER_HOME:
        if not script.is_file():
            print(f"PERHOME {home}: SKIP runner missing: {script}")
            continue
        cmd = [sys.executable, str(script), "--json", str(out_json)]
        if quick:
            cmd.append("--quick")
        print(f"PERHOME {home}: {' '.join(cmd)}", flush=True)
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        tail = (r.stdout or "").strip().splitlines()[-3:]
        for line in tail:
            print(f"  {line}")
        if r.returncode != 0:
            reason = (r.stdout or "") + (r.stderr or "")
            if "MISSING" in reason:
                print(f"PERHOME {home}: SKIP-WITH-REASON runner rc={r.returncode} (engine build unavailable)")
            else:
                print(f"PERHOME {home}: FAIL rc={r.returncode}")
                failures.append(home)
            continue
        try:
            totals = per_home_totals(out_json)
            print(f"PERHOME {home}: totals {json.dumps(totals)} -> {out_json}")
            if totals["errors"]:
                failures.append(home)
        except Exception as ex:
            print(f"PERHOME {home}: FAIL reading {out_json}: {ex}")
            failures.append(home)
    if failures:
        print(f"bench_all: per-home failures: {failures}")
        return 2
    print("bench_all: OK (main bench errors_zero asserted; per-home regen done)")
    return 0


if __name__ == "__main__":
    sys.exit(main())