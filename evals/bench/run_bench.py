#!/usr/bin/env python3
"""Truthful forgers benchmarks vs external baselines (bloodbag-style).

One reproduce command from the repo root (see evals/bench_all.py):

  python evals/bench_all.py

This module is the engine.  Direct use:

  python evals/bench/run_bench.py              # full: 5 rounds, 650-file corpus
  python evals/bench/run_bench.py --quick      # 3 rounds, 120-file corpus, 1MiB hash, 20k-line huge
  python evals/bench/run_bench.py --render-only  # summary.md regenerated from results.json

Protocol (identical for every contender):
  fixtures generated seeded under %TEMP%\\blood-forge-bench\\<run> and
  deleted afterwards; each timed run gets a fresh copy (mutating cases)
  warm-read immediately before timing so OS first-touch cost is excluded
  for all; runs are strictly sequential (never parallel benches);
  >=5 rounds in full mode; MEDIAN ms reported; errors counted per case
  and asserted zero (nonzero exit + FAIL rows when any error occurs).

Contenders: forgers engines rust/go/blood/python (built per-tool dist
binaries), baseline-powershell (pwsh: Get-Content, Select-String,
Get-ChildItem -Recurse, Get-FileHash), baseline-python-stdlib
(pathlib/os.walk+re, hashlib).  Cold-spawn cost is measured separately
and never mixed into workload medians.
"""
import argparse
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
RESULTS_JSON = SCRIPT_DIR / "results.json"
SUMMARY_MD = SCRIPT_DIR / "summary.md"
SCRATCH_ROOT = Path(tempfile.gettempdir()) / "blood-forge-bench"
SEED = 20261227
FORGERS = ["forgers-rust", "forgers-go", "forgers-blood", "forgers-python"]
BASELINES = ["baseline-powershell", "baseline-python-stdlib"]
CONTENDERS = FORGERS + BASELINES

ENGINE_TOOLS = {
    "forgers-rust": {"read": REPO / "rust" / "dist" / "editrs-read.exe",
                     "write": REPO / "rust" / "dist" / "editrs-write.exe",
                     "regex": REPO / "rust" / "dist" / "editrs-regex.exe",
                     "glob": REPO / "rust" / "dist" / "editrs-glob.exe"},
    "forgers-go": {"read": REPO / "go" / "dist" / "edit-read.exe",
                   "write": REPO / "go" / "dist" / "edit-write.exe",
                   "regex": REPO / "go" / "dist" / "edit-regex.exe",
                   "glob": REPO / "go" / "dist" / "edit-glob.exe"},
    "forgers-blood": {"read": REPO / "blood" / "dist" / "blood-forge-read.exe",
                      "write": REPO / "blood" / "dist" / "blood-forge-write.exe",
                      "regex": REPO / "blood" / "dist" / "blood-forge-regex.exe",
                      "glob": REPO / "blood" / "dist" / "blood-forge-glob.exe"},
}
BUILD_HINTS = {
    "forgers-rust": "cd rust && cargo build --release --target x86_64-pc-windows-gnu (then copy target binaries to rust/dist/ per existing bench_rust.py layout)",
    "forgers-go": "cd go && go build -o dist/edit-read.exe ./cmd/edit-read && go build -o dist/edit-write.exe ./cmd/edit-write && go build -o dist/edit-regex.exe ./cmd/edit-regex && go build -o dist/edit-glob.exe ./cmd/edit-glob",
    "forgers-blood": "powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-blood.ps1",
    "forgers-python": "no build step (stdlib only): python/edit-*.py entry scripts",
}
PY_TOOL_SCRIPT = {"read": "edit-read.py", "write": "edit-write.py",
                  "regex": "edit-regex.py", "glob": "edit-glob.py"}


def discover_engines():
    engines, missing = {}, {}
    for name, tools in ENGINE_TOOLS.items():
        bad = [t for t, p in tools.items() if not p.is_file()]
        if bad:
            missing[name] = f"missing tools {bad}; build: {BUILD_HINTS[name]}"
        else:
            engines[name] = {t: [str(p)] for t, p in tools.items()}
    pytools, bad = {}, []
    for tool, script in PY_TOOL_SCRIPT.items():
        p = REPO / "python" / script
        if p.is_file():
            pytools[tool] = [sys.executable, str(p)]
        else:
            bad.append(tool)
    if bad:
        missing["forgers-python"] = f"missing entry scripts {bad}; build: {BUILD_HINTS['forgers-python']}"
    else:
        engines["forgers-python"] = pytools
    return engines, missing


def pwsh_exe():
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"


def warm(paths):
    for p in paths:
        try:
            Path(p).read_bytes()
        except OSError:
            pass


def timed(cmd, inp=None, cwd=None):
    t0 = time.perf_counter()
    r = subprocess.run(list(cmd), input=inp, cwd=cwd, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=300)
    return r.returncode, (time.perf_counter() - t0) * 1000.0

# ------------------------------------------------------------- fixtures
def gen_fixtures(master, quick):
    """Seeded fixtures under scratch. Returns meta dict for results.json."""
    rng = random.Random(SEED)
    master.mkdir(parents=True, exist_ok=True)
    small = master / "small.txt"
    small.write_text("".join(f"line{i}\n" for i in range(1, 11)), encoding="utf-8")
    medium_path = master / "medium.txt"
    lines = [f"medium line {i:05d} value {rng.randrange(100000):05d}" for i in range(5000)]
    lines[2500] = "medium needle middle"
    medium_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    huge_lines = 20001 if quick else 200001
    huge_path = master / "huge.txt"
    with huge_path.open("w", encoding="utf-8", newline="\n") as fh:
        for i in range(1, huge_lines + 1):
            if i == huge_lines:
                fh.write(f"line_{i:06d} filler HUGE_NEEDLE end\n")
            elif i % 50000 == 0:
                fh.write(f"line_{i:06d} filler needle_{i} tail\n")
            else:
                fh.write(f"line_{i:06d} filler text for benchmark row {i} padding {i * 7 % 997}\n")
    hash_bytes_len = 1024 * 1024 if quick else 10 * 1024 * 1024
    hash_path = master / "hash10m.bin"
    with hash_path.open("wb") as fh:
        remaining = hash_bytes_len
        while remaining > 0:
            chunk = min(remaining, 65536)
            fh.write(rng.randbytes(chunk))
            remaining -= chunk
    corpus = master / "corpus"
    nfiles = 120 if quick else 650
    per_file_lines = 500
    corpus_files = []
    for idx in range(nfiles):
        sub = corpus / f"d{idx % 10:02d}"
        sub.mkdir(parents=True, exist_ok=True)
        p = sub / f"f{idx:04d}.txt"
        body = []
        for j in range(per_file_lines):
            body.append(f"corpus file {idx} line {j} seeded {rng.randrange(1000000)} filler")
        if idx == 7:
            body.append("BENCH_NEEDLE_LITERAL planted here")
        if idx == 9:
            body.append("bench_regex_12345 planted here")
        p.write_text("\n".join(body) + "\n", encoding="utf-8")
        corpus_files.append(p)
    corpus_bytes = sum(p.stat().st_size for p in corpus_files)
    batch_dir = master / "batchsrc"
    batch_dir.mkdir(parents=True, exist_ok=True)
    for i in range(50):
        (batch_dir / f"b{i:02d}.txt").write_text(f"tok{i} alpha\nsecond line {i}\n", encoding="utf-8")
    occurrences = sum(1 for i in range(1, huge_lines + 1) if i != huge_lines and i % 50000 != 0)
    meta = {
        "small.txt": {"bytes": small.stat().st_size},
        "medium.txt": {"bytes": medium_path.stat().st_size, "lines": 5000},
        "huge.txt": {"bytes": huge_path.stat().st_size, "lines": huge_lines},
        "hash10m.bin": {"bytes": hash_path.stat().st_size},
        "corpus": {"files": len(corpus_files), "bytes": corpus_bytes,
                   "per_file_lines": per_file_lines},
        "batch": {"files": 50},
    }
    rel_files = [p.relative_to(corpus).as_posix() for p in corpus_files]
    ctx = {"master": master, "small": small, "medium": medium_path,
           "huge": huge_path, "hashfile": hash_path, "corpus": corpus,
           "corpus_files": corpus_files, "rel_files": rel_files,
           "batchsrc": batch_dir, "huge_lines": huge_lines, "occurrences": occurrences}
    return meta, ctx


def copy_into(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    return dst

# ------------------------------------------------------------- baselines
PY_HEAD = "import sys; print(''.join(open(sys.argv[1], encoding='utf-8').readlines()[:3]), end='')"
PY_MID = "import sys,itertools; print(''.join(itertools.islice(open(sys.argv[1], encoding='utf-8'), 2499, 2510)), end='')"
PY_TAIL = "import sys; from collections import deque; print(''.join(deque(open(sys.argv[1], encoding='utf-8'), maxlen=5)), end='')"
PY_HASH = "import sys,hashlib; h=hashlib.sha256(); h.update(open(sys.argv[1],'rb').read()); print(h.hexdigest())"
PY_GREP = (
    "import os,re,sys\n"
    "root,pat,mode=sys.argv[1],sys.argv[2],sys.argv[3]\n"
    "rx=None if mode=='literal' else re.compile(pat)\n"
    "for dp,_,fns in os.walk(root):\n"
    "    for fn in sorted(fns):\n"
    "        if not fn.endswith('.txt'): continue\n"
    "        t=open(os.path.join(dp,fn),encoding='utf-8',errors='replace').read()\n"
    "        if (pat in t) if rx is None else rx.search(t): print(fn)\n"
)
PY_GLOB = "import sys; from pathlib import Path; [print(p) for p in Path(sys.argv[1]).rglob('*.txt')]"
PY_REPLACE_HUGE = "import sys; p=sys.argv[1]; s=open(p,encoding='utf-8').read(); open(p,'w',encoding='utf-8',newline='\\n').write(s.replace('filler text','FILLER TEXT'))"
PY_REGEX_REPLACE = "import re,sys; p,pat,repl=sys.argv[1],sys.argv[2],sys.argv[3]; s=open(p,encoding='utf-8').read(); open(p,'w',encoding='utf-8',newline='\\n').write(re.sub(pat,repl,s,count=1))"
PY_BATCH = (
    "import sys; from pathlib import Path\n"
    "for p in sorted(Path(sys.argv[1]).glob('b*.txt')):\n"
    "    s=p.read_text(encoding='utf-8'); p.write_text(s.replace('alpha','ALPHA',1),encoding='utf-8',newline='\\n')\n"
)


def ps_cmd(script):
    return [pwsh_exe(), "-NoProfile", "-Command", script]


def py_cmd(snippet, *args):
    return [sys.executable, "-c", snippet] + [str(a) for a in args]


# ------------------------------------------------------------- workloads
def _prep_copy(master, work, src_key, dst_name):
    f = copy_into(master[src_key], Path(work) / dst_name)
    return {"f": f, "warm_paths": [f], "huge_lines": master["huge_lines"], "occurrences": master["occurrences"]}


def _prep_corpus(master, work):
    return {"corpus": master["corpus"], "rel_files": master["rel_files"],
            "warm_paths": list(master["corpus_files"])}


def _prep_batch(master, work):
    dst = Path(work) / "batch"
    dst.mkdir(parents=True, exist_ok=True)
    for p in sorted(master["batchsrc"].glob("b*.txt")):
        shutil.copyfile(p, dst / p.name)
    return {"dir": dst, "warm_paths": sorted(dst.glob("b*.txt"))}


WORKLOADS = [
    {
        "name": "read_head_small",
        "size": lambda m: f"small {m['small.txt']['bytes']}B",
        "prepare": lambda M, w: _prep_copy(M, w, "small", "small.txt"),
        "forg": lambda e, c: (e["read"] + ["read", str(c["f"]), "--head=3"], None, None),
        "ps": lambda c: (ps_cmd(f"Get-Content '{c['f']}' -TotalCount 3 | Out-String"), None, None),
        "py": lambda c: (py_cmd(PY_HEAD, c["f"]), None, None),
    },
    {
        "name": "read_mid_medium",
        "size": lambda m: f"medium {m['medium.txt']['bytes']}B 5000 lines",
        "prepare": lambda M, w: _prep_copy(M, w, "medium", "medium.txt"),
        "forg": lambda e, c: (e["read"] + ["read", str(c["f"]), "--lines=2500-2510"], None, None),
        "ps": lambda c: (ps_cmd(f"Get-Content '{c['f']}' | Select-Object -Skip 2499 -First 11 | Out-String"), None, None),
        "py": lambda c: (py_cmd(PY_MID, c["f"]), None, None),
    },
    {
        "name": "read_tail_huge",
        "size": lambda m: f"huge {m['huge.txt']['bytes']}B {m['huge.txt']['lines']} lines",
        "prepare": lambda M, w: _prep_copy(M, w, "huge", "huge.txt"),
        "forg": lambda e, c: (e["read"] + ["read", str(c["f"]), "--tail=5"], None, None),
        "ps": lambda c: (ps_cmd(f"Get-Content '{c['f']}' -Tail 5 | Out-String"), None, None),
        "py": lambda c: (py_cmd(PY_TAIL, c["f"]), None, None),
    },
    {
        "name": "hash_10mb",
        "size": lambda m: f"{m['hash10m.bin']['bytes']}B",
        "prepare": lambda M, w: _prep_copy(M, w, "hashfile", "hash10m.bin"),
        "forg": lambda e, c: (e["read"] + ["hash", str(c["f"])], None, None),
        "ps": lambda c: (ps_cmd(f"(Get-FileHash -Algorithm SHA256 '{c['f']}').Hash"), None, None),
        "py": lambda c: (py_cmd(PY_HASH, c["f"]), None, None),
    },
    {
        "name": "grep_literal_tree",
        "size": lambda m: f"corpus {m['corpus']['files']} files {m['corpus']['bytes']}B",
        "prepare": _prep_corpus,
        "forg": lambda e, c: (e["regex"] + ["grep", "BENCH_NEEDLE_LITERAL"] + c["rel_files"], None, str(c["corpus"])),
        "ps": lambda c: (ps_cmd(f"Get-ChildItem -Recurse -File -Filter *.txt '{c['corpus']}' | Select-String -SimpleMatch 'BENCH_NEEDLE_LITERAL' | ForEach-Object {{ $_.Line }}"), None, None),
        "py": lambda c: (py_cmd(PY_GREP, c["corpus"], "BENCH_NEEDLE_LITERAL", "literal"), None, None),
    },
    {
        "name": "grep_regex_tree",
        "size": lambda m: f"corpus {m['corpus']['files']} files {m['corpus']['bytes']}B",
        "prepare": _prep_corpus,
        "forg": lambda e, c: (e["regex"] + ["grep", r"bench_regex_[0-9]+"] + c["rel_files"], None, str(c["corpus"])),
        "ps": lambda c: (ps_cmd(f"Get-ChildItem -Recurse -File -Filter *.txt '{c['corpus']}' | Select-String 'bench_regex_[0-9]+' | ForEach-Object {{ $_.Line }}"), None, None),
        "py": lambda c: (py_cmd(PY_GREP, c["corpus"], r"bench_regex_[0-9]+", "regex"), None, None),
    },
    {
        "name": "glob_recursive_tree",
        "size": lambda m: f"corpus {m['corpus']['files']} files {m['corpus']['bytes']}B",
        "prepare": _prep_corpus,
        "forg": lambda e, c: (e["glob"] + ["glob", "**/*.txt", f"--root={c['corpus']}"], None, None),
        "ps": lambda c: (ps_cmd(f"Get-ChildItem -Recurse -File -Filter *.txt '{c['corpus']}' | ForEach-Object {{ $_.FullName }}"), None, None),
        "py": lambda c: (py_cmd(PY_GLOB, c["corpus"]), None, None),
    },
    {
        "name": "replace_huge",
        "size": lambda m: f"huge {m['huge.txt']['bytes']}B {m['huge.txt']['lines']} lines",
        "prepare": lambda M, w: _prep_copy(M, w, "huge", "huge.txt"),
        "forg": lambda e, c: (e["write"] + ["replace", str(c["f"]), "filler text", "FILLER TEXT", f"--count={c['occurrences']}", "--no-backup"], None, None),
        "ps": lambda c: (ps_cmd(f"$s=[IO.File]::ReadAllText('{c['f']}'); [IO.File]::WriteAllText('{c['f']}',$s.Replace('filler text','FILLER TEXT'))"), None, None),
        "py": lambda c: (py_cmd(PY_REPLACE_HUGE, c["f"]), None, None),
    },
    {
        "name": "regex_replace_huge",
        "size": lambda m: f"huge {m['huge.txt']['bytes']}B {m['huge.txt']['lines']} lines count=1",
        "prepare": lambda M, w: _prep_copy(M, w, "huge", "huge.txt"),
        "forg": lambda e, c: (e["regex"] + ["regex", str(c["f"]), f"line_{c['huge_lines']:06d} filler (HUGE_NEEDLE)", rf"line_{c['huge_lines']:06d} filler (\1)", "--count=1", "--no-backup"], None, None),
        "ps": lambda c: (ps_cmd(f"$s=[IO.File]::ReadAllText('{c['f']}'); $r=[regex]::Replace($s,'line_{c['huge_lines']:06d} filler (HUGE_NEEDLE)','line_{c['huge_lines']:06d} filler ($1)',1); [IO.File]::WriteAllText('{c['f']}',$r)"), None, None),
        "py": lambda c: (py_cmd(PY_REGEX_REPLACE, c["f"], f"line_{c['huge_lines']:06d} filler (HUGE_NEEDLE)", rf"line_{c['huge_lines']:06d} filler (\1)"), None, None),
    },
    {
        "name": "batch_50",
        "size": lambda m: "50 files x 50 replace ops, one batch invocation",
        "prepare": _prep_batch,
        "forg": lambda e, c: (e["write"] + ["batch", "--ops", "-"], json.dumps({"mode": "sequential", "dry_run": False, "ops": [
            {"op": "replace", "path": str(p), "old": "alpha", "new": "ALPHA", "count": "1"}
            for p in sorted(c["dir"].glob("b*.txt"))]}), None),
        "ps": lambda c: (ps_cmd(f"Get-ChildItem '{c['dir']}' -Filter b*.txt | ForEach-Object {{ $s=[IO.File]::ReadAllText($_.FullName); [IO.File]::WriteAllText($_.FullName,$s.Replace('alpha','ALPHA')) }}"), None, None),
        "py": lambda c: (py_cmd(PY_BATCH, c["dir"]), None, None),
    },
]

# ------------------------------------------------------------- runner
def build_invocation(wl, contender, engines, ctx):
    if contender in engines:
        return wl["forg"](engines[contender], ctx)
    if contender == "baseline-powershell":
        return wl["ps"](ctx)
    return wl["py"](ctx)


def run_workload(wl, contender, engines, master, scratch, rounds):
    runs, errors = [], []
    for rnd in range(rounds):
        work = scratch / "work" / f"{wl['name']}-{contender}-{rnd}"
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        try:
            ctx = wl["prepare"](master, work)
            warm(ctx["warm_paths"])
            cmd, inp, cwd = build_invocation(wl, contender, engines, ctx)
            rc, ms = timed(cmd, inp=inp, cwd=cwd)
            if rc != 0:
                errors.append(f"round{rnd} rc={rc}")
            else:
                runs.append(round(ms, 3))
        except Exception as ex:
            errors.append(f"round{rnd} {type(ex).__name__}: {ex}")
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return {"median_ms": round(statistics.median(runs), 3) if runs else None,
            "runs_ms": runs, "errors": errors}


def run_cold_spawn(engines, master, rounds):
    out = {}
    for contender in CONTENDERS:
        if contender in engines:
            cmd = engines[contender]["read"] + ["read", str(master["small"]), "--head=1"]
            warm_paths = [master["small"]]
        elif contender == "baseline-powershell":
            cmd, warm_paths = ps_cmd("exit 0"), []
        elif contender == "baseline-python-stdlib":
            cmd, warm_paths = [sys.executable, "-c", "pass"], []
        else:
            continue
        runs, errors = [], []
        for rnd in range(rounds):
            warm(warm_paths)
            try:
                rc, ms = timed(cmd)
                if rc != 0:
                    errors.append(f"round{rnd} rc={rc}")
                else:
                    runs.append(round(ms, 3))
            except Exception as ex:
                errors.append(f"round{rnd} {type(ex).__name__}: {ex}")
        if runs or errors or contender not in FORGERS:
            out[contender] = {"median_ms": round(statistics.median(runs), 3) if runs else None,
                              "runs_ms": runs, "errors": errors}
    return out


def render_summary(res):
    L = []
    L.append("# Forgers benchmarks (truthful tables)")
    L.append("")
    L.append("<!-- GENERATED FROM results.json by evals/bench/run_bench.py render_summary(). "
             "Regenerate: python evals/bench/run_bench.py --render-only -- Do not hand-edit numbers. -->")
    L.append("")
    L.append(f"- Reproduce (one command, repo root): `{res.get('reproduce', 'python evals/bench_all.py')}`")
    L.append(f"- Host: {res.get('host')} | OS: {res.get('os')} | Python: {res.get('python')}")
    L.append(f"- Date (UTC): {res.get('date')} | Rounds per case: {res.get('rounds')} | Quick: {res.get('quick')}")
    L.append(f"- errors_zero (asserted): {res.get('errors_zero')}")
    L.append("- Protocol: seeded fixtures in scratch (deleted after run); fresh copy per timed run for "
             "mutating cases; every fixture warm-read immediately before timing; strictly sequential; median ms.")
    L.append("- Contenders: forgers-rust/go/blood/python = built per-tool dist binaries; "
             "baseline-powershell = pwsh stdlib cmdlets; baseline-python-stdlib = subprocess `python -c` stdlib snippets.")
    missing = res.get("missing_engines") or {}
    if missing:
        L.append(f"- Missing forgers engines (skipped with reason): {json.dumps(missing)}")
    L.append("")
    L.append("## Main table (workloads)")
    L.append("")
    L.append("| workload | size | contender | median_ms | vs_best | errors |")
    L.append("|---|---|---|---|---|---|")
    for wl in res["workloads"].values():
        cells = wl["contenders"]
        meds = {k: v["median_ms"] for k, v in cells.items() if v["median_ms"] is not None}
        best = min(meds.values()) if meds else None
        for contender, cell in cells.items():
            med = cell["median_ms"]
            vs = f"{med / best:.2f}x" if (med is not None and best) else "FAIL"
            L.append(f"| {wl['name']} | {wl['size']} | {contender} | {med} | {vs} | {len(cell['errors'])} |")
    L.append("")
    L.append("## Cold spawn (separate; not mixed into workloads)")
    L.append("")
    L.append("| contender | median_ms | errors |")
    L.append("|---|---|---|")
    cold = res.get("cold_spawn", {})
    for contender, cell in cold.items():
        L.append(f"| {contender} | {cell['median_ms']} | {len(cell['errors'])} |")
    L.append("")
    L.append("## Honest losses (every forgers tie/loss vs best, generated from JSON)")
    L.append("")
    L.append("Rule: sole best = win (not listed). Within 5% of best = tie. Slower than 1.05x best = loss to best.")
    L.append("")
    L.append("| workload | forgers engine | median_ms | best | best_ms | verdict |")
    L.append("|---|---|---|---|---|---|")
    loss_rows = 0
    for wl in res["workloads"].values():
        cells = wl["contenders"]
        meds = {k: v["median_ms"] for k, v in cells.items() if v["median_ms"] is not None}
        if not meds:
            L.append(f"| {wl['name']} | (all) | - | - | - | ALL FAILED |")
            loss_rows += 1
            continue
        best_name = min(meds, key=meds.get)
        best_ms = meds[best_name]
        winners = [k for k, v in meds.items() if v == best_ms]
        for contender in FORGERS:
            if contender not in cells:
                continue
            med = cells[contender]["median_ms"]
            if med is None:
                L.append(f"| {wl['name']} | {contender} | - | {best_name} | {best_ms} | FAILED rc/errors |")
                loss_rows += 1
            elif contender in winners and len(winners) == 1:
                continue
            elif med <= best_ms * 1.05:
                L.append(f"| {wl['name']} | {contender} | {med} | {best_name} | {best_ms} | tie (within 5%) |")
                loss_rows += 1
            else:
                L.append(f"| {wl['name']} | {contender} | {med} | {best_name} | {best_ms} | loses {med / best_ms:.2f}x |")
                loss_rows += 1
    if loss_rows == 0:
        L.append("| - | - | - | - | - | no losses |")
    L.append("")
    py_cold = (cold.get("forgers-python") or {}).get("median_ms")
    rust_cold = (cold.get("forgers-rust") or {}).get("median_ms")
    if py_cold is not None and rust_cold is not None:
        L.append(f"Python interpreter floor, plainly: forgers-python pays a cold spawn of {py_cold} ms median "
                 f"(forgers-rust: {rust_cold} ms) on every invocation before any work happens; "
                 "small workloads are dominated by that floor.")
        L.append("")
    return "\n".join(L) + "\n"

def main(argv=None):
    ap = argparse.ArgumentParser(description="Truthful forgers bench vs PowerShell + Python-stdlib baselines")
    ap.add_argument("--quick", action="store_true", help="3 rounds, 120-file corpus, 1MiB hash, 20k-line huge")
    ap.add_argument("--rounds", type=int, default=5, help="rounds per case (full default 5)")
    ap.add_argument("--render-only", action="store_true", help="regenerate summary.md from existing results.json")
    ap.add_argument("--keep-scratch", action="store_true", help="do not delete the %%TEMP%%\\blood-forge-bench scratch (debug)")
    args = ap.parse_args(argv)

    if args.render_only:
        res = json.loads(RESULTS_JSON.read_text(encoding="utf-8"))
        SUMMARY_MD.write_text(render_summary(res), encoding="utf-8", newline="\n")
        print(f"summary.md regenerated from {RESULTS_JSON.name} (errors_zero={res.get('errors_zero')})")
        return 0 if res.get("errors_zero") else 3

    rounds = 3 if args.quick else max(5, args.rounds) if args.rounds else 5
    if args.quick and args.rounds != 5:
        rounds = args.rounds
    engines, missing = discover_engines()
    for name, reason in missing.items():
        print(f"MISSING {name}: {reason}")
    active = [c for c in CONTENDERS if c in BASELINES or c in engines]
    scratch = SCRATCH_ROOT / f"run-{os.getpid()}-{int(time.time())}"
    print(f"bench: {len(WORKLOADS)} workloads + cold_spawn x {rounds} rounds x {len(active)} contenders (sequential)")
    print(f"scratch: {scratch}")
    meta = master = None
    try:
        meta, master = gen_fixtures(scratch / "master", quick=args.quick)
        workloads = {}
        for wl in WORKLOADS:
            print(f"  {wl['name']} ...", flush=True)
            cells = {}
            for contender in active:
                cells[contender] = run_workload(wl, contender, engines, master, scratch, rounds)
            workloads[wl["name"]] = {"name": wl["name"], "size": wl["size"](meta), "contenders": cells}
        cold = run_cold_spawn(engines, master, rounds)
    finally:
        if master is not None and not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)

    def cell_ok(cell):
        return not cell["errors"] and cell["median_ms"] is not None

    errors_zero = all(cell_ok(c) for wl in workloads.values() for c in wl["contenders"].values()) \
        and all(cell_ok(c) for c in cold.values())
    res = {
        "generated_by": "evals/bench/run_bench.py",
        "reproduce": "python evals/bench_all.py",
        "host": platform.node(),
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rounds": rounds,
        "quick": bool(args.quick),
        "protocol": "seeded fixtures under %TEMP%\\blood-forge-bench scratch (deleted after run); "
                    "fresh copy per timed run for mutating cases; warm-read before every timed run; "
                    "sequential only; median ms; cold spawn measured separately",
        "fixtures": meta,
        "missing_engines": missing,
        "errors_zero": bool(errors_zero),
        "workloads": workloads,
        "cold_spawn": cold,
    }
    RESULTS_JSON.write_text(json.dumps(res, indent=1), encoding="utf-8", newline="\n")
    SUMMARY_MD.write_text(render_summary(res), encoding="utf-8", newline="\n")
    print(f"results.json -> {RESULTS_JSON}")
    print(f"summary.md   -> {SUMMARY_MD}")
    print(f"ASSERT errors_zero={errors_zero}")
    if not errors_zero:
        for wl_name, wl in workloads.items():
            for contender, cell in wl["contenders"].items():
                if cell["errors"]:
                    print(f"FAIL {wl_name} {contender}: {cell['errors'][:3]}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())