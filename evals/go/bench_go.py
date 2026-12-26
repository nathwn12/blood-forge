#!/usr/bin/env python3
"""Go-home speed bench: per-tool medians, warm fixtures, sequential runs.

Reuses the evals/ fixture sizes and the warm-read + fresh-copy protocol
of evals/bench_evals.py (see its docstring: a freshly written file costs
~170ms per 1.9MB on its first read on this host, so fixtures are warm-read
immediately before timing).  Tools run strictly one after another; this
bench never parallelises.

Usage:
  python bench_go.py                      # all 4 tools, 7 rounds
  python bench_go.py --tool read,glob     # subset (also --rounds, --quick)
  python bench_go.py --json out.json      # write JSON report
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
REPO = SCRIPT_DIR.parent.parent
TOOL_EXE = {"read": "edit-read", "write": "edit-write", "regex": "edit-regex", "glob": "edit-glob"}


def warm(paths):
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


def _med_hash(w, fx):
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


def _small_write_append(w, fx):
    f = _copy(fx, w, "text/lf.txt")
    return (["append", str(f), "--text", "tail line\n", "--no-backup"], None, None, [f], 0)


# (tool, case name, size, setup) -- same fixture sizes as evals/bench_evals.py
BENCH = [
    ("read", "read_head_small", "small", _small_read),
    ("write", "replace_small", "small", _small_replace),
    ("write", "append_small", "small", _small_write_append),
    ("read", "read_mid_medium", "medium", _med_read_mid),
    ("regex", "grep_literal_medium", "medium", _med_grep_literal),
    ("regex", "grep_regex_medium", "medium", _med_grep_regex),
    ("read", "hash_medium", "medium", _med_hash),
    ("glob", "glob_tree_starstar", "medium", _med_glob_tree),
    ("read", "read_tail_huge", "large", _large_read_tail),
    ("regex", "grep_huge", "large", _large_grep),
    ("regex", "regex_replace_huge", "large", _large_regex_replace),
]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Go-home per-tool speed bench (medians)")
    ap.add_argument("--tool", default="", help="comma list subset: read,write,regex,glob")
    ap.add_argument("--rounds", type=int, default=7)
    ap.add_argument("--quick", action="store_true", help="3 rounds, skip large cases")
    ap.add_argument("--bin-dir", default=str(REPO / "go" / "dist"))
    ap.add_argument("--fixtures", default=str(Path(tempfile.gettempdir()) / "forgers-evals-fixtures"))
    ap.add_argument("--work", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)

    rounds = 3 if args.quick else args.rounds
    requested = {t.strip().removeprefix("edit-") for t in args.tool.split(",") if t.strip()}
    bins, missing = {}, []
    for tool in ("read", "write", "regex", "glob"):
        if requested and tool not in requested:
            continue
        exe = Path(args.bin_dir) / (TOOL_EXE[tool] + ".exe")
        if exe.is_file():
            bins[tool] = [str(exe)]
        else:
            missing.append(tool)
    if missing:
        print(f"MISSING tool binaries: {', '.join(missing)} (looked in {args.bin_dir})")
        print("Build: cd go && go build -o dist/edit-read.exe ./cmd/edit-read "
              "&& go build -o dist/edit-write.exe ./cmd/edit-write "
              "&& go build -o dist/edit-regex.exe ./cmd/edit-regex "
              "&& go build -o dist/edit-glob.exe ./cmd/edit-glob")
        return 2
    if not bins:
        print("no tools requested; nothing to bench")
        return 2

    cases = [c for c in BENCH if c[0] in bins and not (args.quick and c[2] == "large")]
    need_huge = any(c[2] == "large" for c in cases)
    fx = Path(args.fixtures)
    if not (fx / "text" / "lf.txt").is_file() or (need_huge and not (fx / "text" / "huge.txt").is_file()):
        sys.path.insert(0, str(REPO / "evals"))
        import gen_fixtures as gf
        print(f"generating fixtures -> {fx} (huge={need_huge})")
        gf.generate(fx, include_huge=need_huge, refresh_manifest=False)

    work_root = Path(args.work) if args.work else Path(tempfile.gettempdir()) / f"forgers-go-bench-{id(args)}"
    work_root.mkdir(parents=True, exist_ok=True)
    print(f"bench: {len(cases)} cases x {rounds} rounds x {len(bins)} tools (fixtures warm-read before timing; sequential)")
    try:
        results = {}
        for tool, name, size, setup in cases:
            results[name] = {"tool": tool, "ability": tool, "size": size, "median_ms": {}, "runs_ms": {}, "errors": {}}
            cmd = bins[tool]
            runs, errors = [], []
            for rnd in range(rounds):
                w = work_root / f"{name}-{tool}-{rnd}"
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
            results[name]["runs_ms"][tool] = runs
            results[name]["median_ms"][tool] = round(statistics.median(runs), 3) if runs else None
            if errors:
                results[name]["errors"][tool] = errors
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    tool_sorted = sorted(bins)
    header = "case                       " + "  ".join(f"{TOOL_EXE[t]:>10s}" for t in tool_sorted) + "   winner"
    print("\n" + header)
    print("-" * len(header))
    for name, r in results.items():
        cells = []
        for t in tool_sorted:
            v = r["median_ms"].get(t)
            cells.append(f"{v:10.3f}" if v is not None else "         -")
        meds = {t: v for t, v in r["median_ms"].items() if v is not None}
        winner = TOOL_EXE[min(meds, key=meds.get)] if meds else "-"
        print(f"{name:27s}" + "  ".join(cells) + f"   {winner}")
        for t, errs in r["errors"].items():
            print(f"  ERROR {t} {name}: {'; '.join(errs[:3])}")

    if args.json:
        Path(args.json).write_text(json.dumps({"rounds": rounds, "missing_tools": missing, "cases": results}, indent=1), encoding="utf-8")
        print(f"json report -> {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())