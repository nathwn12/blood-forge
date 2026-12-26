#!/usr/bin/env python3
"""Forgers evals runner: SPEC-derived cases for all four engines.

Every case traces to a rule in ../SPEC.md.  Expected values are computed
independently in plain Python (string ops, hashlib, json) or taken from the
frozen fixture manifest -- never from an engine's own output at author time.
Where SPEC.md documents a per-engine divergence (regex engine limits, Blood
--help rc2), the case encodes that documented expectation.  Where an engine
was observed to violate SPEC.md, the case is marked xfail for that engine
with the SPEC citation in its reason; xfails are counted, never hidden.

Usage:
  python run_evals.py                      # all engines, all abilities
  python run_evals.py --engine rust,go     # subset (comma list)
  python run_evals.py --ability regex      # one ability
  python run_evals.py --quick              # skip heavy (200k-line) cases
  python run_evals.py --json out.json --keep-work
  python run_evals.py --list               # just list case names

Fixtures: copies are made per case under a scratch work dir; the generated
fixture tree (gen_fixtures.py) is never mutated.  Missing engines are
reported as MISSING with a build hint and skipped, not failed.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))

ENGINE_DEFS = {
    "rust": {
        "candidates": [REPO / "rust" / "target" / "x86_64-pc-windows-gnu" / "release" / "editrs.exe"],
        "build": "cd rust && cargo build --release --target x86_64-pc-windows-gnu  (binary: rust/target/x86_64-pc-windows-gnu/release/editrs.exe)",
    },
    "go": {
        "candidates": [REPO / "go" / "editgo.exe"],
        "build": "cd go && go build -o editgo.exe .  (go.exe from a Go 1.27+ install; prepend its bin to PATH)",
    },
    "blood": {
        "candidates": [REPO / "blood" / "editblood.exe"],
        "build": "scripts/build-blood.ps1  (or blood build editblood.main -o editblood.exe --release --opt 3 --lto thin)",
    },
    "python": {
        "candidates": [REPO / "python" / "edit.py"],
        "build": "no build step (stdlib only): python/python/edit.py",
    },
}

# ---------------------------------------------------------------- context
class SkipCase(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def sha12(data):
    return hashlib.sha256(data).hexdigest()[:12]


def elide(line):
    return line if len(line) <= 200 else line[:200] + f"...[+{len(line) - 200} chars]"


class Ctx:
    def __init__(self, engine, cmd, case_dir, fixture_root, name):
        self.engine = engine
        self.cmd = cmd
        self.d = Path(case_dir)
        self.d.mkdir(parents=True, exist_ok=True)
        self.fx = Path(fixture_root)
        self.name = name

    # -- filesystem helpers (all inside the per-case dir)
    def write(self, rel, data):
        p = self.d.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            data = data.encode("utf-8")
        p.write_bytes(data)
        return p

    def copy_fx(self, rel, dest=None):
        src = self.fx.joinpath(*rel.split("/"))
        check(src.is_file(), f"fixture missing: {rel} (run gen_fixtures.py)")
        dst = self.d.joinpath(*((dest or rel).split("/")))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        return dst

    def copy_tree(self, rel):
        src = self.fx.joinpath(*rel.split("/"))
        dst = self.d.joinpath(*rel.split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst)
        return dst

    def bytes_of(self, rel):
        return self.d.joinpath(*rel.split("/")).read_bytes()

    def files(self):
        return sorted(p.relative_to(self.d).as_posix() for p in self.d.rglob("*") if p.is_file() and not p.is_symlink())

    def norm(self, text):
        o = text or ""
        d = str(self.d)
        o = o.replace(d.replace("\\", "\\\\"), "<D>").replace(d.replace("\\", "/"), "<D>").replace(d, "<D>")
        for pref in ("editrs:", "editblood:", "edit.py:", "editgo:"):
            o = o.replace(pref, "ERR:")
        o = o.replace(chr(92), "/")
        return o

    def run(self, args, inp=None, cwd=None, timeout=90):
        r = subprocess.run(list(self.cmd) + [str(a) for a in args], input=inp,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", cwd=cwd, timeout=timeout)
        return r.returncode, self.norm(r.stdout), self.norm(r.stderr)

    def expect_rc(self, got, want, label=""):
        if isinstance(want, (list, tuple, set)):
            check(got in want, f"{label} rc={got} want one of {sorted(want)}")
        else:
            check(got == want, f"{label} rc={got} want {want}")

    def expect_bytes(self, rel, want, label=""):
        got = self.bytes_of(rel)
        if isinstance(want, str):
            want = want.encode("utf-8")
        check(got == want, f"{label} bytes({rel})={got[:160]!r}... want {want[:160]!r}...")

    def expect_read(self, out, want_text, label="read"):
        got = out.rstrip("\n")
        want = want_text.rstrip("\n")
        check(got == want, f"{label} stdout={got[:300]!r} want={want[:300]!r}")

    def p(self, rel):
        return str(self.d.joinpath(*rel.split("/")))

    def serve(self, requests):
        inp = "".join(json.dumps(r) + "\n" for r in requests)
        rc, out, err = self.run(["serve"], inp=inp)
        check(rc == 0, f"serve rc={rc} err={err[:200]!r}")
        by_id = {}
        for line in out.splitlines():
            line = line.strip()
            if line:
                obj = json.loads(re.sub(r'\\(?![\\"/bfnrtu])', r'\\\\', line))
                by_id[obj["id"]] = obj
        return by_id


CASES = []  # (ability, name, fn, heavy, xfail{engine: reason})


def case(ability, name, heavy=False, xfail=None):
    def deco(fn):
        CASES.append((ability, name, fn, heavy, xfail or {}))
        return fn
    return deco


def per_engine(engine, table):
    """table: engine -> expected value. Raises SkipCase if engine unlisted."""
    check(engine in table, f"no expectation for {engine}")
    return table[engine]


# ================================================================ READ
@case("read", "read_lf_full")
def _(t):
    t.copy_fx("text/lf.txt")
    rc, out, err = t.run(["read", t.p("text/lf.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, (t.fx / "text/lf.txt").read_bytes().decode("utf-8"))


@case("read", "read_crlf_normalized_to_lf_stdout")
def _(t):
    t.copy_fx("text/crlf.txt")
    rc, out, err = t.run(["read", t.p("text/crlf.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, "one old one\ntwo keep needle\nthree keep\n")
    check("\r" not in out, "stdout must be LF-normalized (SPEC: output UTF-8, read path)")


@case("read", "read_no_trailing_newline")
def _(t):
    t.copy_fx("text/no-trailing.txt")
    rc, out, err = t.run(["read", t.p("text/no-trailing.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, "one old\ntwo keep")


@case("read", "read_empty_file")
def _(t):
    t.copy_fx("text/empty.txt")
    rc, out, err = t.run(["read", t.p("text/empty.txt")])
    t.expect_rc(rc, 0)
    check(out.strip() == "", f"empty read stdout={out!r}")


@case("read", "read_one_line")
def _(t):
    t.copy_fx("text/one-line.txt")
    rc, out, err = t.run(["read", t.p("text/one-line.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, "only line needle\n")


@case("read", "read_head_2")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--head=2"])
    t.expect_rc(rc, 0)
    t.expect_read(out, "line1\nline2\n")


@case("read", "read_head_space_form")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--head", "3"])
    t.expect_rc(rc, 0)
    t.expect_read(out, "line1\nline2\nline3\n")


@case("read", "read_tail_2")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--tail=2"])
    t.expect_rc(rc, 0)
    t.expect_read(out, "line9\nline10\n")


@case("read", "read_lines_2_3")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--lines=2-3"])
    t.expect_rc(rc, 0)
    t.expect_read(out, "line2\nline3\n")


@case("read", "read_lines_single_5_5")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--lines=5-5"])
    t.expect_rc(rc, 0)
    t.expect_read(out, "line5\n")


@case("read", "read_lines_beyond_eof_empty")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--lines=99-100"])
    t.expect_rc(rc, 0)
    check(out.strip() == "", f"out-of-range window stdout={out!r}")


@case("read", "read_head_zero_empty")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--head=0"])
    t.expect_rc(rc, 0)
    check(out.strip() == "", f"--head=0 stdout={out!r}")


@case("read", "read_head_bigger_than_file")
def _(t):
    t.copy_fx("text/lines.txt")
    rc, out, err = t.run(["read", t.p("text/lines.txt"), "--head=500"])
    t.expect_rc(rc, 0)
    t.expect_read(out, "".join(f"line{i}\n" for i in range(1, 11)))


@case("read", "read_elision_long_line")
def _(t):
    t.copy_fx("text/longlines.txt")
    rc, out, err = t.run(["read", t.p("text/longlines.txt")])
    t.expect_rc(rc, 0)
    first = "x" * 250 + " needle longline"
    check(elide(first) in out, f"elided form missing in {out[:260]!r}")
    check("x" * 201 not in out, "unelided long line leaked into read output")
    check("short needle" in out, "second line missing")


@case("read", "read_full_disables_elision")
def _(t):
    t.copy_fx("text/longlines.txt")
    rc, out, err = t.run(["read", t.p("text/longlines.txt"), "--full"])
    t.expect_rc(rc, 0)
    check("x" * 250 + " needle longline" in out, "full read should not elide")
    check("[+" not in out, "--full must not emit elision marker")


@case("read", "read_elision_boundary_exact200_and_201")
def _(t):
    t.copy_fx("text/longlines.txt")
    rc, out, err = t.run(["read", t.p("text/longlines.txt"), "--full"])
    lines = out.splitlines()
    check("y" * 200 in lines, "exactly-200 line must pass through unelided")
    rc, out, err = t.run(["read", t.p("text/longlines.txt")])
    check("z" * 201 not in out and "...[+1 chars]" in out,
          f"201-char line must elide by 1: {out[200:500]!r}")


@case("read", "read_bom_utf8_stripped")
def _(t):
    t.copy_fx("text/bom-utf8.txt")
    rc, out, err = t.run(["read", t.p("text/bom-utf8.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, "hello bom needle\nsecond\n")
    check("\ufeff" not in out, "BOM must be stripped on read (SPEC Global)")


@case("read", "read_utf16le")
def _(t):
    t.copy_fx("text/utf16le.txt")
    want = (t.fx / "text/utf16le.txt").read_bytes().decode("utf-16")
    rc, out, err = t.run(["read", t.p("text/utf16le.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, want)


@case("read", "read_utf16be")
def _(t):
    t.copy_fx("text/utf16be.txt")
    want = (t.fx / "text/utf16be.txt").read_bytes()[2:].decode("utf-16-be")
    rc, out, err = t.run(["read", t.p("text/utf16be.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, want)


@case("read", "read_latin1_tier")
def _(t):
    t.copy_fx("text/latin1.txt")
    rc, out, err = t.run(["read", t.p("text/latin1.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, "caf\xe9 needle latin\xe9\nplain caf\xe9\n")


@case("read", "read_binary_refused")
def _(t):
    t.copy_fx("text/binary.bin")
    rc, out, err = t.run(["read", t.p("text/binary.bin")])
    check(rc != 0, f"binary read rc={rc} must refuse (SPEC Binary guard)")
    check(out == "", f"binary read stdout={out!r}")
    check("binary" in err.lower(), f"stderr should name binary: {err!r}")


@case("read", "read_binary_nul_after_8kb_allowed")
def _(t):
    t.copy_fx("text/binary-late.txt")
    rc, out, err = t.run(["read", t.p("text/binary-late.txt")])
    t.expect_rc(rc, 0)
    # one 9017-char line: elided to first 200 + marker (SPEC v2 elision)
    check(out.startswith("a" * 200 + "...[+"), f"late-NUL read shape wrong: {out[:240]!r}")


@case("read", "read_missing_file_nonzero")
def _(t):
    rc, out, err = t.run(["read", t.p("nope.txt")])
    check(rc != 0, "missing file read must fail")


@case("read", "read_directory_refused")
def _(t):
    t.write("adir/x.txt", "x\n")
    rc, out, err = t.run(["read", t.p("adir")])
    check(rc != 0, "reading a directory must fail")


@case("read", "read_window_on_utf16")
def _(t):
    t.copy_fx("text/utf16be.txt")
    rc, out, err = t.run(["read", t.p("text/utf16be.txt"), "--lines=2-2"])
    t.expect_rc(rc, 0)
    t.expect_read(out, "second line\n")


@case("read", "read_name_with_spaces")
def _(t):
    t.copy_fx("text/with spaces.txt")
    rc, out, err = t.run(["read", t.p("text/with spaces.txt")])
    t.expect_rc(rc, 0)
    t.expect_read(out, "spaced name needle\n")


@case("read", "read_heavy_huge_head", heavy=True)
def _(t):
    t.copy_fx("text/huge.txt")
    rc, out, err = t.run(["read", t.p("text/huge.txt"), "--head=3"])
    t.expect_rc(rc, 0)
    lines = out.splitlines()
    check(len(lines) == 3 and lines[0].startswith("line_000001") and lines[2].startswith("line_000003"),
          f"huge head wrong: {lines[:3]!r}")


@case("read", "read_heavy_huge_tail", heavy=True)
def _(t):
    t.copy_fx("text/huge.txt")
    rc, out, err = t.run(["read", t.p("text/huge.txt"), "--tail=1"])
    t.expect_rc(rc, 0)
    check("HUGE_NEEDLE" in out, f"huge tail should carry last line: {out[:200]!r}")


@case("read", "read_heavy_huge_mid_window", heavy=True)
def _(t):
    t.copy_fx("text/huge.txt")
    rc, out, err = t.run(["read", t.p("text/huge.txt"), "--lines=200000-200001"])
    t.expect_rc(rc, 0)
    check("line_200000" in out and "HUGE_NEEDLE" in out, f"huge mid window wrong: {out[:200]!r}")


# ================================================================ WRITE
def _rep(t, rel, old, new, *extra):
    return t.run(["replace", t.p(rel), old, new, *extra])


@case("write", "replace_exact1_default")
def _(t):
    t.write("a.txt", "hello world hello\n")
    rc, out, err = _rep(t, "a.txt", "world", "WORLD", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "hello WORLD hello\n")


@case("write", "replace_count_exact2")
def _(t):
    t.write("a.txt", "hello world hello\n")
    rc, out, err = _rep(t, "a.txt", "hello", "HELLO", "--count=2", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "HELLO world HELLO\n")


@case("write", "replace_count_ge_pass")
def _(t):
    t.write("a.txt", "tok tok tok\n")
    rc, out, err = _rep(t, "a.txt", "tok", "TOK", "--count", ">=2", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "TOK TOK TOK\n")


@case("write", "replace_count_ge_fail_unchanged")
def _(t):
    t.write("a.txt", "tok tok\n")
    before = t.bytes_of("a.txt")
    rc, out, err = _rep(t, "a.txt", "tok", "TOK", "--count", ">=3")
    check(rc != 0, ">=3 guard with 2 hits must fail")
    t.expect_bytes("a.txt", before)
    check(t.files() == ["a.txt"], f"guard failure left files: {t.files()}")


@case("write", "replace_count_exact_fail_unchanged_no_backup")
def _(t):
    t.write("a.txt", "hello hello\n")
    before = t.bytes_of("a.txt")
    rc, out, err = _rep(t, "a.txt", "hello", "X", "--count=5")
    check(rc != 0, "exact-5 guard with 2 hits must fail")
    t.expect_bytes("a.txt", before)
    check(t.files() == ["a.txt"], f"guard failure must write nothing incl. backup: {t.files()}")


@case("write", "replace_count_any_pass")
def _(t):
    t.write("a.txt", "tok tok tok\n")
    rc, out, err = _rep(t, "a.txt", "tok", "TOK", "--count=any", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "TOK TOK TOK\n")


@case("write", "replace_count_any_zero_matches")
def _(t):
    t.write("a.txt", "nothing here\n")
    rc, out, err = _rep(t, "a.txt", "zzz", "Z", "--count=any", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "nothing here\n")


@case("write", "replace_hash_guard_pass")
def _(t):
    t.write("a.txt", "bye world bye\n")
    pref = hashlib.sha256(t.bytes_of("a.txt")).hexdigest()[:8]
    rc, out, err = _rep(t, "a.txt", "bye", "BYE", "--count=2", f"--hash={pref}", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "BYE world BYE\n")


@case("write", "replace_hash_guard_fail_unchanged")
def _(t):
    t.write("a.txt", "bye world bye\n")
    before = t.bytes_of("a.txt")
    rc, out, err = _rep(t, "a.txt", "bye", "BYE", "--hash=00000000")
    check(rc != 0, "wrong hash guard must refuse")
    t.expect_bytes("a.txt", before)
    check(t.files() == ["a.txt"], f"hash failure left files: {t.files()}")


@case("write", "replace_dry_run_writes_nothing")
def _(t):
    t.write("a.txt", "hello world\n")
    rc, out, err = _rep(t, "a.txt", "world", "WORLD", "--dry-run")
    t.expect_rc(rc, 0)
    check("dry-run" in out.lower(), f"dry-run stdout shape: {out!r}")
    t.expect_bytes("a.txt", "hello world\n")
    check(t.files() == ["a.txt"], f"dry-run left files: {t.files()}")


@case("write", "replace_default_backup_content")
def _(t):
    t.write("a.txt", "hello world\n")
    rc, out, err = _rep(t, "a.txt", "world", "WORLD")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "hello WORLD\n")
    t.expect_bytes("a.txt.pre-edit.bak", "hello world\n")


@case("write", "replace_no_backup_flag")
def _(t):
    t.write("a.txt", "hello world\n")
    rc, out, err = _rep(t, "a.txt", "world", "WORLD", "--no-backup")
    t.expect_rc(rc, 0)
    check(t.files() == ["a.txt"], f"--no-backup left files: {t.files()}")


@case("write", "replace_no_fsync_still_works")
def _(t):
    t.write("a.txt", "hello world\n")
    rc, out, err = _rep(t, "a.txt", "world", "WORLD", "--no-backup", "--no-fsync")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "hello WORLD\n")


@case("write", "replace_crlf_preserved")
def _(t):
    t.copy_fx("text/crlf.txt")
    rc, out, err = _rep(t, "text/crlf.txt", "old", "new", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("text/crlf.txt", b"one new one\r\ntwo keep needle\r\nthree keep\r\n")


@case("write", "replace_no_trailing_newline_preserved")
def _(t):
    t.copy_fx("text/no-trailing.txt")
    rc, out, err = _rep(t, "text/no-trailing.txt", "old", "new", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("text/no-trailing.txt", b"one new\ntwo keep")


@case("write", "replace_empty_replacement_deletes")
def _(t):
    t.write("a.txt", "hello world again\n")
    rc, out, err = _rep(t, "a.txt", "world ", "", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "hello again\n")


@case("write", "replace_utf16le_roundtrip_bom_preserved")
def _(t):
    t.copy_fx("text/utf16le.txt")
    rc, out, err = _rep(t, "text/utf16le.txt", "needle", "NEEDLE", "--no-backup")
    t.expect_rc(rc, 0)
    want = "hello u16 NEEDLE\nsecond line\n".encode("utf-16")  # LE BOM kept (SPEC v2)
    t.expect_bytes("text/utf16le.txt", want)


@case("write", "replace_utf8_bom_stripped_on_write")
def _(t):
    t.copy_fx("text/bom-utf8.txt")
    rc, out, err = _rep(t, "text/bom-utf8.txt", "needle", "NEEDLE", "--no-backup")
    t.expect_rc(rc, 0)
    got = t.bytes_of("text/bom-utf8.txt")
    check(not got.startswith(b"\xef\xbb\xbf"), "UTF-8 written without BOM (SPEC Global)")
    t.expect_bytes("text/bom-utf8.txt", "hello bom NEEDLE\nsecond\n")


@case("write", "replace_latin1_byte_preserving")
def _(t):
    t.copy_fx("text/latin1.txt")
    rc, out, err = _rep(t, "text/latin1.txt", "needle", "NEEDLE", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("text/latin1.txt", b"caf\xe9 NEEDLE latin\xe9\nplain caf\xe9\n")


@case("write", "replace_latin1_above_ff_refused_unchanged")
def _(t):
    t.copy_fx("text/latin1.txt")
    before = t.bytes_of("text/latin1.txt")
    rc, out, err = _rep(t, "text/latin1.txt", "needle", "\u20ac", "--no-backup")
    check(rc != 0, "latin-1 strict encode must refuse >U+00FF (SPEC v2)")
    t.expect_bytes("text/latin1.txt", before)


@case("write", "replace_binary_refused_unchanged")
def _(t):
    t.copy_fx("text/binary.bin")
    before = t.bytes_of("text/binary.bin")
    rc, out, err = _rep(t, "text/binary.bin", "needle", "NEEDLE", "--no-backup")
    check(rc != 0, "mutating a binary must refuse (SPEC v2)")
    t.expect_bytes("text/binary.bin", before)


@case("write", "write_text_flag_new_file")
def _(t):
    rc, out, err = t.run(["write", t.p("w.txt"), "--text", "via-flag", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("w.txt", b"via-flag")


@case("write", "write_text_flag_overwrite_with_backup")
def _(t):
    t.write("w.txt", "original\n")
    rc, out, err = t.run(["write", t.p("w.txt"), "--text", "replaced"])
    t.expect_rc(rc, 0)
    t.expect_bytes("w.txt", b"replaced")
    t.expect_bytes("w.txt.pre-edit.bak", b"original\n")


@case("write", "append_text_flag")
def _(t):
    t.write("w.txt", "existing\n")
    rc, out, err = t.run(["append", t.p("w.txt"), "--text", "+appended", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("w.txt", b"existing\n+appended")


@case("write", "jsonset_existing_surgical_preserves_formatting")
def _(t):
    src = '{\n  "a": 1,\n  "b": "x"\n}\n'
    t.write("j.json", src)
    rc, out, err = t.run(["set", t.p("j.json"), "a", "2", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("j.json", '{\n  "a": 2,\n  "b": "x"\n}\n')


@case("write", "jsonset_nested_existing")
def _(t):
    src = '{"a": {"b": 1, "c": 2}}\n'
    t.write("j.json", src)
    rc, out, err = t.run(["json-set", t.p("j.json"), "a.b", "99", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("j.json", '{"a": {"b": 99, "c": 2}}\n')


@case("write", "jsonset_create_missing_nested_semantic")
def _(t):
    t.write("j.json", '{"a": 1}\n')
    rc, out, err = t.run(["set", t.p("j.json"), "c.d", "hi", "--no-backup"])
    t.expect_rc(rc, 0)
    got = json.loads(t.bytes_of("j.json").decode("utf-8"))
    check(got == {"a": 1, "c": {"d": "hi"}}, f"created path wrong: {got!r}")


@case("write", "jsonset_type_auto_int_bool_float_null_str")
def _(t):
    t.write("j.json", '{"k": 0}\n')
    for val, want in [("42", 42), ("true", True), ("1.5", 1.5), ("null", None), ("hello", "hello")]:
        rc, out, err = t.run(["set", t.p("j.json"), "k", val, "--no-backup"])
        t.expect_rc(rc, 0, f"set {val}")
        got = json.loads(t.bytes_of("j.json").decode("utf-8"))["k"]
        check(got == want and type(got) is type(want), f"auto {val!r} -> {got!r} want {want!r}")


@case("write", "jsonset_type_str_forces_string")
def _(t):
    t.write("j.json", '{"k": 0}\n')
    rc, out, err = t.run(["set", t.p("j.json"), "k", "42", "--type=str", "--no-backup"])
    t.expect_rc(rc, 0)
    got = json.loads(t.bytes_of("j.json").decode("utf-8"))["k"]
    check(got == "42", f"--type=str -> {got!r}")


@case("write", "jsonset_bad_type_rc2_unchanged",
       xfail={"rust": "SPEC Commands 2: --type enum is auto|str|int|bool|float; rust accepts --type=bogus rc0 (known divergence, smoke-parity KNOWN_DIVERGENCES)"})
def _(t):
    t.write("j.json", '{"k": 0}\n')
    before = t.bytes_of("j.json")
    rc, out, err = t.run(["set", t.p("j.json"), "k", "x", "--type=bogus", "--no-backup"])
    t.expect_rc(rc, 2, "bad --type")
    t.expect_bytes("j.json", before)


@case("write", "jsonset_invalid_json_refused_unchanged")
def _(t):
    t.copy_fx("data/invalid.json")
    before = t.bytes_of("data/invalid.json")
    rc, out, err = t.run(["set", t.p("data/invalid.json"), "a", "2", "--no-backup"])
    check(rc != 0, "set on invalid JSON must refuse (parse-checked before write)")
    t.expect_bytes("data/invalid.json", before)


@case("write", "jsonset_hash_guard_fail_unchanged")
def _(t):
    t.write("j.json", '{"k": 0}\n')
    before = t.bytes_of("j.json")
    rc, out, err = t.run(["set", t.p("j.json"), "k", "1", "--hash=00000000", "--no-backup"])
    check(rc != 0, "hash guard on set must refuse")
    t.expect_bytes("j.json", before)


@case("write", "jsonc_existing_surgical_preserves_comments")
def _(t):
    t.copy_fx("data/jsonc.jsonc")
    rc, out, err = t.run(["json-set", t.p("data/jsonc.jsonc"), "a", "2", "--no-backup"])
    t.expect_rc(rc, 0)
    want = '{\n  // a comment\n  "a": 2, /* inline */\n  "b": "x",\n}\n'
    t.expect_bytes("data/jsonc.jsonc", want)


@case("write", "jsonc_create_missing_rc2_unchanged")
def _(t):
    t.copy_fx("data/jsonc.jsonc")
    before = t.bytes_of("data/jsonc.jsonc")
    rc, out, err = t.run(["json-set", t.p("data/jsonc.jsonc"), "newkey", "2", "--no-backup"])
    t.expect_rc(rc, 2, "JSONC creation must refuse (SPEC v4)")
    t.expect_bytes("data/jsonc.jsonc", before)


@case("write", "tomlset_existing_preserves_comment_and_spacing")
def _(t):
    t.copy_fx("data/settings.toml")
    rc, out, err = t.run(["toml-set", t.p("data/settings.toml"), "a", "5", "--no-backup"])
    t.expect_rc(rc, 0)
    want = 'a = 5 # top comment\nspaced   =   "keep"\n\n[sec]\nb = "x" # bee\nn = 42\n'
    t.expect_bytes("data/settings.toml", want)


@case("write", "tomlset_missing_key_in_section")
def _(t):
    t.copy_fx("data/settings.toml")
    rc, out, err = t.run(["toml-set", t.p("data/settings.toml"), "sec.c", "3", "--no-backup"])
    t.expect_rc(rc, 0)
    text = t.bytes_of("data/settings.toml").decode("utf-8")
    check('b = "x" # bee' in text and "c = 3" in text, f"missing-in-section wrong: {text!r}")
    check(text.index("c = 3") > text.index("[sec]"), "new key must land in its section")


@case("write", "tomlset_missing_section_appended_at_eof")
def _(t):
    t.copy_fx("data/settings.toml")
    rc, out, err = t.run(["toml-set", t.p("data/settings.toml"), "newsec.k", "v", "--no-backup"])
    t.expect_rc(rc, 0)
    text = t.bytes_of("data/settings.toml").decode("utf-8")
    check(text.startswith('a = 1 # top comment\nspaced   =   "keep"\n\n[sec]\nb = "x" # bee\nn = 42\n'),
          f"original bytes must be a prefix: {text!r}")
    check("[newsec]" in text and 'k = "v"' in text, f"new section missing: {text!r}")


@case("write", "tomlset_null_rc2_unchanged")
def _(t):
    t.copy_fx("data/settings.toml")
    before = t.bytes_of("data/settings.toml")
    rc, out, err = t.run(["toml-set", t.p("data/settings.toml"), "a", "null", "--no-backup"])
    t.expect_rc(rc, 2, "TOML null must refuse rc2 (SPEC v4)")
    t.expect_bytes("data/settings.toml", before)


@case("write", "tomlset_missing_file_refused",
       xfail={"rust": "rust creates the missing file rc0 (observed 2026-12-27); SPEC Commands 2b: existing file required; python/go/blood refuse rc2"})
def _(t):
    rc, out, err = t.run(["toml-set", t.p("nope.toml"), "a", "1"])
    check(rc != 0, "toml-set on missing file must refuse (existing file required)")


@case("write", "envset_existing_preserves_export_and_comment",
       xfail={"rust": "SPEC 2b/v4: env-set preserves trailing comments; rust drops ' # keepme' on env-set (observed 2026-12-27)"})
def _(t):
    t.copy_fx("data/app.env")
    rc, out, err = t.run(["env-set", t.p("data/app.env"), "FOO", "new", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("data/app.env", 'export FOO=new # keepme\nBAR=keep\nSPACED=  value  \n')


@case("write", "envset_missing_key_appends_at_eof")
def _(t):
    t.copy_fx("data/app.env")
    rc, out, err = t.run(["env-set", t.p("data/app.env"), "NEWKEY", "v1", "--no-backup"])
    t.expect_rc(rc, 0)
    text = t.bytes_of("data/app.env").decode("utf-8")
    check(text.startswith('export FOO=old # keepme\nBAR=keep\nSPACED=  value  \n'), f"prefix changed: {text!r}")
    check(text.rstrip("\n").endswith("NEWKEY=v1"), f"appended line missing: {text!r}")


@case("write", "envset_newline_value_rc2_unchanged")
def _(t):
    t.copy_fx("data/app.env")
    before = t.bytes_of("data/app.env")
    rc, out, err = t.run(["env-set", t.p("data/app.env"), "FOO", "a\nb", "--no-backup"])
    t.expect_rc(rc, 2, "env newline value must refuse rc2 (SPEC v4)")
    t.expect_bytes("data/app.env", before)


@case("write", "envset_missing_file_refused",
       xfail={"rust": "rust creates the missing file rc0 (observed 2026-12-27); SPEC Commands 2b: existing file required; python/go/blood refuse rc2"})
def _(t):
    rc, out, err = t.run(["env-set", t.p("nope.env"), "FOO", "x"])
    check(rc != 0, "env-set on missing file must refuse")


@case("write", "delete_with_backup")
def _(t):
    t.write("a.txt", "to delete\n")
    rc, out, err = t.run(["delete", t.p("a.txt")])
    t.expect_rc(rc, 0)
    check(not (t.d / "a.txt").exists(), "deleted file still present")
    t.expect_bytes("a.txt.pre-edit.bak", "to delete\n")


@case("write", "delete_no_backup")
def _(t):
    t.write("a.txt", "to delete\n")
    rc, out, err = t.run(["delete", t.p("a.txt"), "--no-backup"])
    t.expect_rc(rc, 0)
    check(t.files() == [], f"delete --no-backup left: {t.files()}")


@case("write", "delete_missing_nonzero")
def _(t):
    rc, out, err = t.run(["delete", t.p("nope.txt")])
    check(rc != 0, "delete of missing file must fail")


@case("write", "delete_wrong_hash_rc2_unchanged")
def _(t):
    t.write("a.txt", "keep me\n")
    rc, out, err = t.run(["delete", t.p("a.txt"), "--hash=00000000"])
    t.expect_rc(rc, 2, "wrong-hash delete (SPEC v4)")
    t.expect_bytes("a.txt", "keep me\n")


@case("write", "rename_basic_creates_parents")
def _(t):
    t.write("a.txt", "payload\n")
    rc, out, err = t.run(["rename", t.p("a.txt"), t.p("deep/nested/b.txt")])
    t.expect_rc(rc, 0)
    check(not (t.d / "a.txt").exists(), "source still present after rename")
    t.expect_bytes("deep/nested/b.txt", "payload\n")


@case("write", "rename_onto_existing_rc2_unchanged")
def _(t):
    t.write("a.txt", "source\n")
    t.write("b.txt", "dest\n")
    rc, out, err = t.run(["rename", t.p("a.txt"), t.p("b.txt")])
    t.expect_rc(rc, 2, "rename onto existing must refuse rc2 (SPEC 2c)")
    t.expect_bytes("a.txt", "source\n")
    t.expect_bytes("b.txt", "dest\n")


@case("write", "rename_wrong_hash_rc2_unchanged")
def _(t):
    t.write("a.txt", "source\n")
    rc, out, err = t.run(["rename", t.p("a.txt"), t.p("b.txt"), "--hash=00000000"])
    t.expect_rc(rc, 2, "wrong-hash rename must refuse rc2")
    t.expect_bytes("a.txt", "source\n")
    check(not (t.d / "b.txt").exists(), "dest created despite hash refusal")


@case("write", "batch_sequential_diff_and_apply")
def _(t):
    t.write("a.txt", "alpha one\n")
    t.write("b.txt", "beta two\n")
    payload = {"mode": "sequential", "dry_run": False, "ops": [
        {"op": "replace", "path": t.p("a.txt"), "old": "alpha", "new": "ALPHA", "count": "1"},
        {"op": "replace", "path": t.p("b.txt"), "old": "beta", "new": "BETA", "count": "1"}]}
    rc, out, err = t.run(["batch", "--ops", "-"], inp=json.dumps(payload))
    t.expect_rc(rc, 0)
    for needle in ("--- ", "+++ ", "@@"):
        check(needle in out, f"batch diff missing {needle!r}: {out[:300]!r}")
    t.expect_bytes("a.txt", "ALPHA one\n")
    t.expect_bytes("b.txt", "BETA two\n")


@case("write", "batch_bad_op_midlist_writes_nothing_names_index")
def _(t):
    t.write("a.txt", "alpha one\n")
    t.write("b.txt", "beta two\n")
    payload = {"mode": "sequential", "dry_run": False, "ops": [
        {"op": "replace", "path": t.p("a.txt"), "old": "alpha", "new": "ALPHA", "count": "1"},
        {"op": "replace", "path": t.p("b.txt"), "old": "beta", "new": "BETA", "count": "5"}]}
    rc, out, err = t.run(["batch", "--ops", "-"], inp=json.dumps(payload))
    check(rc != 0, "bad-count batch must fail")
    combined = (out + err).lower()
    check("1" in combined and ("op" in combined or "index" in combined),
          f"error must name failing op index 1: {(out+err)[:300]!r}")
    t.expect_bytes("a.txt", "alpha one\n")
    t.expect_bytes("b.txt", "beta two\n")
    check(t.files() == ["a.txt", "b.txt"], f"failed batch left files: {t.files()}")


@case("write", "batch_dry_run_diff_writes_nothing")
def _(t):
    t.write("a.txt", "alpha one\n")
    payload = {"mode": "sequential", "dry_run": True, "ops": [
        {"op": "replace", "path": t.p("a.txt"), "old": "alpha", "new": "ALPHA", "count": "1"}]}
    rc, out, err = t.run(["batch", "--ops", "-"], inp=json.dumps(payload))
    t.expect_rc(rc, 0)
    check("ALPHA" in out and "--- " in out, f"dry-run diff expected: {out[:300]!r}")
    t.expect_bytes("a.txt", "alpha one\n")
    check(t.files() == ["a.txt"], f"batch dry-run left files: {t.files()}")


@case("write", "batch_no_backup_no_fsync_flags",
       xfail={"python": "SPEC v6.2: batch must honor CLI --no-backup (effective backup = per-op AND not --no-backup); python writes .pre-edit.bak anyway (observed 2026-12-27)", "blood": "SPEC v6.2: batch must honor CLI --no-backup; blood writes .pre-edit.bak anyway (observed 2026-12-27)"})
def _(t):
    t.write("a.txt", "alpha one\n")
    payload = {"mode": "sequential", "dry_run": False, "ops": [
        {"op": "replace", "path": t.p("a.txt"), "old": "alpha", "new": "ALPHA", "count": "1", "backup": True}]}
    rc, out, err = t.run(["batch", "--ops", "-", "--no-backup", "--no-fsync"], inp=json.dumps(payload))
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "ALPHA one\n")
    check(t.files() == ["a.txt"], f"--no-backup batch left backups: {t.files()}")


@case("write", "batch_write_append_jsonset_ops")
def _(t):
    t.write("j.json", '{"a": 1}\n')
    payload = {"mode": "sequential", "dry_run": False, "ops": [
        {"op": "write", "path": t.p("new.txt"), "text": "fresh\n"},
        {"op": "append", "path": t.p("new.txt"), "text": "more\n"},
        {"op": "json-set", "path": t.p("j.json"), "key": "a", "value": 7}]}
    rc, out, err = t.run(["batch", "--ops", "-"], inp=json.dumps(payload))
    t.expect_rc(rc, 0)
    t.expect_bytes("new.txt", "fresh\nmore\n")
    check(json.loads(t.bytes_of("j.json").decode()) == {"a": 7}, "batch json-set wrong")


@case("write", "batch_parallel_four_files")
def _(t):
    names = []
    ops = []
    for i in range(4):
        t.write(f"f{i}.txt", f"tok{i} here\n")
        names.append(f"f{i}.txt")
        ops.append({"op": "replace", "path": t.p(f"f{i}.txt"), "old": f"tok{i}", "new": f"TOK{i}", "count": "1"})
    payload = {"mode": "parallel", "dry_run": False, "ops": ops}
    rc, out, err = t.run(["batch", "--ops", "-"], inp=json.dumps(payload))
    t.expect_rc(rc, 0)
    for i in range(4):
        t.expect_bytes(f"f{i}.txt", f"TOK{i} here\n")


@case("write", "batch_delete_op_sequential")
def _(t):
    t.write("a.txt", "gone soon\n")
    payload = {"mode": "sequential", "dry_run": False, "ops": [{"op": "delete", "path": t.p("a.txt")}]}
    rc, out, err = t.run(["batch", "--ops", "-"], inp=json.dumps(payload))
    t.expect_rc(rc, 0)
    check(not (t.d / "a.txt").exists(), "batch delete did not remove")
    t.expect_bytes("a.txt.pre-edit.bak", "gone soon\n")


@case("write", "batch_invalid_json_payload_writes_nothing")
def _(t):
    t.write("a.txt", "alpha one\n")
    rc, out, err = t.run(["batch", "--ops", "-"], inp="{not json")
    check(rc != 0, "invalid batch payload must fail")
    t.expect_bytes("a.txt", "alpha one\n")
    check(t.files() == ["a.txt"], f"invalid payload left files: {t.files()}")


@case("write", "batch_regex_invalid_op_writes_nothing")
def _(t):
    t.write("a.txt", "alpha 123\n")
    payload = {"mode": "sequential", "dry_run": False, "ops": [
        {"op": "replace", "path": t.p("a.txt"), "old": "alpha", "new": "ALPHA", "count": "1"},
        {"op": "regex", "path": t.p("a.txt"), "pattern": "[unclosed", "new": "x", "count": "1"}]}
    rc, out, err = t.run(["batch", "--ops", "-"], inp=json.dumps(payload))
    check(rc != 0, "batch with uncompilable regex must fail validation (SPEC v6)")
    t.expect_bytes("a.txt", "alpha 123\n")
    check(t.files() == ["a.txt"], f"failed regex batch left files: {t.files()}")


@case("write", "strip_bom_utf8")
def _(t):
    t.copy_fx("text/bom-utf8.txt")
    rc, out, err = t.run(["strip-bom", t.p("text/bom-utf8.txt")])
    t.expect_rc(rc, 0)
    t.expect_bytes("text/bom-utf8.txt", "hello bom needle\nsecond\n")


@case("write", "strip_bom_utf16le_becomes_utf8")
def _(t):
    t.copy_fx("text/utf16le.txt")
    rc, out, err = t.run(["strip-bom", t.p("text/utf16le.txt")])
    t.expect_rc(rc, 0)
    t.expect_bytes("text/utf16le.txt", "hello u16 needle\nsecond line\n")


@case("write", "atomicity_no_temp_leftovers_success_and_failure")
def _(t):
    t.write("a.txt", "hello world hello\n")
    rc, out, err = _rep(t, "a.txt", "hello", "HELLO", "--count=2", "--no-backup")
    t.expect_rc(rc, 0)
    check(t.files() == ["a.txt"], f"temp leftovers after success: {t.files()}")
    rc, out, err = _rep(t, "a.txt", "HELLO", "X", "--count=9")
    check(rc != 0, "guard should fail")
    check(t.files() == ["a.txt"], f"temp leftovers after failure: {t.files()}")


@case("write", "hardlink_writes_in_place_both_names_see_change")
def _(t):
    t.write("h1.txt", "hello hard\n")
    try:
        os.link(t.p("h1.txt"), t.p("h2.txt"))
    except OSError as e:
        raise SkipCase(f"hardlink unavailable: {e}")
    rc, out, err = _rep(t, "h1.txt", "hard", "HARD", "--no-backup")
    t.expect_rc(rc, 0)
    t.expect_bytes("h1.txt", "hello HARD\n")
    t.expect_bytes("h2.txt", "hello HARD\n")
    check(os.stat(t.p("h1.txt")).st_nlink >= 2, "nlink must be preserved (SPEC v4)")


@case("write", "symlink_replace_writes_through_to_target")
def _(t):
    t.write("tgt.txt", "hello target\n")
    try:
        os.symlink(t.p("tgt.txt"), t.p("link.txt"))
    except OSError as e:
        raise SkipCase(f"symlink unavailable on this host: {e}")
    rc, out, err = _rep(t, "link.txt", "target", "TARGET")
    t.expect_rc(rc, 0)
    check((t.d / "link.txt").is_symlink(), "link must remain a symlink (SPEC v3)")
    t.expect_bytes("tgt.txt", "hello TARGET\n")
    t.expect_bytes("tgt.txt.pre-edit.bak", "hello target\n")


@case("write", "symlink_delete_removes_link_only")
def _(t):
    t.write("tgt.txt", "hello target\n")
    try:
        os.symlink(t.p("tgt.txt"), t.p("link.txt"))
    except OSError as e:
        raise SkipCase(f"symlink unavailable on this host: {e}")
    rc, out, err = t.run(["delete", t.p("link.txt"), "--no-backup"])
    t.expect_rc(rc, 0)
    check(not (t.d / "link.txt").is_symlink() and not (t.d / "link.txt").exists(), "link not removed")
    t.expect_bytes("tgt.txt", "hello target\n")


@case("write", "symlink_rename_moves_link")
def _(t):
    t.write("tgt.txt", "hello target\n")
    try:
        os.symlink(t.p("tgt.txt"), t.p("link.txt"))
    except OSError as e:
        raise SkipCase(f"symlink unavailable on this host: {e}")
    rc, out, err = t.run(["rename", t.p("link.txt"), t.p("moved.txt")])
    t.expect_rc(rc, 0)
    check((t.d / "moved.txt").is_symlink(), "renamed path must still be the symlink (SPEC v4)")
    t.expect_bytes("tgt.txt", "hello target\n")


@case("write", "flag_collision_dash_leading_old_value")
def _(t):
    t.write("a.txt", "a -foo b\n")
    rc, out, err = _rep(t, "a.txt", "-foo", "BAR", "--no-backup")
    t.expect_rc(rc, 0, "dash old value consumed as positional (SPEC v6.1)")
    t.expect_bytes("a.txt", "a BAR b\n")


@case("write", "flag_strict_tail_unknown_flag_rc2")
def _(t):
    t.write("a.txt", "hello\n")
    rc, out, err = _rep(t, "a.txt", "hello", "HELLO", "--bogus-flag")
    t.expect_rc(rc, 2, "unknown tail flag must fail rc2 (SPEC v6.1)")
    t.expect_bytes("a.txt", "hello\n")


# ================================================================ REGEX (grep + regex replace)
def _grep_lines(t, out):
    return [ln for ln in out.splitlines() if ln]


@case("regex", "grep_literal_substring_default")
def _(t):
    t.copy_fx("text/lf.txt")
    rc, out, err = t.run(["grep", "needle", t.p("text/lf.txt")])
    t.expect_rc(rc, 0)
    check("<D>/text/lf.txt:2:beta two needle" in out, f"grep shape wrong: {out!r}")


@case("regex", "grep_regex_dot_is_metachar")
def _(t):
    t.write("g.txt", "abc\naxc\na-c\n")
    rc, out, err = t.run(["grep", "a.c", t.p("g.txt")])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 3, f"a.c must match all 3 lines: {out!r}")


@case("regex", "grep_regex_groups_and_class")
def _(t):
    t.copy_fx("text/regex-rich.txt")
    rc, out, err = t.run(["grep", r"(alpha|beta)_[0-9]+", t.p("text/regex-rich.txt")])
    # case-sensitive: line1 alpha_42, line3 second token alpha_99; ALPHA_7 excluded
    t.expect_rc(rc, 0)
    lines = _grep_lines(t, out)
    check(len(lines) == 2, f"expected 2 matches: {out!r}")


@case("regex", "grep_case_insensitive_flag")
def _(t):
    t.copy_fx("text/regex-rich.txt")
    rc, out, err = t.run(["grep", "alpha", t.p("text/regex-rich.txt"), "-i"])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 2, f"-i alpha lines 1 and 3: {out!r}")


@case("regex", "grep_case_sensitive_no_i")
def _(t):
    t.copy_fx("text/regex-rich.txt")
    rc, out, err = t.run(["grep", "ALPHA", t.p("text/regex-rich.txt"), "-i"])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 2, f"-i ALPHA should match lines 1,3: {out!r}")
    rc, out, err = t.run(["grep", "ALPHA", t.p("text/regex-rich.txt")])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 1, f"sensitive ALPHA only line 3: {out!r}")


@case("regex", "grep_anchors")
def _(t):
    t.copy_fx("text/regex-rich.txt")
    rc, out, err = t.run(["grep", "^start", t.p("text/regex-rich.txt")])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 1 and ":1:" in out, f"^start only line1: {out!r}")
    rc, out, err = t.run(["grep", "end$", t.p("text/regex-rich.txt")])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 1 and ":1:" in out, f"end$ only line1: {out!r}")


@case("regex", "grep_no_match_rc1_empty_stdout")
def _(t):
    t.copy_fx("text/lf.txt")
    rc, out, err = t.run(["grep", "zzz-never", t.p("text/lf.txt")])
    t.expect_rc(rc, 1, "no-match grep")
    check(out == "", f"no-match stdout must be empty: {out!r}")


@case("regex", "grep_max_cap_limits_lines")
def _(t):
    t.write("g.txt", "needle a\nneedle b\nneedle c\n")
    rc, out, err = t.run(["grep", "needle", t.p("g.txt"), "--max=2"])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 2, f"--max=2 must cap at 2: {out!r}")


@case("regex", "grep_default_cap_200_with_stderr_note")
def _(t):
    t.copy_fx("text/many-matches.txt")
    rc, out, err = t.run(["grep", "needle", t.p("text/many-matches.txt")])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 200, f"default cap 200: got {len(_grep_lines(t, out))}")
    check("200" in err or "capped" in err.lower(), f"cap note on stderr expected: {err!r}")


@case("regex", "grep_max_zero_unlimited")
def _(t):
    t.copy_fx("text/many-matches.txt")
    rc, out, err = t.run(["grep", "needle", t.p("text/many-matches.txt"), "--max=0"])
    t.expect_rc(rc, 0)
    check(len(_grep_lines(t, out)) == 250, f"--max=0 must be unlimited: got {len(_grep_lines(t, out))}")


@case("regex", "grep_binary_file_skipped_rc1")
def _(t):
    t.copy_fx("text/binary.bin")
    rc, out, err = t.run(["grep", "needle", t.p("text/binary.bin")])
    t.expect_rc(rc, 1, "binary-only grep is no-match")
    check(out == "", "binary grep must emit no stdout")


@case("regex", "grep_binary_plus_text_only_text_matches")
def _(t):
    t.copy_fx("text/binary.bin", "bin.dat")
    t.write("a.txt", "needle here\n")
    rc, out, err = t.run(["grep", "needle", t.p("bin.dat"), t.p("a.txt")])
    t.expect_rc(rc, 0)
    check("needle here" in out and "binary" not in out.lower().split("needle")[0][-40:], f"only text match expected: {out!r}")
    check("bin.dat" not in out, f"binary file leaked into matches: {out!r}")


@case("regex", "grep_elision_long_line")
def _(t):
    t.copy_fx("text/longlines.txt")
    rc, out, err = t.run(["grep", "needle", t.p("text/longlines.txt")])
    t.expect_rc(rc, 0)
    check("x" * 200 + "...[+" in out and "x" * 201 not in out, f"grep elision wrong: {out[:260]!r}")


@case("regex", "grep_directory_recursion_sorted_skips_git")
def _(t):
    root = t.copy_tree("tree")
    rc, out, err = t.run(["grep", "needle", str(root)])
    t.expect_rc(rc, 0)
    # Independent oracle: sorted relpaths, skip .git + binary, text decode utf-8.
    want = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(t.d).as_posix()
        if "/.git/" in rel or rel.startswith("tree/.git/"):
            continue
        data = p.read_bytes()
        if b"\x00" in data[:8192]:
            continue
        for i, line in enumerate(data.decode("utf-8").splitlines(), 1):
            if "needle" in line:
                want.append(f"<D>/{rel}:{i}:{elide(line)}")
    got = [ln for ln in out.splitlines() if ln]
    check(got == want, f"dir grep mismatch:\ngot={got!r}\nwant={want!r}")
    check("ignored" not in out, ".git content must never match (SPEC v6)")


@case("regex", "grep_glob_filter_on_directory")
def _(t):
    root = t.copy_tree("tree")
    rc, out, err = t.run(["grep", "needle", str(root), "--glob=*.txt"])
    t.expect_rc(rc, 0)
    check(".hidden.txt" in out and "sub/c.txt" in out, f"txt matches missing: {out!r}")
    check(".md" not in out and ".log" not in out and "hidden2" not in out, f"--glob leaked non-txt: {out!r}")


@case("regex", "grep_utf16_file_matches")
def _(t):
    t.copy_fx("text/utf16le.txt")
    rc, out, err = t.run(["grep", "needle", t.p("text/utf16le.txt")])
    t.expect_rc(rc, 0)
    check(":1:hello u16 needle" in out, f"utf16 grep wrong: {out!r}")


@case("regex", "grep_latin1_file_matches")
def _(t):
    t.copy_fx("text/latin1.txt")
    rc, out, err = t.run(["grep", "needle", t.p("text/latin1.txt")])
    t.expect_rc(rc, 0)
    check("caf" in out and "needle" in out, f"latin1 grep wrong: {out!r}")


@case("regex", "regex_replace_group_ref_backslash1")
def _(t):
    t.write("a.txt", "hello world hello\n")
    rc, out, err = t.run(["regex", t.p("a.txt"), r"hello (world)", r"HELLO-\1", "--count=1", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "HELLO-world hello\n")


@case("regex", "regex_replace_named_group_ref")
def _(t):
    t.write("a.txt", "key=42 end\n")
    rc, out, err = t.run(["regex", t.p("a.txt"), r"(?P<k>\w+)=(\d+)", r"\g<k>:\2", "--count=1", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "key:42 end\n")


@case("regex", "regex_replace_literal_backslash")
def _(t):
    t.write("a.txt", "num 7 here\n")
    rc, out, err = t.run(["regex", t.p("a.txt"), r"(\d+)", r"[\\\1]", "--count=1", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "num [\\7] here\n")


@case("regex", "regex_replace_count_guard_fail_unchanged")
def _(t):
    t.write("a.txt", "a1 a2 a3\n")
    before = t.bytes_of("a.txt")
    rc, out, err = t.run(["regex", t.p("a.txt"), r"a\d", "X", "--count=2"])
    check(rc != 0, "exact-2 with 3 matches must fail")
    t.expect_bytes("a.txt", before)
    check(t.files() == ["a.txt"], f"guard failure left files: {t.files()}")


@case("regex", "regex_replace_count_any")
def _(t):
    t.write("a.txt", "a1 a2 a3\n")
    rc, out, err = t.run(["regex", t.p("a.txt"), r"a\d", "X", "--count=any", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "X X X\n")


@case("regex", "regex_replace_dry_run_no_write")
def _(t):
    t.write("a.txt", "hello world\n")
    rc, out, err = t.run(["regex", t.p("a.txt"), r"world", "WORLD", "--dry-run"])
    t.expect_rc(rc, 0)
    t.expect_bytes("a.txt", "hello world\n")
    check(t.files() == ["a.txt"], f"regex dry-run left files: {t.files()}")


@case("regex", "regex_replace_crlf_preserved")
def _(t):
    t.copy_fx("text/crlf.txt")
    rc, out, err = t.run(["regex", t.p("text/crlf.txt"), r"old", "NEW", "--count=1", "--no-backup"])
    t.expect_rc(rc, 0)
    t.expect_bytes("text/crlf.txt", b"one NEW one\r\ntwo keep needle\r\nthree keep\r\n")


@case("regex", "regex_pattern_backreference_per_engine_limits")
def _(t):
    # SPEC v6 engine limits: python oracle supports pattern backrefs; rust/go/blood rc2 unsupported.
    t.write("a.txt", "aa aa bb\n")
    want_rc = per_engine(t.engine, {"python": 0, "rust": 2, "go": 2, "blood": 2})
    rc, out, err = t.run(["regex", t.p("a.txt"), r"(\w+) \1", r"[\1]", "--count=1", "--no-backup"])
    if want_rc == 0:
        t.expect_rc(rc, 0)
        t.expect_bytes("a.txt", "[aa] bb\n")
    else:
        t.expect_rc(rc, 2, "backreference must refuse rc2")
        check("unsupported regex construct" in err.lower(), f"must name construct: {err!r}")
        t.expect_bytes("a.txt", "aa aa bb\n")


@case("regex", "regex_lookahead_per_engine_limits")
def _(t):
    # SPEC v6: rust + python support lookahead; go/blood (RE2) refuse rc2.
    t.write("a.txt", "foo123 bar45\n")
    want_rc = per_engine(t.engine, {"python": 0, "rust": 0, "go": 2, "blood": 2})
    rc, out, err = t.run(["regex", t.p("a.txt"), r"\d+(?= bar)", "N", "--count=1", "--no-backup"])
    if want_rc == 0:
        t.expect_rc(rc, 0)
        t.expect_bytes("a.txt", "fooN bar45\n")
    else:
        t.expect_rc(rc, 2, "lookahead must refuse rc2 where unsupported")
        check("unsupported regex construct" in err.lower(), f"must name construct: {err!r}")
        t.expect_bytes("a.txt", "foo123 bar45\n")


@case("regex", "regex_atomic_group_per_engine_limits")
def _(t):
    # SPEC v6: atomic groups refuse rc2 on rust/go/blood; python re supports them.
    t.write("a.txt", "aaab\n")
    want_rc = per_engine(t.engine, {"python": 2, "rust": 2, "go": 2, "blood": 2})
    rc, out, err = t.run(["regex", t.p("a.txt"), r"(?>a+)b", r"X\1", "--count=1", "--no-backup"])
    if want_rc == 0:
        t.expect_rc(rc, 0)
        check(t.bytes_of("a.txt") != b"aaab\n", "python atomic replace did nothing")
    else:
        t.expect_rc(rc, 2, "atomic group must refuse rc2")
        check("unsupported regex construct" in err.lower(), f"must name construct: {err!r}")
        t.expect_bytes("a.txt", "aaab\n")


@case("regex", "regex_invalid_pattern_rc2_unchanged")
def _(t):
    t.write("a.txt", "hello\n")
    rc, out, err = t.run(["regex", t.p("a.txt"), "[unclosed", "x", "--count=1"])
    t.expect_rc(rc, 2, "invalid regex pattern")
    t.expect_bytes("a.txt", "hello\n")


@case("regex", "grep_dash_pattern_after_separator")
def _(t):
    t.write("g.txt", "-needle line\nplain\n")
    rc, out, err = t.run(["grep", "--", "-needle", t.p("g.txt")])
    t.expect_rc(rc, 0, "dash pattern via -- separator (SPEC v6.1)")
    check("-needle line" in out, f"dash grep wrong: {out!r}")


@case("regex", "grep_heavy_huge_regex_count", heavy=True)
def _(t):
    t.copy_fx("text/huge.txt")
    rc, out, err = t.run(["grep", "HUGE_NEEDLE", t.p("text/huge.txt")])
    t.expect_rc(rc, 0)
    check("line_200001" in out, f"huge grep wrong: {out[:200]!r}")


# ================================================================ GLOB
def _glob(t, *pats, root="tree"):
    return t.run(["glob", *pats, f"--root={t.p(root)}"])


@case("glob", "glob_star_txt_root_relative_sorted")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "*.txt")
    t.expect_rc(rc, 0)
    got = out.splitlines()
    want_plain = ["a.txt", "file1.txt", "file2.txt", "fileA.txt"]
    for w in want_plain:
        check(w in got, f"{w} missing from *.txt: {got!r}")
    check(all("\\\\" not in ln for ln in got), "glob output must use forward slashes")
    check(got == sorted(got, key=lambda s: s.lower()) or got == sorted(got),
          f"glob output must be sorted: {got!r}")


@case("glob", "glob_starstar_spans_segments_incl_zero")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "**/*.txt")
    t.expect_rc(rc, 0)
    got = out.splitlines()
    check("a.txt" in got, f"** must include zero segments (root a.txt): {got!r}")
    check("sub/c.txt" in got and "sub/deep/e.txt" in got, f"** recursion missing: {got!r}")
    check(not any(".git" in ln for ln in got), f".git must be skipped: {got!r}")


@case("glob", "glob_question_mark_single_char")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "file?.txt")
    t.expect_rc(rc, 0)
    check(sorted(out.splitlines()) == ["file1.txt", "file2.txt", "fileA.txt"], f"?: {out!r}")


@case("glob", "glob_char_class_range")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "file[0-9].txt")
    t.expect_rc(rc, 0)
    check(sorted(out.splitlines()) == ["file1.txt", "file2.txt"], f"class range: {out!r}")


@case("glob", "glob_char_class_negation_bang")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "file[!0-9].txt")
    t.expect_rc(rc, 0)
    check(out.splitlines() == ["fileA.txt"], f"[!...] negation: {out!r}")


@case("glob", "glob_case_insensitive_extension")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "*.TXT")
    t.expect_rc(rc, 0)
    got = out.splitlines()
    check("UPPER.TXT" in got and "a.txt" in got, f"case-insensitive *.TXT: {got!r}")


@case("glob", "glob_hidden_dotfile_explicit_and_star")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, ".*.txt")
    t.expect_rc(rc, 0)
    check(out.splitlines() == [".hidden.txt"], f"explicit dot pattern: {out!r}")
    rc, out, err = _glob(t, "*.txt")
    t.expect_rc(rc, 0)
    check(".hidden.txt" in out.splitlines(),
          f"SPEC skips only .git; * must include dotfiles: {out!r}")


@case("glob", "glob_git_always_skipped")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "**/*")
    t.expect_rc(rc, 0)
    check(not any(".git" in ln for ln in out.splitlines()), f".git leaked: {out!r}")
    check("ignored.txt" not in out, ".git file leaked")


@case("glob", "glob_dedup_overlapping_patterns")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "*.txt", "**/*.txt")
    t.expect_rc(rc, 0)
    got = out.splitlines()
    check(len(got) == len(set(got)), f"duplicates in glob output: {got!r}")
    check("a.txt" in got and "sub/deep/e.txt" in got, f"dedup union wrong: {got!r}")


@case("glob", "glob_no_match_rc1_empty")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "zzz-no-match-*")
    t.expect_rc(rc, 1, "glob no-match (SPEC v6)")
    check(out == "", f"no-match stdout must be empty: {out!r}")


@case("glob", "glob_files_only_directories_not_printed")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "sub*")
    t.expect_rc(rc, 1, "directories never match (files only)")
    check(out == "", f"dir match leaked: {out!r}")


@case("glob", "glob_default_root_is_cwd")
def _(t):
    root = t.copy_tree("tree")
    rc, out, err = t.run(["glob", "*.log"], cwd=str(root))
    t.expect_rc(rc, 0)
    check(out.splitlines() == ["b.log"], f"default root=cwd: {out!r}")


@case("glob", "glob_subdir_pattern")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "sub/*.txt")
    t.expect_rc(rc, 0)
    check(out.splitlines() == ["sub/c.txt"], f"subdir pattern: {out!r}")


@case("glob", "glob_starstar_middle_segment")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "sub/**/e.txt")
    t.expect_rc(rc, 0)
    check(out.splitlines() == ["sub/deep/e.txt"], f"** middle: {out!r}")


@case("glob", "glob_spaces_and_unicode_names")
def _(t):
    t.copy_tree("tree")
    rc, out, err = _glob(t, "*.txt")
    t.expect_rc(rc, 0)
    got = out.splitlines()
    check("with spaces.txt" in got, f"spaces name missing: {got!r}")
    check(any("unicode-" in ln for ln in got), f"unicode name missing: {got!r}")


@case("glob", "glob_absolute_pattern_prints_absolute")
def _(t):
    root = t.copy_tree("tree")
    pat = str(root).replace("\\\\", "/") + "/sub/*.txt"
    rc, out, err = t.run(["glob", pat])
    t.expect_rc(rc, 0)
    got = [ln.replace("\\\\", "/") for ln in out.splitlines()]
    check(len(got) == 1 and got[0].endswith("/sub/c.txt") and got[0].startswith("<D>/"),
          f"absolute glob must print absolute paths: {got!r}")


# ================================================================ CROSS
@case("cross", "check_lf_text_shape")
def _(t):
    t.copy_fx("text/lf.txt")
    data = t.bytes_of("text/lf.txt")
    rc, out, err = t.run(["check", t.p("text/lf.txt")])
    t.expect_rc(rc, 0)
    want = f"<D>/text/lf.txt: bytes={len(data)} bom=false nl=LF json=- sha256={sha12(data)}"
    check(out.strip() == want, f"check shape:\ngot={out.strip()!r}\nwant={want!r}")


@case("cross", "check_crlf_shape")
def _(t):
    t.copy_fx("text/crlf.txt")
    data = t.bytes_of("text/crlf.txt")
    rc, out, err = t.run(["check", t.p("text/crlf.txt")])
    t.expect_rc(rc, 0)
    check(f"bytes={len(data)} bom=false nl=CRLF json=- sha256={sha12(data)}" in out, f"CRLF check: {out!r}")


@case("cross", "check_bom_rc1")
def _(t):
    t.copy_fx("text/bom-utf8.txt")
    rc, out, err = t.run(["check", t.p("text/bom-utf8.txt")])
    t.expect_rc(rc, 1, "any BOM -> exit 1 (SPEC Commands 7)")
    check("bom=true" in out, f"bom=true expected: {out!r}")


@case("cross", "check_valid_json_ok")
def _(t):
    t.copy_fx("data/valid.json")
    rc, out, err = t.run(["check", t.p("data/valid.json")])
    t.expect_rc(rc, 0)
    check("json=ok" in out, f"valid json: {out!r}")


@case("cross", "check_invalid_json_rc1")
def _(t):
    t.copy_fx("data/invalid.json")
    rc, out, err = t.run(["check", t.p("data/invalid.json")])
    t.expect_rc(rc, 1, "invalid JSON -> exit 1")
    check("json=INVALID" in out, f"invalid token expected: {out!r}")


@case("cross", "check_binary_never_decode_errors")
def _(t):
    t.copy_fx("text/binary.bin")
    rc, out, err = t.run(["check", t.p("text/binary.bin")])
    t.expect_rc(rc, 0, "binary check must not error (SPEC v2 json=-)")
    check("json=-" in out and "bom=false" in out, f"binary check shape: {out!r}")


@case("cross", "check_utf16_bom_true_rc1")
def _(t):
    t.copy_fx("text/utf16le.txt")
    rc, out, err = t.run(["check", t.p("text/utf16le.txt")])
    t.expect_rc(rc, 1)
    check("bom=true" in out, f"utf16 bom=true: {out!r}")


@case("cross", "check_latin1_json_dash_rc0")
def _(t):
    t.copy_fx("text/latin1.txt")
    rc, out, err = t.run(["check", t.p("text/latin1.txt")])
    t.expect_rc(rc, 0)
    check("json=-" in out, f"latin1 json=- (SPEC v2): {out!r}")


@case("cross", "check_empty_file")
def _(t):
    t.copy_fx("text/empty.txt")
    rc, out, err = t.run(["check", t.p("text/empty.txt")])
    t.expect_rc(rc, 0)
    check("bytes=0" in out and f"sha256={sha12(b'')}" in out, f"empty check: {out!r}")


@case("cross", "check_missing_file_nonzero")
def _(t):
    rc, out, err = t.run(["check", t.p("nope.txt")])
    check(rc != 0, "check on missing file must fail")


@case("cross", "hash_single_full_sha256_two_spaces_path")
def _(t):
    t.copy_fx("text/lf.txt")
    full = hashlib.sha256(t.bytes_of("text/lf.txt")).hexdigest()
    rc, out, err = t.run(["hash", t.p("text/lf.txt")])
    t.expect_rc(rc, 0)
    check(out.strip() == f"{full}  <D>/text/lf.txt", f"hash shape: {out.strip()!r}")


@case("cross", "hash_multiple_in_arg_order")
def _(t):
    t.write("a.txt", "aaa\n")
    t.write("b.txt", "bbb\n")
    rc, out, err = t.run(["hash", t.p("b.txt"), t.p("a.txt")])
    t.expect_rc(rc, 0)
    lines = out.splitlines()
    check(len(lines) == 2 and "b.txt" in lines[0] and "a.txt" in lines[1], f"hash order: {lines!r}")


@case("cross", "hash_missing_nonzero")
def _(t):
    rc, out, err = t.run(["hash", t.p("nope.txt")])
    check(rc != 0, "hash of missing file must fail")


@case("cross", "serve_ping_pong")
def _(t):
    by = t.serve([{"id": 1, "op": "ping"}])
    check(by[1]["ok"] is True and by[1]["out"] == "pong", f"ping: {by[1]!r}")


@case("cross", "serve_echo")
def _(t):
    by = t.serve([{"id": 7, "op": "echo", "text": "hi there"}])
    check(by[7]["ok"] is True and by[7]["out"] == "hi there", f"echo: {by[7]!r}")


@case("cross", "serve_replace_mutating")
def _(t):
    t.write("s.txt", "alpha one\n")
    by = t.serve([{"id": 2, "op": "replace", "path": t.p("s.txt"), "old": "alpha",
                   "new": "ALPHA", "count": "1", "backup": False}])
    check(by[2]["ok"] is True, f"serve replace: {by[2]!r}")
    t.expect_bytes("s.txt", "ALPHA one\n")


@case("cross", "serve_read_then_unchanged_stub")
def _(t):
    t.copy_fx("text/lines.txt")
    by = t.serve([{"id": 1, "op": "read", "path": t.p("text/lines.txt")},
                  {"id": 2, "op": "read", "path": t.p("text/lines.txt")},
                  {"id": 3, "op": "read", "path": t.p("text/lines.txt"), "full": True}])
    check(by[1]["ok"] and "line1" in by[1]["out"], f"first read: {by[1]!r}")
    check("UNCHANGED" in by[2]["out"] and f"sha256:{sha12(t.bytes_of('text/lines.txt'))}" in by[2]["out"],
          f"identical re-read must return UNCHANGED stub (SPEC v2): {by[2]!r}")
    check("line1" in by[3]["out"] and "UNCHANGED" not in by[3]["out"], f"full:true bypasses stub: {by[3]!r}")


@case("cross", "serve_glob_and_regex_ops")
def _(t):
    t.copy_tree("tree")
    t.write("s.txt", "hello world\n")
    by = t.serve([{"id": 1, "op": "glob", "patterns": ["*.txt"], "root": t.p("tree")},
                  {"id": 2, "op": "regex", "path": t.p("s.txt"), "pattern": "hello (world)",
                   "new": "HELLO-\\1", "count": "1", "backup": False}])
    check(by[1]["ok"] and "a.txt" in by[1]["out"], f"serve glob: {by[1]!r}")
    check(by[2]["ok"], f"serve regex: {by[2]!r}")
    t.expect_bytes("s.txt", "HELLO-world\n")


@case("cross", "serve_bogus_op_ok_false")
def _(t):
    by = t.serve([{"id": 9, "op": "bogus-op"}])
    check(by[9]["ok"] is False and by[9].get("error"), f"bogus serve op: {by[9]!r}")


@case("cross", "noargs_and_unknown_command_rc2")
def _(t):
    rc, out, err = t.run([])
    t.expect_rc(rc, 2, "no args")
    rc, out, err = t.run(["boguscmd"])
    t.expect_rc(rc, 2, "unknown command")


@case("cross", "help_top_level_per_engine_limits")
def _(t):
    # SPEC v4 known limit: Blood --help exits 2; others exit 0.
    want = per_engine(t.engine, {"python": 0, "go": 0, "rust": 0, "blood": 2})
    rc, out, err = t.run(["--help"])
    t.expect_rc(rc, want, "--help")


@case("cross", "variadic_unknown_dash_flag_rc2")
def _(t):
    t.write("a.txt", "x\n")
    rc, out, err = t.run(["hash", "--bogus-flag", t.p("a.txt")])
    t.expect_rc(rc, 2, "unknown dash token in variadic tail (SPEC v6.1)")
    t.expect_bytes("a.txt", "x\n")


@case("cross", "concurrency_disjoint_edits_both_apply")
def _(t):
    # SPEC v7: per-target lock serializes; disjoint edits both land.
    t.write("c.txt", "alpha beta\n")
    procs = []
    for old, new in (("alpha", "ALPHA"), ("beta", "BETA")):
        procs.append(subprocess.Popen(
            list(t.cmd) + ["replace", t.p("c.txt"), old, new, "--count=1", "--no-backup"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace"))
    results = [p.communicate(timeout=60) for p in procs]
    rcs = [p.returncode for p in procs]
    check(all(rc == 0 for rc in rcs), f"concurrent disjoint replaces rcs={rcs} outs={results!r}")
    t.expect_bytes("c.txt", "ALPHA BETA\n")


# ------------------------------------------------------------------ driver
def discover_engines(requested):
    found, missing = {}, {}
    for name, spec in ENGINE_DEFS.items():
        if requested and name not in requested:
            continue
        cands = spec["candidates"]
        hit = next((c for c in cands if c.is_file()), None)
        if hit is None:
            missing[name] = spec["build"]
        elif name == "python":
            found[name] = [sys.executable, str(hit)]
        else:
            found[name] = [str(hit)]
    return found, missing


def ensure_fixtures(fixture_root, need_huge):
    import gen_fixtures as gf
    fixture_root = Path(fixture_root)
    huge = fixture_root / "text" / "huge.txt"
    lf = fixture_root / "text" / "lf.txt"
    if lf.is_file() and (huge.is_file() or not need_huge):
        return
    print(f"generating fixtures -> {fixture_root} (huge={need_huge})")
    gf.generate(fixture_root, include_huge=need_huge, refresh_manifest=False)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Forgers SPEC evals (4 engines x per-ability cases)")
    ap.add_argument("--engine", default="", help="comma list subset: rust,go,blood,python")
    ap.add_argument("--ability", default="", help="one ability: read|write|regex|glob|cross")
    ap.add_argument("--quick", action="store_true", help="skip heavy (200k-line) cases")
    ap.add_argument("--list", action="store_true", help="list cases and exit")
    ap.add_argument("--work", default="", help="scratch work root (default: a %%TEMP%% subdir)")
    ap.add_argument("--fixtures", default=str(Path(tempfile.gettempdir()) / "forgers-evals-fixtures"))
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--json", default="", help="write JSON report to this path")
    args = ap.parse_args(argv)

    abilities = [a.strip() for a in args.ability.split(",") if a.strip()]
    selected = [c for c in CASES if not abilities or c[0] in abilities]
    if args.list:
        for ab, name, fn, heavy, xf in selected:
            print(f"{ab:7s} {name}" + (" [heavy]" if heavy else "") + (f" [xfail:{','.join(xf)}]" if xf else ""))
        print(f"total distinct cases: {len(selected)}")
        return 0

    requested = {e.strip() for e in args.engine.split(",") if e.strip()}
    engines, missing = discover_engines(requested)
    for name, hint in missing.items():
        print(f"MISSING engine {name}: not found. Build it: {hint}")
    if not engines:
        print("no engines available; nothing to run (see build hints above)")
        return 2

    runnable = [c for c in selected if not (args.quick and c[3])]
    need_huge = any(c[3] for c in runnable)
    ensure_fixtures(args.fixtures, need_huge)

    work_root = Path(args.work) if args.work else Path(tempfile.gettempdir()) / f"forgers-evals-work-{os.getpid()}"
    work_root.mkdir(parents=True, exist_ok=True)
    print(f"work root: {work_root}")
    print(f"engines: {', '.join(sorted(engines))}  cases: {len(runnable)} "
          f"(+{len(selected) - len(runnable)} heavy skipped)" if args.quick else
          f"engines: {', '.join(sorted(engines))}  cases: {len(runnable)}")

    results = []
    t_start = time.time()
    try:
        for engine in sorted(engines):
            cmd = engines[engine]
            for ability, name, fn, heavy, xfail in runnable:
                cdir = work_root / engine / f"{ability}-{name}"
                if cdir.exists():
                    shutil.rmtree(cdir, ignore_errors=True)
                t0 = time.time()
                status, detail = "pass", ""
                try:
                    fn(Ctx(engine, cmd, cdir, args.fixtures, name))
                except SkipCase as e:
                    status, detail = "skip", str(e)
                except AssertionError as e:
                    detail = str(e)
                    if engine in xfail:
                        status = "xfail"
                    else:
                        status = "fail"
                except Exception as e:  # harness-level: timeouts etc count as fail
                    detail = f"{type(e).__name__}: {e}"
                    status = "xfail" if engine in xfail else "fail"
                else:
                    if engine in xfail:
                        status, detail = "xpass", f"marked xfail ({xfail[engine]}) but PASSED -- remove the xfail if the fix is real"
                ms = round((time.time() - t0) * 1000)
                results.append({"engine": engine, "ability": ability, "case": name,
                                "status": status, "detail": detail[:2000], "ms": ms,
                                "xfail_reason": xfail.get(engine, "")})
                mark = {"pass": ".", "fail": "F", "skip": "s", "xfail": "x", "xpass": "X"}[status]
                print(f"{mark} {engine:7s} {ability:7s} {name}" + (f"  -- {detail[:180]}" if status in ("fail", "xpass") else ""), flush=True)
    finally:
        if not args.keep_work:
            shutil.rmtree(work_root, ignore_errors=True)

    elapsed = round(time.time() - t_start, 1)
    summary = {}
    for r in results:
        summary.setdefault((r["engine"], r["ability"]), {"pass": 0, "fail": 0, "skip": 0, "xfail": 0, "xpass": 0})
        summary[(r["engine"], r["ability"])][r["status"]] += 1

    print()
    abilities_all = sorted({c[0] for c in selected})
    header = "ability  " + "  ".join(f"{e:>18s}" for e in sorted(engines))
    print(header)
    print("-" * len(header))
    for ab in abilities_all:
        cells = []
        for e in sorted(engines):
            s = summary.get((e, ab), {"pass": 0, "fail": 0, "skip": 0, "xfail": 0, "xpass": 0})
            cells.append(f"{s['pass']}p {s['fail']}f {s['xfail']}x {s['skip']}s".rjust(18))
        print(f"{ab:9s}" + "  ".join(cells))
    totals = {k: sum(r["status"] == k for r in results) for k in ("pass", "fail", "skip", "xfail", "xpass")}
    print(f"TOTAL pass={totals['pass']} fail={totals['fail']} xfail={totals['xfail']} "
          f"xpass={totals['xpass']} skip={totals['skip']}  cases/engine-runs={len(results)}  elapsed={elapsed}s")

    bad = [r for r in results if r["status"] in ("fail", "xpass")]
    if bad:
        print(f"\n--- {len(bad)} failure(s) ---")
        for r in bad:
            print(f"{r['status'].upper()} {r['engine']} {r['ability']}/{r['case']}: {r['detail'][:300]}")

    if missing:
        print(f"\nmissing engines (skipped, not failed): {', '.join(sorted(missing))}")

    if args.json:
        report = {"elapsed_s": elapsed, "missing_engines": missing,
                  "summary": {f"{e}/{ab}": v for (e, ab), v in sorted(summary.items())},
                  "results": results}
        Path(args.json).write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(f"json report -> {args.json}")

    return 1 if (totals["fail"] or totals["xpass"]) else 0


if __name__ == "__main__":
    sys.exit(main())
