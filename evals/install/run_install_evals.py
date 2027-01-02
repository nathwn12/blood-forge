#!/usr/bin/env python3
"""Installer evals for blood-forge-install.exe (frozen CLI contract).

Self-contained Python 3 stdlib runner. Every case runs the real installer
against an isolated temp home under %TEMP% (via --home, plus USERPROFILE/HOME
pointed at the same temp home) and asserts exit codes, stdout/stderr shape,
and exact file bytes/hashes. The temp tree is deleted afterwards unless
--keep-work is given.

Usage:
  python evals/install/run_install_evals.py [--installer PATH] [--source DIR]
      [--json OUT] [--keep-work] [--filter SUBSTR]

Defaults: installer = blood/dist/blood-forge-install.exe,
          source    = blood/dist (the 5 tool binaries it copies).

Exit codes: 0 all pass, 1 a case failed, 2 preflight/usage error
(missing installer or source binaries).
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent.parent
DEFAULT_INSTALLER = REPO / "blood" / "dist" / "blood-forge-install.exe"
DEFAULT_SOURCE = REPO / "blood" / "dist"

BINARIES = (
    "blood-forge.exe",
    "blood-forge-read.exe",
    "blood-forge-write.exe",
    "blood-forge-regex.exe",
    "blood-forge-glob.exe",
)
MANAGED_MARKER = "<!-- blood-forge-install:managed -->"
AGENTS_BEGIN = "<!-- blood-forge:begin -->"
AGENTS_END = "<!-- blood-forge:end -->"
BIN_DIR_PLACEHOLDER = "__BF_BIN_DIR__"

# skill target flag -> SKILL.md path relative to home
SKILL_BY_FLAG = {
    "--codex": Path(".codex") / "skills" / "blood-forge" / "SKILL.md",
    "--opencode": Path(".config") / "opencode" / "skills" / "blood-forge" / "SKILL.md",
    "--muse": Path(".config") / "muse" / "skills" / "blood-forge" / "SKILL.md",
    "--t3": Path(".agents") / "skills" / "blood-forge" / "SKILL.md",
    "--agents": Path(".agents") / "skills" / "blood-forge" / "SKILL.md",
    "--claude": Path(".claude") / "skills" / "blood-forge" / "SKILL.md",
}
ALL_SKILL_RELS = sorted(set(SKILL_BY_FLAG.values()))
TARGET_FLAGS_IN_HELP = [
    "--codex", "--opencode", "--muse", "--t3", "--agents", "--claude",
    "--all", "--project", "--skill-dir",
]


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root):
    """{relative posix path: sha256} for every file under root ({} if absent)."""
    root = Path(root)
    out = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = sha256_file(p)
    return out


def decode(b):
    return b.decode("utf-8", errors="replace")


def bin_dir_variants(bin_dir):
    s = str(bin_dir)
    variants = {
        s, s.rstrip("\\/"), s.replace("\\", "/"),
        s.replace("\\", "\\\\"), str(Path(bin_dir).resolve()),
        str(Path(bin_dir).resolve()).replace("\\", "/"),
    }
    return {v for v in variants if v}


def path_variants(p):
    s = str(p)
    return {s, s.replace("\\", "/"), str(Path(p).resolve())}


def assert_skill(path, bin_dir):
    p = Path(path)
    check(p.is_file(), f"SKILL.md missing: {p}")
    raw = p.read_bytes()
    text = decode(raw)
    check(MANAGED_MARKER in text, f"{p}: managed marker missing")
    check(BIN_DIR_PLACEHOLDER not in text,
          f"{p}: {BIN_DIR_PLACEHOLDER} left unreplaced")
    check(any(v in text for v in bin_dir_variants(bin_dir)),
          f"{p}: replaced bin dir {bin_dir} not found verbatim")
    # YAML frontmatter: --- block with name: blood-forge + non-empty description
    norm = text.lstrip("\ufeff").replace("\r\n", "\n")
    check(norm.startswith("---\n"), f"{p}: no leading YAML frontmatter fence")
    closing = norm.find("\n---", 4)
    check(closing > 0, f"{p}: unterminated YAML frontmatter")
    front = norm[4:closing]
    check(any(line.strip() == "name: blood-forge" for line in front.splitlines()),
          f"{p}: frontmatter must contain exactly 'name: blood-forge'")
    desc = [ln for ln in front.splitlines() if ln.strip().startswith("description:")]
    check(desc and desc[0].split(":", 1)[1].strip(),
          f"{p}: frontmatter description must be present and non-empty")
    return raw


def assert_binaries(source_dir, bin_dir):
    source_dir, bin_dir = Path(source_dir), Path(bin_dir)
    for name in BINARIES:
        src, dst = source_dir / name, bin_dir / name
        check(dst.is_file(), f"installed binary missing: {dst}")
        check(src.is_file(), f"source binary missing: {src}")
        check(dst.read_bytes() == src.read_bytes(),
              f"{dst}: bytes differ from source {src}")


class Runner:
    def __init__(self, installer, source):
        self.installer = Path(installer)
        self.source = Path(source)
        self.work_root = Path(tempfile.mkdtemp(prefix="blood-forge-install-evals-"))

    def cleanup(self, keep):
        if keep:
            print(f"work kept at: {self.work_root}")
        else:
            shutil.rmtree(self.work_root, ignore_errors=True)

    def case_dir(self, idx, name):
        d = self.work_root / f"{idx:02d}-{name}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @staticmethod
    def home(case_dir):
        h = Path(case_dir) / "home"
        h.mkdir(parents=True, exist_ok=True)
        return h

    def env(self, home):
        env = dict(os.environ)
        if home is not None:
            env["USERPROFILE"] = str(home)
            env["HOME"] = str(home)
        return env

    def run(self, exe, args, home=None, timeout=60, cwd=None):
        proc = subprocess.run(
            [str(exe)] + [str(a) for a in args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=self.env(home), timeout=timeout, check=False, cwd=cwd,
        )
        return proc.returncode, decode(proc.stdout), decode(proc.stderr)

    def install(self, args, home):
        return self.run(self.installer, args, home=home)

    @staticmethod
    def expect_rc(rc, want, what, out="", err=""):
        check(rc == want,
              f"{what}: rc={rc}, want {want}; stdout={out[:300]!r} stderr={err[:300]!r}")


def default_bin(home):
    return Path(home) / ".blood-forge" / "bin"


# ---------------------------------------------------------------- cases

def case_help(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--help"], home)
    r.expect_rc(rc, 0, "--help", out, err)
    check(out.strip(), "--help stdout must be non-empty usage text")
    combined = out + err
    for flag in TARGET_FLAGS_IN_HELP:
        check(flag in combined, f"--help must name target flag {flag}: {combined[:300]!r}")


def case_version(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--version"], home)
    r.expect_rc(rc, 0, "--version", out, err)
    package = (REPO / "blood/package.blood").read_text(encoding="utf-8")
    version = next(line.split('"')[1] for line in package.splitlines() if line.strip().startswith("version:"))
    check(out.strip() == f"blood-forge-install {version}", f"installer/package mismatch: {out!r}")


def case_unknown_flag_rc2(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--definitely-unknown-flag-xyz"], home)
    r.expect_rc(rc, 2, "unknown flag", out, err)
    check((out + err).strip(), "unknown-flag refusal must explain itself on stdout/stderr")


def case_project_missing_value_rc2(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--project"], home)
    r.expect_rc(rc, 2, "--project without value", out, err)


def case_auto_detect(r, cd):
    home = r.home(cd)
    for rel in (".codex", ".config/opencode", ".config/muse", ".claude"):
        (home / rel).mkdir(parents=True, exist_ok=True)
    rc, out, err = r.install(["--home", home], home)
    r.expect_rc(rc, 0, "auto-detect install", out, err)
    bindir = default_bin(home)
    assert_binaries(r.source, bindir)
    for rel in ALL_SKILL_RELS:
        assert_skill(home / rel, bindir)
    # installed combined binary works: --help rc0 + write/read round trip
    exe = bindir / "blood-forge.exe"
    rc, out, err = r.run(exe, ["--help"], home=home)
    r.expect_rc(rc, 0, "installed blood-forge.exe --help", out, err)
    target = cd / "roundtrip.txt"
    rc, out, err = r.run(exe, ["write", target, "--text", "hello-bf"], home=home)
    r.expect_rc(rc, 0, "installed write", out, err)
    check(target.read_bytes() == b"hello-bf",
          f"round-trip file bytes wrong: {target.read_bytes()!r}")
    rc, out, err = r.run(exe, ["read", target], home=home)
    r.expect_rc(rc, 0, "installed read", out, err)
    check(out.strip() == "hello-bf", f"round-trip read output wrong: {out[:200]!r}")


def make_single_case(flag):
    def fn(r, cd):
        home = r.home(cd)
        rc, out, err = r.install([flag, "--home", home], home)
        r.expect_rc(rc, 0, f"install {flag}", out, err)
        want = home / SKILL_BY_FLAG[flag]
        assert_skill(want, default_bin(home))
        for rel in ALL_SKILL_RELS:
            if rel != SKILL_BY_FLAG[flag]:
                check(not (home / rel).exists(),
                      f"{flag}: unexpected SKILL.md written at {home / rel}")
    return fn


def case_all(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--all", "--home", home], home)
    r.expect_rc(rc, 0, "install --all", out, err)
    bindir = default_bin(home)
    assert_binaries(r.source, bindir)
    for rel in ALL_SKILL_RELS:
        assert_skill(home / rel, bindir)


def case_skill_dir(r, cd):
    home = r.home(cd)
    sdir = cd / "custom-skills"
    rc, out, err = r.install(["--skill-dir", sdir, "--home", home], home)
    r.expect_rc(rc, 0, "install --skill-dir", out, err)
    assert_skill(sdir / "blood-forge" / "SKILL.md", default_bin(home))
    for rel in ALL_SKILL_RELS:
        check(not (home / rel).exists(), f"--skill-dir: unexpected SKILL.md at {home / rel}")


def _project_agents(proj):
    return Path(proj) / "AGENTS.md"


def case_project(r, cd):
    home = r.home(cd)
    proj = cd / "proj"
    proj.mkdir(parents=True)
    agents = _project_agents(proj)
    agents.write_bytes(b"USER BEFORE\n\nUSER AFTER\n")
    args = ["--project", proj, "--home", home]
    rc, out, err = r.install(args, home)
    r.expect_rc(rc, 0, "install --project", out, err)
    assert_skill(proj / ".agents" / "skills" / "blood-forge" / "SKILL.md", default_bin(home))
    text = decode(agents.read_bytes())
    check(AGENTS_BEGIN in text and AGENTS_END in text,
          f"AGENTS.md: managed block markers missing: {text[:300]!r}")
    check(text.index("USER BEFORE") < text.index(AGENTS_BEGIN),
          "AGENTS.md: user text before block must stay before it")
    check(text.index(AGENTS_END) < text.index("USER AFTER"),
          "AGENTS.md: user text after block must stay after it")
    check(text.index(AGENTS_BEGIN) < text.index(AGENTS_END),
          "AGENTS.md: begin marker must precede end marker")
    before = agents.read_bytes()
    rc, out, err = r.install(args, home)
    r.expect_rc(rc, 0, "install --project (idempotent re-run)", out, err)
    check(agents.read_bytes() == before,
          "AGENTS.md: second --project run must leave bytes identical")


def case_idempotent_all(r, cd):
    home = r.home(cd)
    args = ["--all", "--home", home]
    rc, out, err = r.install(args, home)
    r.expect_rc(rc, 0, "first --all", out, err)
    first = snapshot(home)
    check(first, "first --all wrote nothing")
    rc, out, err = r.install(args, home)
    r.expect_rc(rc, 0, "second --all", out, err)
    check(snapshot(home) == first, "second --all must leave identical file hashes")


def case_status_readonly(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--all", "--home", home], home)
    r.expect_rc(rc, 0, "install --all (status setup)", out, err)
    before = snapshot(home)
    rc, out, err = r.install(["--status", "--all", "--home", home], home)
    r.expect_rc(rc, 0, "--status", out, err)
    check(snapshot(home) == before, "--status must not write any file")
    combined = out + err
    check(out.strip(), "--status stdout must be non-empty")
    for rel in ALL_SKILL_RELS:
        p = home / rel
        check(any(v in combined for v in path_variants(p)),
              f"--status must print path {p}: {combined[:400]!r}")
    for name in BINARIES:
        check(name in combined or str(default_bin(home) / name) in combined,
              f"--status must report installed binary {name}: {combined[:400]!r}")


def case_dry_run(r, cd):
    home = r.home(cd)
    before = snapshot(home)
    rc, out, err = r.install(["--all", "--dry-run", "--home", home], home)
    r.expect_rc(rc, 0, "--dry-run --all", out, err)
    check(snapshot(home) == before == {},
          "--dry-run must write nothing (file tree must stay empty)")


def case_unmanaged_needs_force(r, cd):
    home = r.home(cd)
    skill = home / SKILL_BY_FLAG["--codex"]
    skill.parent.mkdir(parents=True, exist_ok=True)
    user_bytes = b"# my own skill\nuser-authored, do not overwrite\n"
    skill.write_bytes(user_bytes)
    rc, out, err = r.install(["--codex", "--home", home], home)
    r.expect_rc(rc, 1, "unmanaged SKILL.md without --force", out, err)
    check(skill.read_bytes() == user_bytes,
          "unmanaged SKILL.md must be unchanged after rc1 refusal")
    rc, out, err = r.install(["--codex", "--force", "--home", home], home)
    r.expect_rc(rc, 0, "--force overwrite", out, err)
    assert_skill(skill, default_bin(home))


def case_uninstall(r, cd):
    home = r.home(cd)
    proj = cd / "proj"
    proj.mkdir(parents=True)
    agents = _project_agents(proj)
    agents.write_bytes(b"USER BEFORE\n\nUSER AFTER\n")
    rc, out, err = r.install(["--all", "--project", proj, "--home", home], home)
    r.expect_rc(rc, 0, "install before uninstall", out, err)
    # user-authored (unmanaged) SKILL.md at the claude location must survive
    claude_skill = home / SKILL_BY_FLAG["--claude"]
    user_bytes = b"# mine\nuser-authored skill, keep me\n"
    claude_skill.write_bytes(user_bytes)
    uninst = ["--all", "--project", proj, "--home", home, "--uninstall"]
    rc, out, err = r.install(uninst, home)
    r.expect_rc(rc, 0, "--uninstall", out, err)
    bindir = default_bin(home)
    for name in BINARIES:
        check(not (bindir / name).exists(), f"--uninstall must remove {bindir / name}")
    for flag, rel in SKILL_BY_FLAG.items():
        if flag == "--claude":
            continue
        check(not (home / rel).exists(), f"--uninstall must remove managed {home / rel}")
    check(claude_skill.read_bytes() == user_bytes,
          "--uninstall must preserve user-authored SKILL.md byte-for-byte")
    check(not (proj / ".agents" / "skills" / "blood-forge" / "SKILL.md").exists(),
          "--uninstall must remove project SKILL.md")
    text = decode(agents.read_bytes())
    check(AGENTS_BEGIN not in text and AGENTS_END not in text,
          f"--uninstall must remove AGENTS block markers: {text[:300]!r}")
    check("USER BEFORE" in text and "USER AFTER" in text
          and text.index("USER BEFORE") < text.index("USER AFTER"),
          "--uninstall must preserve user AGENTS.md text outside the markers")
    before = snapshot(cd)
    rc, out, err = r.install(uninst, home)
    r.expect_rc(rc, 0, "second --uninstall (clean no-op)", out, err)
    check(snapshot(cd) == before, "second --uninstall must change nothing")


def case_bin_dir_override(r, cd):
    home = r.home(cd)
    bindir = cd / "custom-bin"
    rc, out, err = r.install(["--all", "--bin-dir", bindir, "--home", home], home)
    r.expect_rc(rc, 0, "--bin-dir install", out, err)
    assert_binaries(r.source, bindir)
    assert_skill(home / SKILL_BY_FLAG["--agents"], bindir)


def case_source_override(r, cd):
    home = r.home(cd)
    alt = cd / "alt-source"
    alt.mkdir(parents=True)
    for name in BINARIES:
        shutil.copyfile(r.source / name, alt / name)
    # distinguish alt source from installer's own dir: glob <- read bytes
    shutil.copyfile(alt / "blood-forge-read.exe", alt / "blood-forge-glob.exe")
    rc, out, err = r.install(["--all", "--source", alt, "--home", home], home)
    r.expect_rc(rc, 0, "--source install", out, err)
    assert_binaries(alt, default_bin(home))


def case_missing_source_rc1(r, cd):
    home = r.home(cd)
    empty = cd / "empty-source"
    empty.mkdir(parents=True)
    rc, out, err = r.install(["--all", "--source", empty, "--home", home], home)
    r.expect_rc(rc, 1, "missing source binary", out, err)
    check((out + err).strip(), "missing-source refusal must explain itself")


def case_missing_value_no_consume(r, cd):
    home = r.home(cd)
    work = cd / "cwd"
    work.mkdir()
    for argv in (["--home", "--all"], ["--bin-dir", "--dry-run"], ["--source", "--all"], ["--project", "--home"], ["--skill-dir", "--all"]):
        rc, out, err = r.run(r.installer, argv, home=home, cwd=work)
        r.expect_rc(rc, 2, f"missing value {argv}", out, err)
        check("needs a value" in (out + err), f"{argv}: refusal must name missing value: {out + err!r}")
    check(not any(work.iterdir()), f"missing-value refusal must not write or consume next flag: {list(work.iterdir())}")
    rc, out, err = r.install(["--home="], home)
    r.expect_rc(rc, 2, "--home= empty value", out, err)
    check("--home" in (out + err) and "needs a value" in (out + err), f"empty --home= refusal: {out + err!r}")


def case_boolean_flag_inline_value(r, cd):
    home = r.home(cd)
    before = snapshot(cd)
    for argv in (["--all=true"], ["--codex=1"], ["--json=true"], ["--force=1"], ["--help=1"], ["-h=1"]):
        rc, out, err = r.install(argv, home)
        r.expect_rc(rc, 2, f"boolean flag with inline value {argv}", out, err)
        check("takes no value" in (out + err), f"{argv}: refusal must name inline value: {out + err!r}")
    check(snapshot(cd) == before, "boolean inline-value refusals must write nothing")


def case_json_usage_error(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--not-a-flag", "--json"], home)
    r.expect_rc(rc, 2, "unknown flag --json", out, err)
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise AssertionError(f"--json usage error stdout is not JSON: {exc}; got {out[:300]!r}")
    check(isinstance(data, dict) and data.get("ok") is False and data.get("error"),
          f"--json usage error must be ok=false with error: {data!r}")
    check(err == "", f"--json usage error must keep stderr clean: {err[:200]!r}")


def case_json_output(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--all", "--json", "--home", home], home)
    r.expect_rc(rc, 0, "--json install", out, err)
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise AssertionError(f"--json stdout is not valid JSON: {exc}; got {out[:300]!r}")
    check(isinstance(data, dict), f"--json must produce a JSON object, got {type(data)}")
    def flat_strings(node):
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for key, val in node.items():
                yield from flat_strings(key)
                yield from flat_strings(val)
        elif isinstance(node, (list, tuple)):
            for item in node:
                yield from flat_strings(item)

    values = list(flat_strings(data))
    check(any(str(home) in v or str(default_bin(home)) in v
              or any(str(home / rel) in v for rel in ALL_SKILL_RELS)
              for v in values),
          f"--json must report installed paths under {home}: {values[:5]!r}")
    for rel in ALL_SKILL_RELS:
        assert_skill(home / rel, default_bin(home))


def case_quiet(r, cd):
    home = r.home(cd)
    rc, out, err = r.install(["--all", "--quiet", "--home", home], home)
    r.expect_rc(rc, 0, "--quiet install", out, err)
    check(out == "", f"--quiet must suppress normal stdout, got {out[:200]!r}")
    assert_binaries(r.source, default_bin(home))


CASES = [
    ("help_rc0_names_targets", case_help),
    ("version_rc0", case_version),
    ("unknown_flag_rc2", case_unknown_flag_rc2),
    ("project_missing_value_rc2", case_project_missing_value_rc2),
    ("missing_value_no_consume_rc2", case_missing_value_no_consume),
    ("boolean_flag_inline_value_rc2", case_boolean_flag_inline_value),
    ("json_usage_error", case_json_usage_error),
    ("auto_detect_install", case_auto_detect),
]
for _flag in ("--codex", "--opencode", "--muse", "--t3", "--agents", "--claude"):
    CASES.append((f"single_{_flag[2:]}", make_single_case(_flag)))
CASES += [
    ("all_targets", case_all),
    ("skill_dir_target", case_skill_dir),
    ("project_target", case_project),
    ("idempotent_all", case_idempotent_all),
    ("status_readonly", case_status_readonly),
    ("dry_run_writes_nothing", case_dry_run),
    ("unmanaged_needs_force", case_unmanaged_needs_force),
    ("uninstall_managed_preserves_user", case_uninstall),
    ("bin_dir_override", case_bin_dir_override),
    ("source_override", case_source_override),
    ("missing_source_rc1", case_missing_source_rc1),
    ("json_output", case_json_output),
    ("quiet_suppresses_stdout", case_quiet),
]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--installer", default=str(DEFAULT_INSTALLER),
                    help=f"installer exe (default {DEFAULT_INSTALLER})")
    ap.add_argument("--source", default=str(DEFAULT_SOURCE),
                    help=f"source dir holding the 5 tool binaries (default {DEFAULT_SOURCE})")
    ap.add_argument("--json", metavar="OUT", help="write a JSON report to OUT")
    ap.add_argument("--keep-work", action="store_true",
                    help="keep the temp work tree under the system temp dir (default: delete it)")
    ap.add_argument("--filter", metavar="SUBSTR",
                    help="run only cases whose name contains SUBSTR")
    ap.add_argument("--list", action="store_true", help="list case names and exit")
    args = ap.parse_args(argv)

    cases = [(n, f) for n, f in CASES if not args.filter or args.filter in n]
    if args.list:
        for name, _ in cases:
            print(name)
        return 0

    installer, source = Path(args.installer), Path(args.source)
    if not installer.is_file():
        print(f"installer missing: {installer}\n"
              "build it first (scripts/build-blood.ps1 builds all blood binaries "
              "including blood-forge-install.exe into blood/dist)", file=sys.stderr)
        return 2
    missing = [n for n in BINARIES if not (source / n).is_file()]
    if missing:
        print(f"source dir {source} missing binaries: {', '.join(missing)}", file=sys.stderr)
        return 2

    runner = Runner(installer, source)
    results = []
    try:
        for idx, (name, fn) in enumerate(cases, 1):
            cd = runner.case_dir(idx, name)
            try:
                fn(runner, cd)
            except AssertionError as exc:
                results.append({"name": name, "status": "FAIL", "detail": str(exc)})
                print(f"FAIL {name}: {exc}")
            except Exception as exc:  # keep going; exact trace in --json is noise, keep short
                detail = f"{type(exc).__name__}: {exc}"
                results.append({"name": name, "status": "FAIL", "detail": detail})
                print(f"FAIL {name}: {detail}")
                traceback.print_exc(limit=3)
            else:
                results.append({"name": name, "status": "PASS", "detail": ""})
                print(f"PASS {name}")
    finally:
        runner.cleanup(args.keep_work)

    passed = sum(1 for r in results if r["status"] == "PASS")
    print(f"{passed}/{len(results)} passed")
    if args.json:
        out_path = Path(args.json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({
            "installer": str(installer), "source": str(source),
            "total": len(results), "passed": passed,
            "failed": len(results) - passed, "cases": results,
        }, indent=2) + "\n", encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

