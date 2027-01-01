#!/usr/bin/env python3
"""Blood-home evals: SPEC cases (evals/run_evals.py) run against the four
individual Blood binaries (blood-forge-read / blood-forge-write /
blood-forge-regex / blood-forge-glob).

Every case is reused verbatim from evals/run_evals.py (same expected values,
derived from SPEC.md); only the dispatch changes: each case runs against
the single tool that owns its ability, cross-ability invocations must be
refused rc2 naming the tool's own commands, and the one-binary-era cases
(serve_*, exec) are reported as SKIPPED with the dropping recorded here
-- Blood home exposes no serve/exec (SPEC sec.8 is not a per-tool contract).

Blood-engine xfails are inherited VERBATIM from evals/run_evals.py with
their SPEC citations (batch_no_backup_no_fsync_flags fixed for blood, SPEC v6.2; its blood xfail is dropped in build_case_list).
They are verified still-broken by this run: an xpass is a failure and
means the xfail must be dropped from the shared manifest instead.

Fixtures and manifest are reused read-only from evals/ (gen_fixtures.py +
manifest.json); this runner never regenerates or mutates the manifest.

Usage:
  python run_blood_evals.py                      # all 4 tools, all cases
  python run_blood_evals.py --tool read,glob     # subset
  python run_blood_evals.py --quick              # skip heavy (200k-line) cases
  python run_blood_evals.py --list               # just list case names
  python run_blood_evals.py --blood-dir blood/dist --json out.json

Binaries are expected in blood/dist by default (build:
scripts/build-blood.ps1).  Missing binaries are fatal (rc2) with the build
hint, since a per-tool suite proves nothing without the tool.
"""
import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent.parent
EVALS_DIR = REPO / "evals"
sys.path.insert(0, str(EVALS_DIR))
sys.path.insert(0, str(SCRIPT_DIR))

import run_evals as RE  # noqa: E402  (CASES, Ctx, SkipCase -- reused SPEC cases)

TOOL_OF_ABILITY = {"read": "read", "write": "write", "regex": "regex", "glob": "glob"}
TOOL_EXE = {"read": "blood-forge-read", "write": "blood-forge-write", "regex": "blood-forge-regex", "glob": "blood-forge-glob"}

# cross-ability cases from run_evals.py that belong to exactly one tool.
CROSS_TOOL = {
    "check_lf_text_shape": "read",
    "check_crlf_shape": "read",
    "check_bom_rc1": "read",
    "check_valid_json_ok": "read",
    "check_invalid_json_rc1": "read",
    "check_binary_never_decode_errors": "read",
    "check_utf16_bom_true_rc1": "read",
    "check_latin1_json_dash_rc0": "read",
    "check_empty_file": "read",
    "check_missing_file_nonzero": "read",
    "hash_single_full_sha256_two_spaces_path": "read",
    "hash_multiple_in_arg_order": "read",
    "hash_missing_nonzero": "read",
    "variadic_unknown_dash_flag_rc2": "read",
    "concurrency_disjoint_edits_both_apply": "write",
    "noargs_and_unknown_command_rc2": "all",
    "help_top_level_per_engine_limits": "all",
}
# One-binary-era cases with no single-tool home (SPEC sec.8 serve; the Blood
# home split drops serve/exec from every tool -- do_serve stays in
# write.blood but is unreachable from the per-tool CLIs).
DROPPED_CROSS = {
    "serve_ping_pong", "serve_echo", "serve_replace_mutating",
    "serve_read_then_unchanged_stub", "serve_glob_and_regex_ops",
    "serve_bogus_op_ok_false",
}
DROPPED_REASON = ("serve/exec belonged to the one-binary dispatch; dropped "
                  "from Blood home per sequential-homes plan (SPEC sec.8 is "
                  "not a per-tool contract)")

OWN_CMDS = {
    "read": ["read", "check", "hash"],
    "write": ["strip-bom", "write", "append", "replace", "json-set",
              "batch", "toml-set", "env-set", "delete", "rename"],
    "regex": ["grep", "regex"],
    "glob": ["glob"],
}
# (foreign command, minimal argv tail) each tool must refuse with rc2.
REFUSALS = {
    "read": [("replace", "F a b"), ("write", "F --text x"), ("grep", "p F"),
             ("glob", "*.txt"), ("regex", "F a b"), ("batch", "--ops -"),
             ("json-set", "F k v")],
    "write": [("read", "F"), ("grep", "p F"), ("glob", "*.txt"),
              ("regex", "F a b"), ("hash", "F"), ("check", "F")],
    "regex": [("read", "F"), ("replace", "F a b"), ("glob", "*.txt"),
              ("hash", "F"), ("batch", "--ops -")],
    "glob": [("read", "F"), ("grep", "p F"), ("replace", "F a b"),
             ("hash", "F"), ("regex", "F a b")],
}


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def make_refusal_fn(tool, foreign, tail):
    def fn(t):
        args = [foreign] + [a.replace("F", t.p("a.txt")) for a in tail.split() if a]
        rc, out, err = t.run(args)
        t.expect_rc(rc, 2, f"{tool} must refuse foreign command {foreign!r}")
        seg = err.split("choose from", 1)[1] if "choose from" in err else ""
        check(seg, f"refusal stderr must name own commands: {err[:200]!r}")
        check(f"'{foreign}'" not in seg,
              f"refusal choices must exclude {foreign!r}: {err[:200]!r}")
        for own in OWN_CMDS[tool]:
            check(f"'{own}'" in seg,
                  f"refusal choices must include own {own!r}: {err[:200]!r}")
        check(out == "", f"refusal stdout must be empty: {out[:120]!r}")
    return fn


def make_help_fn(tool):
    def fn(t):
        rc, out, err = t.run(["--help"])
        t.expect_rc(rc, 0, "--help")
        for name in OWN_CMDS[tool] + [TOOL_EXE[tool]]:
            check(name in out, f"--help must name {name!r}: {out[:200]!r}")
    return fn


def make_noargs_fn(tool):
    def fn(t):
        rc, out, err = t.run([])
        t.expect_rc(rc, 2, "no args")
        rc, out, err = t.run(["boguscmd"])
        t.expect_rc(rc, 2, "unknown command")
        seg = err.split("choose from", 1)[1] if "choose from" in err else ""
        check(seg, f"unknown command must name own commands: {err[:200]!r}")
        for own in OWN_CMDS[tool]:
            check(f"'{own}'" in seg,
                  f"unknown-command choices must include {own!r}: {err[:200]!r}")
    return fn


def build_case_list():
    """(ability, tool, name, fn, heavy, xfail) tuples for the Blood home."""
    out = []
    for ability, name, fn, heavy, xfail in RE.CASES:
        xf = dict(xfail) if xfail else {}
        if name == 'batch_no_backup_no_fsync_flags':
            xf.pop('blood', None)  # fixed: batch honors --no-backup/--no-fsync vs per-op backup/sync (SPEC v6.2)
        if ability in TOOL_OF_ABILITY:
            out.append((ability, ability, name, fn, heavy, xf))
        elif ability == "cross":
            if name in DROPPED_CROSS:
                continue  # counted as skip in main()
            tool = CROSS_TOOL.get(name)
            if tool is None or tool == "all":
                continue  # per-tool variants are added below
            out.append(("read" if tool == "read" else "write", tool, name, fn, heavy, xfail))
    for tool in ("read", "write", "regex", "glob"):
        out.append((tool, tool, "help_top_level", make_help_fn(tool), False, {}))
        out.append((tool, tool, "noargs_and_unknown_command_rc2", make_noargs_fn(tool), False, {}))
        out.append((tool, tool, "serve_not_exposed", make_refusal_fn(tool, "serve", ""), False, {}))
        out.append((tool, tool, "refuse_exec", make_refusal_fn(tool, "exec", "--ops -"), False, {}))
        for foreign, tail in REFUSALS[tool]:
            out.append((tool, tool, f"refuse_{foreign}", make_refusal_fn(tool, foreign, tail), False, {}))
    return out


def verify_manifest(fx):
    """Read-only manifest integrity check over existing fixture files."""
    mpath = EVALS_DIR / "manifest.json"
    if not mpath.is_file():
        return "manifest missing (skipped)"
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    checked, bad = 0, []
    for rel, info in manifest.get("files", {}).items():
        p = Path(fx).joinpath(*rel.split("/"))
        if not p.is_file():
            continue
        data = p.read_bytes()
        checked += 1
        if len(data) != info.get("bytes") or hashlib.sha256(data).hexdigest() != info.get("sha256"):
            bad.append(rel)
    if bad:
        raise SystemExit(f"fixture manifest mismatch ({len(bad)}): {bad[:5]}")
    return f"manifest ok: {checked} fixture files verified against evals/manifest.json"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Blood-home SPEC evals (4 individual tools)")
    ap.add_argument("--tool", default="", help="comma list subset: read,write,regex,glob")
    ap.add_argument("--quick", action="store_true", help="skip heavy (200k-line) cases")
    ap.add_argument("--list", action="store_true", help="list cases and exit")
    ap.add_argument("--case", default="", help="comma list of case-name substrings to keep")
    ap.add_argument("--blood-dir", default=str(REPO / "blood" / "dist"))
    ap.add_argument("--work", default="", help="scratch work root (default: a %%TEMP%% subdir)")
    ap.add_argument("--fixtures", default=str(Path(tempfile.gettempdir()) / "forgers-evals-fixtures"))
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--json", default="", help="write JSON report to this path")
    args = ap.parse_args(argv)

    requested = {t.strip().removeprefix("blood-forge-") for t in args.tool.split(",") if t.strip()}
    cases = build_case_list()
    if requested:
        cases = [c for c in cases if c[1] in requested]
    if args.case:
        subs = [s.strip() for s in args.case.split(",") if s.strip()]
        cases = [c for c in cases if any(s in c[2] for s in subs)]

    if args.list:
        for ability, tool, name, fn, heavy, xf in cases:
            print(f"{ability:7s} {tool:7s} {name}" + (" [heavy]" if heavy else "") +
                  (f" [xfail:{','.join(xf)}]" if xf else ""))
        for n in sorted(DROPPED_CROSS):
            print(f"{'cross':7s} {'-':7s} {n} [SKIPPED: {DROPPED_REASON}]")
        print(f"total distinct cases: {len(cases)}")
        return 0

    bins = {}
    missing = []
    for tool in ("read", "write", "regex", "glob"):
        if requested and tool not in requested:
            continue
        exe = Path(args.blood_dir) / (TOOL_EXE[tool] + ".exe")
        if exe.is_file():
            bins[tool] = [str(exe)]
        else:
            missing.append(tool)
    if missing:
        print(f"MISSING tool binaries: {', '.join(missing)} (looked in {args.blood_dir})")
        print("Build them: powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build-blood.ps1")
        return 2

    runnable = [c for c in cases if not (args.quick and c[4])]
    need_huge = any(c[4] for c in runnable)
    RE.ensure_fixtures(args.fixtures, need_huge)
    print(verify_manifest(args.fixtures))

    work_root = Path(args.work) if args.work else Path(tempfile.gettempdir()) / f"forgers-blood-evals-work-{id(args)}"
    work_root.mkdir(parents=True, exist_ok=True)
    print(f"work root: {work_root}")
    print(f"tools: {', '.join(sorted(bins))}  cases: {len(runnable)} "
          f"(+{len(cases) - len(runnable)} heavy skipped)"
          if args.quick else
          f"tools: {', '.join(sorted(bins))}  cases: {len(runnable)}")

    results = []
    t_start = time.time()
    try:
        for ability, tool, name, fn, heavy, xfail in runnable:
            if tool not in bins:
                continue
            cmd = bins[tool]
            cdir = work_root / tool / f"{ability}-{name}"
            if cdir.exists():
                shutil.rmtree(cdir, ignore_errors=True)
            t0 = time.time()
            status, detail = "pass", ""
            try:
                fn(RE.Ctx("blood", cmd, cdir, args.fixtures, name))
            except RE.SkipCase as e:
                status, detail = "skip", str(e)
            except AssertionError as e:
                detail = str(e)
                status = "xfail" if "blood" in xfail else "fail"
            except Exception as e:  # harness-level: timeouts etc count as fail
                detail = f"{type(e).__name__}: {e}"
                status = "xfail" if "blood" in xfail else "fail"
            else:
                if "blood" in xfail:
                    status, detail = "xpass", f"marked xfail ({xfail['blood']}) but PASSED -- remove the xfail if the fix is real"
            ms = round((time.time() - t0) * 1000)
            results.append({"engine": "blood", "tool": tool, "ability": ability, "case": name,
                            "status": status, "detail": detail[:2000], "ms": ms,
                            "xfail_reason": xfail.get("blood", "")})
            mark = {"pass": ".", "fail": "F", "skip": "s", "xfail": "x", "xpass": "X"}[status]
            print(f"{mark} {tool:7s} {ability:7s} {name}" + (f"  -- {detail[:180]}" if status in ("fail", "xpass") else ""), flush=True)
    finally:
        if not args.keep_work:
            shutil.rmtree(work_root, ignore_errors=True)

    for n in sorted(DROPPED_CROSS):
        results.append({"engine": "blood", "tool": "-", "ability": "cross", "case": n,
                        "status": "skip", "detail": DROPPED_REASON, "ms": 0, "xfail_reason": ""})

    elapsed = round(time.time() - t_start, 1)
    summary = {}
    for r in results:
        summary.setdefault((r["tool"], r["ability"]), {"pass": 0, "fail": 0, "skip": 0, "xfail": 0, "xpass": 0})
        summary[(r["tool"], r["ability"])][r["status"]] += 1

    print()
    tools_sorted = sorted(bins)
    header = "ability-tool       " + "  ".join(f"{TOOL_EXE[t]:>18s}" for t in tools_sorted)
    print(header)
    print("-" * len(header))
    for t, ab in sorted(summary):
        if t == "-" or t not in tools_sorted:
            continue
        s = summary[(t, ab)]
        cells = [f"{s['pass']}p {s['fail']}f {s['xfail']}x {s['skip']}s".rjust(18) if tt == t else " " * 18
                 for tt in tools_sorted]
        print(f"{ab+'/'+TOOL_EXE[t]:19s}" + "  ".join(cells))
    totals = {k: sum(r["status"] == k for r in results) for k in ("pass", "fail", "skip", "xfail", "xpass")}
    print(f"TOTAL pass={totals['pass']} fail={totals['fail']} xfail={totals['xfail']} "
          f"xpass={totals['xpass']} skip={totals['skip']}  case/tool-runs={len(results)}  elapsed={elapsed}s")

    bad = [r for r in results if r["status"] in ("fail", "xpass")]
    if bad:
        print(f"\n--- {len(bad)} failure(s) ---")
        for r in bad:
            print(f"{r['status'].upper()} {r['tool']} {r['ability']}/{r['case']}: {r['detail'][:300]}")

    if args.json:
        report = {"elapsed_s": elapsed, "missing_tools": missing,
                  "summary": {f"{t}/{ab}": v for (t, ab), v in sorted(summary.items())},
                  "results": results}
        Path(args.json).write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(f"json report -> {args.json}")

    return 1 if (totals["fail"] or totals["xpass"]) else 0


if __name__ == "__main__":
    sys.exit(main())