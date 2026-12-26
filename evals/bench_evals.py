#!/usr/bin/env python3
"""Speed harness for the forgers evals: median ms per engine per case.

Correctness is run_evals.py's job; this bench reuses the same generated
fixtures and only measures.  Protocol mirrors results/hailmary/bench.py:
fixtures are warm-read (bytes read and discarded) immediately before each
timed run, because on this host a freshly written file costs ~170ms per
1.9MB on its first read (OS filter scan) -- identical for every engine, so
without warming you would measure the filter, not the wrappers.

Usage:
  python bench_evals.py                    # all available engines, 7 rounds
  python bench_evals.py --engine rust,go --rounds 5
  python bench_evals.py --quick            # 3 rounds, skip large (200k-line) cases
  python bench_evals.py --json out.json
"""
import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from run_evals import discover_engines  # noqa: E402  (shared engine discovery + build hints)


def warm(paths):
    # Warm-fixture note (see docstring): first-read OS cost ~170ms/1.9MB here.
    for p in paths:
        try:
            Path(p).read_bytes()
        except OSError:
            pass


def timed(cmd, args, inp=None, cwd=None):
    t0 = time.perf_counter()
    r = subprocess.run(list(cmd) + [str(a) for a in args], input=inp, cwd=cwd,
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=180)
    return r.returncode, (time.perf_counter() - t0) * 1000.0


# Each bench case: (ability, name, size, setup(workdir, fx) -> (args, inp, cwd, warm_paths, want_rc))
def _copy(fx, work, rel):
    src = Path(fx).joinpath(*rel.split("/"))
    dst = Path(work).joinpath(*rel.split("/"))
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    return dst


def _small_read(w, fx):
    f = _copy(fx, w, "text/lines.txt")
    return (["read", str(f), "--head=3"], None, None, [f], 0)


def _small_replace(w, fx):
    f = _copy(fx, w, "text/lf.txt")
    return (["replace", str(f), "beta", "BETA", "--no-backup"], None, None, [f], 0)


def _med_read_mid(w, fx):
    f = _copy(fx, w, "text/medium.txt")
    return (["read", str(f), "--lines=2500-2510"], None, None, [f], 0)


def _med_grep_literal(w, fx):
    f = _copy(fx, w, "text/medium.txt")
    return (["grep", "medium needle middle", str(f)], None, None, [f], 0)


def _med_grep_regex(w, fx):
    f = _copy(fx, w, "text/medium.txt")
    return (["grep", r"line 00[0-9]+ value", str(f)], None, None, [f], 0)


def _med_hash_check(w, fx):
    f = _copy(fx, w, "text/medium.txt")
    return (["hash", str(f)], None, None, [f], 0)


def _med_glob_tree(w, fx):
    root = Path(w) / "tree"
    shutil.copytree(Path(fx) / "tree", root, dirs_exist_ok=True)
    warm_paths = [p for p in root.rglob("*") if p.is_file()]
    return (["glob", "**/*.txt", f"--root={root}"], None, None, warm_paths, 0)


def _large_read_tail(w, fx):
    f = _copy(fx, w, "text/huge.txt")
    return (["read", str(f), "--tail=5"], None, None, [f], 0)


def _large_grep(w, fx):
    f = _copy(fx, w, "text/huge.txt")
    return (["grep", "HUGE_NEEDLE", str(f)], None, None, [f], 0)


def _large_regex_replace(w, fx):
    f = _copy(fx, w, "text/huge.txt")
    return (["regex", str(f), r"line_200001 filler (HUGE_NEEDLE)", r"line_200001 filler (\1)", "--count=1", "--no-backup"],
            None, None, [f], 0)


BENCH = [
    ("read", "read_head_small", "small", _small_read),
    ("write", "replace_small", "small", _small_replace),
    ("read", "read_mid_medium", "medium", _med_read_mid),
    ("regex", "grep_literal_medium", "medium", _med_grep_literal),
    ("regex", "grep_regex_medium", "medium", _med_grep_regex),
    ("cross", "hash_medium", "medium", _med_hash_check),
    ("glob", "glob_tree_starstar", "medium", _med_glob_tree),
    ("read", "read_tail_huge", "large", _large_read_tail),
    ("regex", "grep_huge", "large", _large_grep),
    ("regex", "regex_replace_huge", "large", _large_regex_replace),
]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Forgers evals speed bench (medians)")
    ap.add_argument("--engine", default="", help="comma list subset: rust,go,blood,python")
    ap.add_argument("--rounds", type=int, default=7)
    ap.add_argument("--quick", action="store_true", help="3 rounds, skip large cases")
    ap.add_argument("--fixtures", default=str(Path(tempfile.gettempdir()) / "forgers-evals-fixtures"))
    ap.add_argument("--work", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)

    rounds = 3 if args.quick else args.rounds
    requested = {e.strip() for e in args.engine.split(",") if e.strip()}
    engines, missing = discover_engines(requested)
    for name, hint in missing.items():
        print(f"MISSING engine {name}: not found. Build it: {hint}")
    if not engines:
        print("no engines available; nothing to bench")
        return 2

    cases = [c for c in BENCH if not (args.quick and c[2] == "large")]
    need_huge = any(c[2] == "large" for c in cases)
    fx = Path(args.fixtures)
    if not (fx / "text" / "lf.txt").is_file() or (need_huge and not (fx / "text" / "huge.txt").is_file()):
        import gen_fixtures as gf
        print(f"generating fixtures -> {fx} (huge={need_huge})")
        gf.generate(fx, include_huge=need_huge, refresh_manifest=False)

    work_root = Path(args.work) if args.work else Path(tempfile.gettempdir()) / f"forgers-evals-bench-{id(args)}"
    work_root.mkdir(parents=True, exist_ok=True)
    print(f"bench: {len(cases)} cases x {rounds} rounds x {len(engines)} engines (fixtures warm-read before timing)")
    try:
        results = {}
        for ability, name, size, setup in cases:
            results[name] = {"ability": ability, "size": size, "median_ms": {}, "runs_ms": {}, "errors": {}}
            for engine in sorted(engines):
                cmd = engines[engine]
                runs, errors = [], []
                for rnd in range(rounds):
                    w = work_root / f"{name}-{engine}-{rnd}"
                    if w.exists():
                        shutil.rmtree(w, ignore_errors=True)
                    w.mkdir(parents=True)
                    argv, inp, cwd, warm_paths, want_rc = setup(w, fx)
                    warm(warm_paths)
                    try:
                        rc, ms = timed(cmd, argv, inp=inp, cwd=cwd)
                        if rc != want_rc:
                            errors.append(f"round{rnd} rc={rc} want {want_rc}")
                        else:
                            runs.append(round(ms, 3))
                    except Exception as e:
                        errors.append(f"round{rnd} {type(e).__name__}: {e}")
                    shutil.rmtree(w, ignore_errors=True)
                results[name]["runs_ms"][engine] = runs
                results[name]["median_ms"][engine] = round(statistics.median(runs), 3) if runs else None
                if errors:
                    results[name]["errors"][engine] = errors
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    eng_sorted = sorted(engines)
    header = "case                       " + "  ".join(f"{e:>10s}" for e in eng_sorted) + "   winner"
    print("\\n" + header)
    print("-" * len(header))
    for name, r in results.items():
        cells = []
        for e in eng_sorted:
            v = r["median_ms"].get(e)
            cells.append(f"{v:10.3f}" if v is not None else "         -")
        meds = {e: v for e, v in r["median_ms"].items() if v is not None}
        winner = min(meds, key=meds.get) if meds else "-"
        print(f"{name:27s}" + "  ".join(cells) + f"   {winner}")
        for e, errs in r["errors"].items():
            print(f"  ERROR {e} {name}: {'; '.join(errs[:3])}")

    if args.json:
        Path(args.json).write_text(json.dumps({"rounds": rounds, "missing_engines": missing, "cases": results}, indent=1), encoding="utf-8")
        print(f"json report -> {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
