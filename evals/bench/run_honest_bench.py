#!/usr/bin/env python3
import argparse
import csv
import hashlib
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent.parent
SEED = 20261227
ENGINES = ["rust", "go", "blood", "python"]
TOOLS = ["read", "write", "regex", "glob"]
PY_SCRIPT = {"read": "edit-read.py", "write": "edit-write.py", "regex": "edit-regex.py", "glob": "edit-glob.py"}
OPS = ["startup_help", "read_small", "read_large", "write_small", "write_large", "regex_search", "regex_replace", "glob_tree"]


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tool_paths(engine):
    if engine == "rust":
        return {t: REPO / "rust" / "dist" / f"editrs-{t}.exe" for t in TOOLS}
    if engine == "go":
        return {t: REPO / "go" / "dist" / f"edit-{t}.exe" for t in TOOLS}
    if engine == "blood":
        return {t: REPO / "blood" / "dist" / f"blood-forge-{t}.exe" for t in TOOLS}
    return {t: REPO / "python" / PY_SCRIPT[t] for t in TOOLS}


def engine_cmds(engine):
    paths = tool_paths(engine)
    if engine == "python":
        return {t: [sys.executable, str(p)] for t, p in paths.items()}
    return {t: [str(p)] for t, p in paths.items()}


def probe(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        text = (r.stdout or r.stderr or "").strip().splitlines()
        return text[0].strip() if text else f"rc={r.returncode} no output"
    except Exception as ex:
        return f"UNAVAILABLE {type(ex).__name__}: {ex}"


def blood_exe():
    env = os.environ.get("BLOOD_EXE")
    if env:
        return env
    cand = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Blood" / "bin" / "blood.exe"
    if cand.is_file():
        return str(cand)
    return shutil.which("blood") or "blood"


def git_info():
    def run(args):
        try:
            r = subprocess.run(["git", "-C", str(REPO)] + args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            return (r.stdout or "").strip()
        except Exception as ex:
            return f"UNAVAILABLE {ex}"
    status = run(["status", "--porcelain"])
    return {"head": run(["rev-parse", "HEAD"]), "dirty_file_count": len([ln for ln in status.splitlines() if ln.strip()]) if status else 0}


def gen_fixtures(master):
    rng = random.Random(SEED)
    master.mkdir(parents=True, exist_ok=True)
    small = master / "small.txt"
    small.write_text("".join(f"line{i}\n" for i in range(1, 11)), encoding="utf-8")
    huge_lines = 200001
    huge = master / "large.txt"
    with huge.open("w", encoding="utf-8", newline="\n") as fh:
        for i in range(1, huge_lines + 1):
            if i == huge_lines:
                fh.write(f"line_{i:06d} filler HUGE_NEEDLE end\n")
            elif i % 50000 == 0:
                fh.write(f"line_{i:06d} filler needle_{i} tail\n")
            else:
                fh.write(f"line_{i:06d} filler text for benchmark row {i} padding {i * 7 % 997}\n")
    corpus = master / "corpus"
    corpus_files = []
    for idx in range(650):
        sub = corpus / f"d{idx % 10:02d}"
        sub.mkdir(parents=True, exist_ok=True)
        p = sub / f"f{idx:04d}.txt"
        body = [f"corpus file {idx} line {j} seeded {rng.randrange(1000000)} filler" for j in range(500)]
        if idx == 7:
            body.append("BENCH_NEEDLE_LITERAL planted here")
        if idx == 9:
            body.append("bench_regex_12345 planted here")
        p.write_text("\n".join(body) + "\n", encoding="utf-8")
        corpus_files.append(p)
    corpus_hash = hashlib.sha256()
    for p in sorted(corpus_files, key=lambda x: x.relative_to(corpus).as_posix()):
        corpus_hash.update(p.relative_to(corpus).as_posix().encode("utf-8"))
        corpus_hash.update(bytes.fromhex(sha256_file(p)))
    meta = {
        "small.txt": {"bytes": small.stat().st_size, "sha256": sha256_file(small)},
        "large.txt": {"bytes": huge.stat().st_size, "lines": huge_lines, "sha256": sha256_file(huge)},
        "corpus": {"files": len(corpus_files), "bytes": sum(p.stat().st_size for p in corpus_files), "aggregate_sha256": corpus_hash.hexdigest()},
    }
    ctx = {"small": small, "large": huge, "corpus": corpus, "corpus_files": corpus_files,
           "rel_files": [p.relative_to(corpus).as_posix() for p in corpus_files], "huge_lines": huge_lines}
    return meta, ctx


def warm(paths):
    for p in paths:
        try:
            Path(p).read_bytes()
        except OSError:
            pass


def timed(cmd, cwd=None):
    t0 = time.perf_counter()
    r = subprocess.run(list(cmd), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    return r.returncode, (time.perf_counter() - t0) * 1000.0, r.stdout or "", r.stderr or ""


def prepare(op, cmds, master, work):
    work.mkdir(parents=True, exist_ok=True)
    if op == "startup_help":
        return {"cmd": cmds["read"] + ["--help"], "cwd": None, "warm": [], "dest": None}
    if op == "read_small":
        return {"cmd": cmds["read"] + ["read", str(master["small"]), "--head=3"], "cwd": None, "warm": [master["small"]], "dest": None}
    if op == "read_large":
        return {"cmd": cmds["read"] + ["read", str(master["large"]), "--tail=5"], "cwd": None, "warm": [master["large"]], "dest": None}
    if op == "write_small":
        dest = work / "out-small.txt"
        return {"cmd": cmds["write"] + ["write", str(dest), "--text", "benchmark-small-write-7f3a", "--no-backup", "--no-fsync"], "cwd": None, "warm": [], "dest": dest}
    if op == "write_large":
        dest = work / "out-large.txt"
        return {"cmd": cmds["write"] + ["write", str(dest), "--from", str(master["large"]), "--no-backup", "--no-fsync"], "cwd": None, "warm": [master["large"]], "dest": dest}
    if op == "regex_search":
        return {"cmd": cmds["regex"] + ["grep", r"bench_regex_[0-9]+"] + master["rel_files"], "cwd": str(master["corpus"]), "warm": list(master["corpus_files"]), "dest": None}
    if op == "regex_replace":
        dest = work / "large-copy.txt"
        shutil.copyfile(master["large"], dest)
        n = master["huge_lines"]
        return {"cmd": cmds["regex"] + ["regex", str(dest), f"line_{n:06d} filler (HUGE_NEEDLE)", rf"line_{n:06d} filler (\1)", "--count=1", "--no-backup"], "cwd": None, "warm": [dest], "dest": dest}
    if op == "glob_tree":
        return {"cmd": cmds["glob"] + ["glob", "**/*.txt", f"--root={master['corpus']}"], "cwd": None, "warm": list(master["corpus_files"]), "dest": None}
    raise ValueError(op)


def output_digest(op, prep, stdout):
    if op == "startup_help":
        return None
    if prep["dest"] is not None and Path(prep["dest"]).is_file():
        return sha256_file(prep["dest"])
    return hashlib.sha256(stdout.encode("utf-8")).hexdigest()


def stats(runs):
    if not runs:
        return {"median_ms": None, "min_ms": None, "max_ms": None, "stdev_ms": None, "runs_ms": []}
    return {"median_ms": round(statistics.median(runs), 3), "min_ms": round(min(runs), 3),
            "max_ms": round(max(runs), 3), "stdev_ms": round(statistics.stdev(runs), 3) if len(runs) > 1 else 0.0,
            "runs_ms": [round(x, 3) for x in runs]}


def run_op(op, engines, cmds_by_engine, master, scratch, reps, warmups):
    cells = {e: {"runs_ms": [], "errors": [], "warmup_errors": [], "output_sha256_first": None} for e in engines}
    for e in engines:
        for w in range(warmups):
            work = scratch / "warmup" / f"{op}-{e}-{w}"
            try:
                prep = prepare(op, cmds_by_engine[e], master, work)
                warm(prep["warm"])
                rc, ms, out, err = timed(prep["cmd"], cwd=prep["cwd"])
                if rc != 0:
                    cells[e]["warmup_errors"].append(f"warmup{w} rc={rc} stderr={err.strip()[:200]}")
            except Exception as ex:
                cells[e]["warmup_errors"].append(f"warmup{w} {type(ex).__name__}: {ex}")
            shutil.rmtree(work, ignore_errors=True)
    for rep in range(reps):
        for e in engines:
            work = scratch / "work" / f"{op}-{e}-{rep}"
            try:
                prep = prepare(op, cmds_by_engine[e], master, work)
                warm(prep["warm"])
                rc, ms, out, err = timed(prep["cmd"], cwd=prep["cwd"])
                if rc != 0:
                    cells[e]["errors"].append(f"rep{rep} rc={rc} stderr={err.strip()[:200]}")
                else:
                    cells[e]["runs_ms"].append(round(ms, 3))
                    if cells[e]["output_sha256_first"] is None:
                        cells[e]["output_sha256_first"] = output_digest(op, prep, out)
            except Exception as ex:
                cells[e]["errors"].append(f"rep{rep} {type(ex).__name__}: {ex}")
            shutil.rmtree(work, ignore_errors=True)
    result = {}
    for e in engines:
        cell = dict(cells[e])
        cell.update(stats(cell.pop("runs_ms")))
        result[e] = cell
    digests = {e: c["output_sha256_first"] for e, c in result.items() if c["output_sha256_first"] is not None}
    parity_same = len(set(digests.values())) <= 1 if digests else None
    meds = {e: c["median_ms"] for e, c in result.items() if c["median_ms"] is not None}
    winner = min(meds, key=meds.get) if meds else None
    tied = sorted([e for e, m in meds.items() if winner is not None and m <= meds[winner] * 1.05]) if winner else []
    return {"winner": winner, "tie_within_1_05x": tied, "output_parity_same": parity_same,
            "output_sha256_by_engine": digests, "engines": result}


def parity_ok(op_name, parity):
    if op_name == "startup_help":
        return parity in (True, None)
    return parity is True


def render_md(res):
    p = res["provenance"]
    L = []
    L.append("# blood-forge benchmarks - honest per-operation results (Blood product vs Rust/Go/Python baselines)")
    L.append("")
    L.append("Generated by `evals/bench/run_honest_bench.py` from `benchmarks.json` (both in `docs/reports/`). Do not hand-edit numbers; re-run the command below.")
    L.append("")
    L.append(f"- Reproduce (repo root): `python evals/bench/run_honest_bench.py --reps {res['protocol']['reps']}`")
    L.append(f"- Date (UTC): {res['date']} | Host: {p['host']} | OS: {p['os']} | CPU: {p['cpu']}")
    L.append(f"- Git HEAD: `{p['git']['head']}` (dirty files at build time: {p['git']['dirty_file_count']}; binaries were built from this working tree, so HEAD alone does not pin the timed code — per-binary SHA-256 below does)")
    L.append(f"- Errors zero: {res['errors_zero']} | Timed reps per op per engine: {res['protocol']['reps']} | Warmup runs per op per engine (untimed): {res['protocol']['warmups']}")
    L.append("")
    L.append("## Versions and binary pins")
    L.append("")
    L.append("| Engine | Version | Tool | Bytes | SHA-256 (first 12) |")
    L.append("|---|---|---|---|---|")
    for eng in ENGINES:
        if eng not in p["binaries"]:
            L.append(f"| {eng} | {p['versions'].get(eng, 'unknown')} | MISSING: {p['missing_engines'].get(eng, '')} | - | - |")
            continue
        for tool, info in p["binaries"][eng].items():
            L.append(f"| {eng} | {p['versions'].get(eng, 'unknown')} | {tool} | {info['bytes']} | `{info['sha256'][:12]}` |")
    L.append("")
    L.append("Full SHA-256 values are in `benchmarks.json`. Python has no build step; its pin covers the four `python/edit-*.py` entry scripts (package code is pinned by the git/dirty note above).")
    L.append("")
    L.append("## Methodology")
    L.append("")
    L.append("- Level: real CLI process spawn per timed run (agent-realistic). No in-process timing.")
    L.append(f"- Fixtures (seed {SEED}, generated under `$env:TEMP` scratch and deleted after; hashes in `benchmarks.json`): small.txt {res['fixtures']['small.txt']['bytes']}B; large.txt {res['fixtures']['large.txt']['bytes']}B / {res['fixtures']['large.txt']['lines']} lines; corpus {res['fixtures']['corpus']['files']} files / {res['fixtures']['corpus']['bytes']}B.")
    L.append("- Same fixture bytes for every engine. Mutating ops get a fresh copy/destination per timed run. Fixture files are warm-read (bytes read and discarded) immediately before each timed run so first-touch OS cost is excluded equally. Untimed warmup executions per op per engine precede timed reps (count in the header line above).")
    L.append("- Strictly sequential. Engines are interleaved rep-by-rep (rep-major round-robin) so thermal or background drift hits all engines evenly. Reported value is the median of timed reps; spread is shown as min–max and stored with every raw run in `benchmarks.json` / `benchmarks.csv`.")
    L.append("- Output parity is checked per op: first timed run stdout (or destination-file hash for writes) must be byte-identical across engines, else `output_parity_same` is false in the raw data.")
    L.append("- Regex ops use patterns every engine accepts with identical semantics (grep pattern has no backreference/lookahead; replace uses a `\\1` replacement reference, which SPEC allows in all engines). Python-only pattern constructs are a capability advantage, excluded here so speed compares like-for-like work.")
    L.append("- Tie band: within 1.05x of the best median counts as a tie. Every op is published, lowest and highest alike.")
    L.append("")
    L.append("## Per-operation winners")
    L.append("")
    L.append("| Operation | What it does | Winner | Tie (within 1.05x) | Parity |")
    L.append("|---|---|---|---|---|")
    for op in OPS:
        cell = res["ops"][op]
        L.append(f"| {op} | {res['op_descriptions'][op]} | {cell['winner'] or 'FAILED'} | {', '.join([e for e in cell['tie_within_1_05x'] if e != cell['winner']]) or '-'} | {cell['output_parity_same']} |")
    L.append("")
    L.append("## Full results (median ms, spread = min–max over timed reps)")
    L.append("")
    L.append("| Operation | Engine | Median ms | Min ms | Max ms | Stdev ms | vs best | Errors |")
    L.append("|---|---|---|---|---|---|---|---|")
    for op in OPS:
        cell = res["ops"][op]
        meds = {e: c["median_ms"] for e, c in cell["engines"].items() if c["median_ms"] is not None}
        best = min(meds.values()) if meds else None
        for eng in ENGINES:
            if eng not in cell["engines"]:
                L.append(f"| {op} | {eng} | MISSING | - | - | - | - | 0 |")
                continue
            c = cell["engines"][eng]
            med = c["median_ms"]
            vs = f"{med / best:.2f}x" if (med is not None and best) else "FAIL"
            errs = len(c["errors"]) + len(c["warmup_errors"])
            L.append(f"| {op} | {eng} | {med} | {c['min_ms']} | {c['max_ms']} | {c['stdev_ms']} | {vs} | {errs} |")
    L.append("")
    L.append("## Startup versus throughput")
    L.append("")
    su = res["ops"]["startup_help"]["engines"]
    parts = ", ".join([f"{e} {su[e]['median_ms']}ms" if e in su and su[e]["median_ms"] is not None else f"{e} FAILED/MISSING" for e in ENGINES])
    L.append(f"- Spawn floor (`<read-tool> --help` median, process start + help only): {parts}. Every CLI op pays this floor before any work, so small ops are mostly startup cost.")
    L.append("- Throughput signal is the large ops: `read_large`, `write_large`, and `regex_replace` each move or scan the full multi-MB fixture, so differences there beyond the spawn floors above are work throughput, not startup. Compare e.g. `write_large` median minus that engine's startup median for a rough work-only estimate; the raw medians above are the measured truth.")
    L.append("")
    L.append("## Honest losses")
    L.append("")
    for op in OPS:
        cell = res["ops"][op]
        meds = {e: c["median_ms"] for e, c in cell["engines"].items() if c["median_ms"] is not None}
        if not meds:
            L.append(f"- {op}: every engine failed or was missing. See raw errors in `benchmarks.json`.")
            continue
        best_name = cell["winner"]
        for eng in ENGINES:
            if eng == best_name:
                continue
            c = cell["engines"].get(eng)
            if c is None:
                L.append(f"- {op}: {eng} missing ({p['missing_engines'].get(eng, 'not built')}).")
            elif c["median_ms"] is None:
                L.append(f"- {op}: {eng} FAILED (errors: {c['errors'][:2] or c['warmup_errors'][:2]}).")
            elif eng in cell["tie_within_1_05x"]:
                L.append(f"- {op}: {eng} ties {best_name} ({c['median_ms']}ms vs {meds[best_name]}ms, within 1.05x).")
            else:
                L.append(f"- {op}: {eng} loses to {best_name} ({c['median_ms']}ms vs {meds[best_name]}ms, {c['median_ms'] / meds[best_name]:.2f}x).")
    L.append("")
    L.append("## Freshness")
    L.append("")
    L.append(f"Label this table STALE and regenerate (`python evals/bench/run_honest_bench.py --reps {res['protocol']['reps']}`) after any engine version change, host change, or 90 days, whichever comes first. Windows numbers never transfer to another OS or architecture.")
    L.append("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Honest blood-forge bench: Blood product vs Rust/Go/Python baselines (CLI spawn included)")
    ap.add_argument("--reps", type=int, default=9)
    ap.add_argument("--warmups", type=int, default=2)
    ap.add_argument("--out-dir", default=str(REPO / "docs" / "reports"))
    ap.add_argument("--keep-scratch", action="store_true")
    args = ap.parse_args(argv)
    reps = max(7, args.reps)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    engines, missing, binaries = [], {}, {}
    for eng in ENGINES:
        paths = tool_paths(eng)
        bad = [t for t, p in paths.items() if not p.is_file()]
        if bad:
            missing[eng] = f"missing tools {bad} under {paths[bad[0]].parent}"
            continue
        engines.append(eng)
        binaries[eng] = {t: {"path": str(p), "bytes": p.stat().st_size, "sha256": sha256_file(p)} for t, p in paths.items()}
    if not engines:
        print(f"no engines available; missing={missing}")
        return 2
    cmds_by_engine = {e: engine_cmds(e) for e in engines}
    versions = {
        "python": f"Python {sys.version.split()[0]}",
        "go": probe(["go", "version"]) if shutil.which("go") else "UNAVAILABLE go not on PATH",
        "rust": probe(["rustc", "--version"]) if shutil.which("rustc") else "UNAVAILABLE rustc not on PATH",
        "blood": probe([blood_exe(), "--version"]),
    }
    scratch = Path(tempfile.mkdtemp(prefix="blood-forge-honest-bench-"))
    print(f"honest-bench: engines={engines} reps={reps} warmups={args.warmups} scratch={scratch}")
    meta = master = None
    ops = {}
    try:
        meta, master = gen_fixtures(scratch / "master")
        for op in OPS:
            print(f"  {op} ...", flush=True)
            ops[op] = run_op(op, engines, cmds_by_engine, master, scratch, reps, args.warmups)
    finally:
        if not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    errors_zero = (not missing) and all(not c["errors"] and not c["warmup_errors"] and c["median_ms"] is not None
                                        for op in ops.values() for c in op["engines"].values())
    parity_all = all(parity_ok(op_name, op["output_parity_same"]) for op_name, op in ops.items())
    cpu = probe(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"])
    if cpu.startswith("UNAVAILABLE") or not cpu:
        cpu = platform.processor() or "unknown"
    res = {
        "generated_by": "evals/bench/run_honest_bench.py",
        "reproduce": f"python evals/bench/run_honest_bench.py --reps {reps}",
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "errors_zero": bool(errors_zero),
        "output_parity_all_same": bool(parity_all),
        "protocol": {"level": "CLI process spawn per timed run", "reps": reps, "warmups": args.warmups,
                     "sequential": True, "interleave": "rep-major round-robin across engines",
                     "fresh_copy_for_mutating_ops": True, "warm_read_before_timing": True,
                     "scratch": "$env:TEMP (deleted after run unless --keep-scratch)", "tie_band": "within 1.05x of best median"},
        "op_descriptions": {
            "startup_help": "spawn floor: <read-tool> --help (rc0)",
            "read_small": "read --head=3 on small.txt",
            "read_large": "read --tail=5 on large.txt (multi-MB)",
            "write_small": "write --text to a fresh file (--no-backup --no-fsync)",
            "write_large": "write --from large.txt to a fresh file (--no-backup --no-fsync)",
            "regex_search": "grep regex bench_regex_[0-9]+ over 650-file corpus",
            "regex_replace": "regex replace count=1 at end of large.txt copy (--no-backup)",
            "glob_tree": "glob **/*.txt over 650-file corpus",
        },
        "fixtures": meta,
        "ops": ops,
        "provenance": {"host": "local", "os": platform.platform(), "cpu": cpu, "versions": versions,
                       "binaries": binaries, "missing_engines": missing, "git": git_info()},
    }
    (out_dir / "benchmarks.json").write_text(json.dumps(res, indent=1), encoding="utf-8", newline="\n")
    with open(out_dir / "benchmarks.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["op", "engine", "median_ms", "min_ms", "max_ms", "stdev_ms", "reps", "errors", "winner", "vs_best", "output_parity_same"])
        for op in OPS:
            cell = ops[op]
            meds = {e: c["median_ms"] for e, c in cell["engines"].items() if c["median_ms"] is not None}
            best = min(meds.values()) if meds else None
            for eng in ENGINES:
                c = cell["engines"].get(eng)
                if c is None:
                    w.writerow([op, eng, "MISSING", "", "", "", 0, 0, cell["winner"], "", cell["output_parity_same"]])
                else:
                    vs = round(c["median_ms"] / best, 4) if (c["median_ms"] is not None and best) else ""
                    w.writerow([op, eng, c["median_ms"], c["min_ms"], c["max_ms"], c["stdev_ms"], len(c["runs_ms"]), len(c["errors"]) + len(c["warmup_errors"]), cell["winner"], vs, cell["output_parity_same"]])
    (out_dir / "BENCHMARKS.md").write_text(render_md(res), encoding="utf-8", newline="\n")
    print(f"wrote {out_dir / 'BENCHMARKS.md'}")
    print(f"wrote {out_dir / 'benchmarks.json'} and {out_dir / 'benchmarks.csv'}")
    for op in OPS:
        cell = ops[op]
        line = ", ".join([f"{e}={cell['engines'][e]['median_ms']}ms" if e in cell["engines"] else f"{e}=MISSING" for e in ENGINES])
        print(f"{op}: winner={cell['winner']} parity={cell['output_parity_same']} | {line}")
    print(f"ASSERT errors_zero={errors_zero} parity_all={parity_all}")
    if not errors_zero:
        for op_name, cell in ops.items():
            for eng, c in cell["engines"].items():
                if c["errors"] or c["warmup_errors"] or c["median_ms"] is None:
                    print(f"FAIL {op_name} {eng}: errors={c['errors'][:3]} warmup={c['warmup_errors'][:3]} median={c['median_ms']}")
    if not parity_all:
        for op_name, cell in ops.items():
            if not parity_ok(op_name, cell["output_parity_same"]):
                print(f"FAIL parity {op_name}: parity={cell['output_parity_same']} digests={cell.get('output_sha256_by_engine')}")
    if not errors_zero or not parity_all:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())



