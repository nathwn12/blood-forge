#!/usr/bin/env python3
"""Deterministic fixture generator for the forgers evals.

Writes a fixture tree (default: %TEMP%/forgers-evals-fixtures, never inside
the repo) and freezes a small manifest of sha256+size per file next to this
script as manifest.json.  Every byte is derived from the seed below, so two
runs produce identical trees and an identical manifest.

Usage:
  python gen_fixtures.py                 # generate (incl. huge) + refresh manifest.json
  python gen_fixtures.py --out DIR       # generate into DIR, refresh manifest.json
  python gen_fixtures.py --no-huge       # skip the 200k-line file (manifest not refreshed)
  python gen_fixtures.py --check [--out DIR]   # verify tree matches manifest.json

Ground truth for what the fixtures must contain is SPEC.md (encoding tiers,
elision boundary, binary guard, glob tree, JSON/JSONC/TOML/.env shapes).
No engine output is ever baked in: content here is handwritten/seeded.
"""
import argparse
import hashlib
import json
import random
import sys
import tempfile
from pathlib import Path

SEED = 20261227
HUGE_LINES = 200_001  # last line carries the needle as well; >200k per task
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_MANIFEST = SCRIPT_DIR / "manifest.json"


def _seeded_lines(n, prefix="seeded"):
    rng = random.Random(SEED)
    return [f"{prefix} line {i:05d} value {rng.randrange(100000):05d}" for i in range(n)]


def _huge_bytes():
    # ~200k short lines, deterministic; line numbers are 1-based in content.
    out = []
    for i in range(1, HUGE_LINES + 1):
        if i == HUGE_LINES:
            out.append(f"line_{i:06d} filler HUGE_NEEDLE end")
        elif i % 50000 == 0:
            out.append(f"line_{i:06d} filler needle_{i} tail")
        else:
            out.append(f"line_{i:06d} filler text for benchmark row {i} padding {i * 7 % 997}")
    return ("\n".join(out) + "\n").encode("utf-8")


def build_fixtures(include_huge=True):
    """relpath (posix) -> bytes.  Pure and deterministic."""
    fx = {}
    def put(rel, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        fx[rel] = data

    put("text/lf.txt", "alpha one\nbeta two needle\ngamma three\ndelta four\n")
    put("text/crlf.txt", b"one old one\r\ntwo keep needle\r\nthree keep\r\n")
    put("text/no-trailing.txt", "one old\ntwo keep")
    put("text/no-trailing-crlf.txt", b"one old\r\ntwo keep")
    put("text/empty.txt", b"")
    put("text/one-line.txt", "only line needle\n")
    put("text/one-line-no-nl.txt", "only line needle")
    put("text/many-matches.txt", "needle line here\n" * 250)
    put("text/longlines.txt",
        "x" * 250 + " needle longline\n"
        + "short needle\n"
        + "y" * 200 + "\n"          # exactly 200 chars: no elision
        + "z" * 201 + "\n")         # 201 chars: elides by 1
    put("text/bom-utf8.txt", b"\xef\xbb\xbfhello bom needle\nsecond\n")
    put("text/bom-utf8-crlf.txt", b"\xef\xbb\xbfhello bom\r\nsecond needle\r\n")
    put("text/utf16le.txt", "hello u16 needle\nsecond line\n".encode("utf-16"))  # LE BOM
    put("text/utf16be.txt", b"\xfe\xff" + "hello u16be needle\nsecond line\n".encode("utf-16-be"))
    put("text/latin1.txt", b"caf\xe9 needle latin\xe9\nplain caf\xe9\n")
    put("text/binary.bin", b"\x00\x01needle binary\x00 more\n")
    put("text/binary-late.txt", b"a" * 9000 + b"\x00needle after 8k\n")  # NUL past first 8KB
    put("text/regex-rich.txt",
        "start alpha_42 end\n"
        "beta start\n"
        "ALPHA_7 and alpha_99\n"
        "foo bar foo\n"
        "aaa bbb aab\n"
        "key=value key2=value2\n")
    put("text/lines.txt", "".join(f"line{i}\n" for i in range(1, 11)))
    put("text/with spaces.txt", "spaced name needle\n")
    put("text/unicode-\u2603.txt", "snowman name needle \u2603\n")
    put("text/medium.txt", "\n".join(_seeded_lines(5000, "medium") +
                                      ["medium needle middle"]) + "\n")

    put("data/valid.json", '{\n  "a": 1,\n  "nested": {"b": "x", "flag": true},\n  "list": [1, 2]\n}\n')
    put("data/invalid.json", '{"a": 1,\n')
    put("data/jsonc.jsonc", '{\n  // a comment\n  "a": 1, /* inline */\n  "b": "x",\n}\n')
    put("data/settings.toml", 'a = 1 # top comment\nspaced   =   "keep"\n\n[sec]\nb = "x" # bee\nn = 42\n')
    put("data/app.env", 'export FOO=old # keepme\nBAR=keep\nSPACED=  value  \n')

    # Glob tree: hidden files, .git (always skipped), case, classes, spaces.
    put("tree/a.txt", "root a needle\n")
    put("tree/b.log", "root b\n")
    put("tree/file1.txt", "one\n")
    put("tree/file2.txt", "two\n")
    put("tree/fileA.txt", "cap a\n")
    put("tree/UPPER.TXT", "upper\n")
    put("tree/.hidden.txt", "hidden needle\n")
    put("tree/sub/c.txt", "sub c needle\n")
    put("tree/sub/d.md", "sub d\n")
    put("tree/sub/.hidden2.md", "hidden2\n")
    put("tree/sub/deep/e.txt", "deep e needle\n")
    put("tree/.git/ignored.txt", "git secret needle\n")
    put("tree/with spaces.txt", "tree spaced\n")
    put("tree/unicode-\u2603.txt", "tree snowman\n")

    if include_huge:
        fx["text/huge.txt"] = _huge_bytes()
    return fx


def manifest_for(fx):
    files = {}
    for rel in sorted(fx):
        data = fx[rel]
        files[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    return {"version": 1, "seed": SEED, "huge_lines": HUGE_LINES, "files": files}


def write_tree(fx, out):
    out = Path(out)
    for rel in sorted(fx):
        p = out.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(fx[rel])
    return out


def load_manifest(path=DEFAULT_MANIFEST):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def check_tree(out, manifest):
    """Return list of problems (empty == clean)."""
    out = Path(out)
    problems = []
    expected = manifest["files"]
    for rel in sorted(expected):
        p = out.joinpath(*rel.split("/"))
        if not p.is_file():
            problems.append(f"missing {rel}")
            continue
        data = p.read_bytes()
        want = expected[rel]
        got_sha = hashlib.sha256(data).hexdigest()
        if got_sha != want["sha256"] or len(data) != want["bytes"]:
            problems.append(f"mismatch {rel} sha256={got_sha[:12]} bytes={len(data)} want {want['sha256'][:12]}/{want['bytes']}")
    for p in sorted(out.rglob("*")):
        if p.is_file():
            rel = p.relative_to(out).as_posix()
            if rel not in expected:
                problems.append(f"extra {rel}")
    return problems


def generate(out, include_huge=True, manifest_path=DEFAULT_MANIFEST, refresh_manifest=True):
    fx = build_fixtures(include_huge=include_huge)
    write_tree(fx, out)
    if refresh_manifest:
        man = manifest_for(fx)
        Path(manifest_path).write_text(json.dumps(man, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return man
    return manifest_for(fx)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Deterministic forgers-evals fixture generator")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "forgers-evals-fixtures"),
                    help="fixture tree target (default: %%TEMP%%/forgers-evals-fixtures)")
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--no-huge", action="store_true", help="skip text/huge.txt (manifest not refreshed)")
    ap.add_argument("--check", action="store_true", help="verify --out matches the manifest; write nothing")
    args = ap.parse_args(argv)

    if args.check:
        man = load_manifest(args.manifest)
        problems = check_tree(args.out, man)
        if problems:
            for pr in problems[:50]:
                print(f"CHECK FAIL {pr}")
            print(f"check: {len(problems)} problem(s)")
            return 1
        print(f"check: OK ({len(man['files'])} files match {args.manifest})")
        return 0

    man = generate(args.out, include_huge=not args.no_huge,
                   manifest_path=args.manifest, refresh_manifest=not args.no_huge)
    n = len(man["files"])
    total = sum(v["bytes"] for v in man["files"].values())
    print(f"generated {n} fixtures ({total} bytes) -> {args.out}")
    print(f"manifest -> {args.manifest}" + (" (refreshed)" if not args.no_huge else " (NOT refreshed: --no-huge)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
