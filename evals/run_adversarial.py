#!/usr/bin/env python3
"""Damaged-corpus + adversarial-guard + concurrency evals (Wave 2, T4).

Every expectation traces to SPEC.md (encoding tiers v2, guards, batch
atomicity, symlink/hardlink rules v3/v4, per-target locking v7) and was
calibrated against probed engine behavior on 2026-12-29.  Refusal cases
assert byte-identity via sha256 before == after, quoted in the output.

Usage:
  python run_adversarial.py                 # all 4 engines, all sections
  python run_adversarial.py --quick         # rust+python only (documented)
  python run_adversarial.py --engines rust  # subset
  python run_adversarial.py --section damaged

Boundary note (batch paths): SPEC defines no sandbox for batch paths --
absolute paths are the primary mode and '../' resolves verbatim against
cwd (probed identically on all four engines).  Case
guards/batch_paths_verbatim encodes that SPEC reading; case
guards/batch_atomic_across_boundary proves the SPEC atomicity guarantee
across the tree boundary (mixed valid+invalid batch writes nothing).
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import oracle as O  # noqa: E402
from run_differential import ENGINES, engine_available  # noqa: E402


class CaseFail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise CaseFail(msg)


def sha12(data):
    return hashlib.sha256(data).hexdigest()[:12]


class Ctx:
    def __init__(self, engine, root):
        self.engine = engine
        self.root = root

    def run(self, tool, args, inp=None, cwd=None):
        argv = list(ENGINES[self.engine][tool]) + list(args)
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              input=inp, cwd=cwd, timeout=180)
        return proc.returncode, proc.stdout, proc.stderr

    def wf(self, rel, data):
        dest = self.root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return dest

    def rb(self, rel):
        return (self.root / rel).read_bytes()

    def sha(self, rel):
        return sha12(self.rb(rel))

    def expect_unchanged(self, rel, before_sha, what):
        after = self.sha(rel)
        check(after == before_sha and self.rb(rel) == before_sha_bytes[rel],
              '%s: file changed on refusal (sha %s -> %s)'
              % (what, before_sha, after))


before_sha_bytes = {}
CASES = []


def case(section, name):
    def deco(fn):
        CASES.append((section, name, fn))
        return fn
    return deco


def fresh(ctx, rel, data):
    dest = ctx.wf(rel, data)
    before_sha_bytes[rel] = data
    return dest


# ------------------------------------------------------------- damaged
@case('damaged', 'trunc_utf16_refuses')
def _(ctx):
    data = b'\xff\xfe' + 'ab'.encode('utf-16-le') + b'\x41'
    p = fresh(ctx, 'trunc.txt', data)
    rc, out, err = ctx.run('read', ['read', str(p)])
    check(rc == 2, 'truncated utf16 read rc=%d err=%s' % (rc, err[:120]))
    rc, out, err = ctx.run('read', ['check', str(p)])
    check(rc == 1 and 'bom=true' in out and 'json=-' in out,
          'trunc check rc=%d out=%s' % (rc, out[:160]))
    rc, out, err = ctx.run('write', ['replace', str(p), 'ab', 'AB', '--no-backup'])
    check(rc == 2, 'trunc replace rc=%d' % rc)
    ctx.expect_unchanged('trunc.txt', sha12(data), 'trunc_utf16')


@case('damaged', 'bom_only_utf8')
def _(ctx):
    p = fresh(ctx, 'bom.txt', b'\xef\xbb\xbf')
    rc, out, err = ctx.run('read', ['read', str(p)])
    check(rc == 0 and out == '', 'bom-only read rc=%d out=%r' % (rc, out[:60]))
    rc, out, err = ctx.run('read', ['check', str(p)])
    check(rc == 1 and 'bom=true' in out, 'bom-only check rc=%d out=%s' % (rc, out[:160]))


@case('damaged', 'bom_only_utf16le')
def _(ctx):
    p = fresh(ctx, 'bom16.txt', b'\xff\xfe')
    rc, out, err = ctx.run('read', ['read', str(p)])
    check(rc == 0 and out == '', 'utf16 bom-only read rc=%d out=%r' % (rc, out[:60]))
    rc, out, err = ctx.run('read', ['check', str(p)])
    check(rc == 1 and 'bom=true' in out, 'utf16 bom-only check rc=%d' % rc)


@case('damaged', 'nul_at_8191_refuses')
def _(ctx):
    data = bytearray(b'a' * 9000)
    data[8191] = 0
    data = bytes(data)
    p = fresh(ctx, 'nul8191.txt', data)
    rc, out, err = ctx.run('read', ['read', str(p), '--head=1'])
    check(rc == 2, 'NUL@8191 read rc=%d (last byte of first 8KB = binary)' % rc)
    rc, out, err = ctx.run('write', ['replace', str(p), 'aaa', 'AAA',
                                     '--count=any', '--no-backup'])
    check(rc == 2, 'NUL@8191 replace rc=%d' % rc)
    ctx.expect_unchanged('nul8191.txt', sha12(data), 'nul8191')


@case('damaged', 'nul_at_8192_passes')
def _(ctx):
    data = bytearray(b'a' * 9000)
    data[8192] = 0
    data = bytes(data)
    p = fresh(ctx, 'nul8192.txt', data)
    rc, out, err = ctx.run('read', ['read', str(p), '--head=1'])
    expect = O.elide('a' * 9000) + '\n'
    check(rc == 0 and out == expect,
          'NUL@8192 read rc=%d outlen=%d expectlen=%d' % (rc, len(out), len(expect)))
    rc, out, err = ctx.run('write', ['replace', str(p), 'aaa', 'AAA',
                                     '--count=any', '--no-backup'])
    check(rc == 0 and self_bytes(ctx, 'nul8192.txt')[:3] == b'AAA',
          'NUL@8192 replace rc=%d' % rc)


def self_bytes(ctx, rel):
    return ctx.rb(rel)


@case('damaged', 'nul_at_8193_passes')
def _(ctx):
    data = bytearray(b'a' * 9000)
    data[8193] = 0
    p = fresh(ctx, 'nul8193.txt', bytes(data))
    rc, out, err = ctx.run('read', ['read', str(p), '--head=1'])
    check(rc == 0, 'NUL@8193 read rc=%d (outside first 8KB)' % rc)


@case('damaged', 'latin1_read_replace_check')
def _(ctx):
    p = fresh(ctx, 'caf.txt', b'caf\xe9\n')
    rc, out, err = ctx.run('read', ['check', str(p)])
    check(rc == 0 and 'json=-' in out, 'latin1 check rc=%d out=%s' % (rc, out[:160]))
    rc, out, err = ctx.run('read', ['read', str(p)])
    check(rc == 0 and out.strip() == 'caf\u00e9', 'latin1 read rc=%d out=%r' % (rc, out[:60]))
    rc, out, err = ctx.run('write', ['replace', str(p), 'caf', 'CAF', '--no-backup'])
    check(rc == 0 and ctx.rb('caf.txt') == b'CAF\xe9\n',
          'latin1 replace rc=%d bytes=%r' % (rc, ctx.rb('caf.txt')))


@case('damaged', 'latin1_invalid_utf8_mix')
def _(ctx):
    p = fresh(ctx, 'mix.txt', b'caf\xe9 \xff\xfe\n')
    rc, out, err = ctx.run('read', ['read', str(p)])
    check(rc == 0 and out.strip() == 'caf\u00e9 \u00ff\u00fe',
          'mix read rc=%d out=%r' % (rc, out[:80]))
    rc, out, err = ctx.run('read', ['check', str(p)])
    check(rc == 0 and 'json=-' in out, 'mix check rc=%d' % rc)


@case('damaged', 'binary_nul_early_refuses')
def _(ctx):
    data = b'caf\xe9\x00x\n'
    p = fresh(ctx, 'binmix.txt', data)
    rc, out, err = ctx.run('read', ['read', str(p)])
    check(rc == 2, 'NUL+latin1 read must refuse as binary, rc=%d' % rc)
    ctx.expect_unchanged('binmix.txt', sha12(data), 'binary_nul_early')


@case('damaged', 'json_unclosed_refuses')
def _(ctx):
    data = b'{"a": 1\n'
    p = fresh(ctx, 'u.json', data)
    rc, out, err = ctx.run('write', ['json-set', str(p), 'a', '2', '--no-backup'])
    check(rc == 2, 'unclosed json set rc=%d err=%s' % (rc, err[:120]))
    rc, out, err = ctx.run('read', ['check', str(p)])
    check(rc == 1 and 'json=INVALID' in out, 'unclosed check rc=%d out=%s' % (rc, out[:160]))
    ctx.expect_unchanged('u.json', sha12(data), 'json_unclosed')


@case('damaged', 'json_trailing_comma_existing_ok')
def _(ctx):
    p = fresh(ctx, 'tc.json', b'{"a":1,}\n')
    rc, out, err = ctx.run('write', ['json-set', str(p), 'a', '2', '--no-backup'])
    check(rc == 0 and ctx.rb('tc.json') == b'{"a":2,}\n',
          'trailing-comma existing rc=%d bytes=%r (SPEC v4 JSONC surgical)'
          % (rc, ctx.rb('tc.json')))


@case('damaged', 'json_trailing_comma_newkey_refuses')
def _(ctx):
    data = b'{"a":1,}\n'
    p = fresh(ctx, 'tc2.json', data)
    rc, out, err = ctx.run('write', ['json-set', str(p), 'b', '2', '--no-backup'])
    check(rc == 2, 'JSONC create must refuse rc2, got rc=%d' % rc)
    ctx.expect_unchanged('tc2.json', sha12(data), 'json_trailing_newkey')


@case('damaged', 'json_array_root_refuses')
def _(ctx):
    data = b'[1, 2]\n'
    p = fresh(ctx, 'arr.json', data)
    for key in ('a.b', '0'):
        rc, out, err = ctx.run('write', ['json-set', str(p), key, '9', '--no-backup'])
        check(rc == 2, 'array-root set %s rc=%d' % (key, rc))
    ctx.expect_unchanged('arr.json', sha12(data), 'json_array_root')


@case('damaged', 'json_empty_invalid')
def _(ctx):
    p = fresh(ctx, 'empty.json', b'')
    rc, out, err = ctx.run('read', ['check', str(p)])
    check(rc == 1 and 'json=INVALID' in out,
          'empty .json check rc=%d out=%s' % (rc, out[:160]))
    rc, out, err = ctx.run('write', ['json-set', str(p), 'a', '1', '--no-backup'])
    check(rc == 2, 'empty .json set rc=%d' % rc)
    check(ctx.rb('empty.json') == b'', 'empty .json changed on refusal')


@case('damaged', 'toml_unclosed_section_span_ok')
def _(ctx):
    p = fresh(ctx, 'bad.toml', b'[unclosed\nk = 1\n')
    rc, out, err = ctx.run('write', ['toml-set', str(p), 'k', '2', '--no-backup'])
    check(rc == 0 and ctx.rb('bad.toml') == b'[unclosed\nk = 2\n',
          'toml malformed header rc=%d bytes=%r (text-tier surgical span, SPEC 2b)'
          % (rc, ctx.rb('bad.toml')))


@case('damaged', 'toml_empty_value_badline_ok')
def _(ctx):
    p = fresh(ctx, 't1.toml', b'k = \n')
    rc, out, err = ctx.run('write', ['toml-set', str(p), 'k', '2', '--no-backup'])
    check(rc == 0 and ctx.rb('t1.toml') == b'k = 2\n',
          'toml empty-value rc=%d bytes=%r' % (rc, ctx.rb('t1.toml')))
    p2 = fresh(ctx, 't2.toml', b'k = 1\nbad line here\n')
    rc, out, err = ctx.run('write', ['toml-set', str(p2), 'k', '2', '--no-backup'])
    check(rc == 0 and ctx.rb('t2.toml') == b'k = 2\nbad line here\n',
          'toml badline rc=%d bytes=%r' % (rc, ctx.rb('t2.toml')))


@case('damaged', 'env_malformed_lines_preserved')
def _(ctx):
    p = fresh(ctx, 'm.env', b'JUSTTEXT\nK=old\n')
    rc, out, err = ctx.run('write', ['env-set', str(p), 'K', 'new', '--no-backup'])
    check(rc == 0 and ctx.rb('m.env') == b'JUSTTEXT\nK=new\n',
          'env malformed rc=%d bytes=%r' % (rc, ctx.rb('m.env')))
    rc, out, err = ctx.run('write', ['env-set', str(p), 'NEW', 'v', '--no-backup'])
    check(rc == 0 and ctx.rb('m.env') == b'JUSTTEXT\nK=new\nNEW=v\n',
          'env append rc=%d bytes=%r' % (rc, ctx.rb('m.env')))


@case('damaged', 'env_newline_value_refuses')
def _(ctx):
    data = b'K=old\n'
    p = fresh(ctx, 'nl.env', data)
    rc, out, err = ctx.run('write', ['env-set', str(p), 'K', 'a\nb', '--no-backup'])
    check(rc == 2, 'env newline value rc=%d (SPEC v4)' % rc)
    ctx.expect_unchanged('nl.env', sha12(data), 'env_newline_value')


@case('damaged', 'nonl_replace_and_append')
def _(ctx):
    p = fresh(ctx, 'nonl.txt', b'one\ntwo')
    rc, out, err = ctx.run('write', ['replace', str(p), 'two', 'TWO', '--no-backup'])
    check(rc == 0 and ctx.rb('nonl.txt') == b'one\nTWO',
          'nonl replace rc=%d bytes=%r' % (rc, ctx.rb('nonl.txt')))
    rc, out, err = ctx.run('write', ['append', str(p), '--text', '!', '--no-backup'])
    check(rc == 0 and ctx.rb('nonl.txt') == b'one\nTWO!',
          'nonl append rc=%d bytes=%r (verbatim concat)' % (rc, ctx.rb('nonl.txt')))


@case('damaged', 'nonl_jsonset_existing_and_newkey')
def _(ctx):
    p = fresh(ctx, 'nonl.json', b'{"a": 1}')
    rc, out, err = ctx.run('write', ['json-set', str(p), 'a', '2', '--no-backup'])
    check(rc == 0 and ctx.rb('nonl.json') == b'{"a": 2}',
          'nonl surgical must preserve absence rc=%d bytes=%r' % (rc, ctx.rb('nonl.json')))
    rc, out, err = ctx.run('write', ['json-set', str(p), 'b', '2', '--no-backup'])
    check(rc == 0 and ctx.rb('nonl.json') == b'{\n  "a": 2,\n  "b": 2\n}\n',
          'nonl newkey reformat rc=%d bytes=%r' % (rc, ctx.rb('nonl.json')))


@case('damaged', 'nonl_batch_diff_marker')
def _(ctx):
    data = b'one\ntwo'
    p = fresh(ctx, 'nonl2.txt', data)
    payload = {'mode': 'sequential', 'dry_run': True, 'ops': [
        {'op': 'replace', 'path': str(p), 'old': 'two', 'new': 'TWO', 'count': '1'}]}
    rc, out, err = ctx.run('write', ['batch', '--ops', '-'], inp=json.dumps(payload))
    check(rc == 0 and 'No newline at end of file' in out,
          'dry diff marker missing rc=%d out=%r' % (rc, out[:200]))
    ctx.expect_unchanged('nonl2.txt', sha12(data), 'nonl_batch_dry')


@case('damaged', 'utf16_roundtrip_preserves_bom')
def _(ctx):
    data = b'\xff\xfe' + 'alpha\nbeta\n'.encode('utf-16-le')
    p = fresh(ctx, 'u16.txt', data)
    rc, out, err = ctx.run('write', ['replace', str(p), 'alpha', 'ALPHA', '--no-backup'])
    expect = b'\xff\xfe' + 'ALPHA\nbeta\n'.encode('utf-16-le')
    check(rc == 0 and ctx.rb('u16.txt') == expect,
          'utf16 roundtrip rc=%d bytes=%r' % (rc, ctx.rb('u16.txt')[:40]))
    rc, out, err = ctx.run('read', ['read', str(p)])
    check(rc == 0 and out == 'ALPHA\nbeta\n', 'utf16 read rc=%d out=%r' % (rc, out[:60]))
# --------------------------------------------------------------- guards
@case('guards', 'count_guard_exact_mismatch')
def _(ctx):
    data = b'alpha alpha\n'
    p = fresh(ctx, 'cnt.txt', data)
    rc, out, err = ctx.run('write', ['replace', str(p), 'alpha', 'A', '--no-backup'])
    check(rc == 2, 'count exact mismatch rc=%d sha=%s' % (rc, ctx.sha('cnt.txt')))
    ctx.expect_unchanged('cnt.txt', sha12(data), 'count_exact')


@case('guards', 'count_guard_ge_mismatch')
def _(ctx):
    data = b'alpha alpha\n'
    p = fresh(ctx, 'cntge.txt', data)
    rc, out, err = ctx.run('write', ['replace', str(p), 'alpha', 'A',
                                     '--count=>=3', '--no-backup'])
    check(rc == 2, 'count >=3 mismatch rc=%d sha=%s' % (rc, ctx.sha('cntge.txt')))
    ctx.expect_unchanged('cntge.txt', sha12(data), 'count_ge')


@case('guards', 'hash_guard_mismatch')
def _(ctx):
    data = b'alpha\n'
    p = fresh(ctx, 'hsh.txt', data)
    rc, out, err = ctx.run('write', ['replace', str(p), 'alpha', 'A',
                                     '--hash=deadbeef', '--no-backup'])
    check(rc == 2, 'hash mismatch rc=%d sha=%s' % (rc, ctx.sha('hsh.txt')))
    ctx.expect_unchanged('hsh.txt', sha12(data), 'hash_mismatch')


@case('guards', 'hash_guard_prefix_ok')
def _(ctx):
    p = fresh(ctx, 'hshok.txt', b'alpha\n')
    prefix = hashlib.sha256(b'alpha\n').hexdigest()[:8]
    rc, out, err = ctx.run('write', ['replace', str(p), 'alpha', 'A',
                                     '--hash=' + prefix, '--no-backup'])
    check(rc == 0 and ctx.rb('hshok.txt') == b'A\n',
          'hash prefix ok rc=%d bytes=%r' % (rc, ctx.rb('hshok.txt')))


@case('guards', 'binary_grep_skips_silently')
def _(ctx):
    p = fresh(ctx, 'bingrep.bin', b'ab\x00cd ab\n')
    rc, out, err = ctx.run('regex', ['grep', 'ab', str(p)])
    check(rc == 1 and out == '',
          'binary grep must skip (rc1, empty stdout) rc=%d out=%r' % (rc, out[:80]))


@case('guards', 'rename_onto_existing_refuses')
def _(ctx):
    x = fresh(ctx, 'rx.txt', b'x\n')
    y = fresh(ctx, 'ry.txt', b'y\n')
    rc, out, err = ctx.run('write', ['rename', str(x), str(y)])
    check(rc == 2, 'rename onto existing rc=%d sha_x=%s sha_y=%s'
          % (rc, ctx.sha('rx.txt'), ctx.sha('ry.txt')))
    ctx.expect_unchanged('rx.txt', sha12(b'x\n'), 'rename_src')
    ctx.expect_unchanged('ry.txt', sha12(b'y\n'), 'rename_dst')


@case('guards', 'batch_atomic_across_boundary')
def _(ctx):
    tree = ctx.root / 'tree'
    tree.mkdir(parents=True, exist_ok=True)
    inside = tree / 'in.txt'
    inside.write_bytes(b'alpha\n')
    outside = ctx.root / 'escape.txt'
    outside.write_bytes(b'ORIGINAL\n')
    before_in, before_out = sha12(inside.read_bytes()), sha12(outside.read_bytes())
    payload = {'mode': 'sequential', 'dry_run': False, 'ops': [
        {'op': 'replace', 'path': str(inside), 'old': 'alpha', 'new': 'ALPHA',
         'count': '1', 'backup': False},
        {'op': 'replace', 'path': '../escape.txt', 'old': 'ORIGINAL',
         'new': 'PWNED', 'count': '5', 'backup': False}]}
    rc, out, err = ctx.run('write', ['batch', '--ops', '-'],
                           inp=json.dumps(payload), cwd=str(tree))
    check(rc != 0, 'mixed batch must refuse, rc=%d' % rc)
    check(sha12(inside.read_bytes()) == before_in,
          'inside changed (sha %s -> %s); inside must be untouched (%s)'
          % (before_in, sha12(inside.read_bytes()), before_in))
    check(sha12(outside.read_bytes()) == before_out,
          'outside changed (sha %s -> %s); outside must be untouched (%s)'
          % (before_out, sha12(outside.read_bytes()), before_out))


@case('guards', 'batch_paths_verbatim')
def _(ctx):
    tree = ctx.root / 'tree'
    tree.mkdir(parents=True, exist_ok=True)
    outside = ctx.root / 'escape.txt'
    outside.write_bytes(b'ORIGINAL\n')
    payload = {'mode': 'sequential', 'dry_run': False, 'ops': [
        {'op': 'replace', 'path': '../escape.txt', 'old': 'ORIGINAL',
         'new': 'PWNED', 'count': '1', 'backup': False}]}
    rc, out, err = ctx.run('write', ['batch', '--ops', '-'],
                           inp=json.dumps(payload), cwd=str(tree))
    check(rc == 0 and outside.read_bytes() == b'PWNED\n',
          'SPEC has no batch path sandbox: ../ must resolve verbatim '
          'rc=%d outside=%r sha=%s' % (rc, outside.read_bytes(), sha12(outside.read_bytes())))
    payload2 = {'mode': 'sequential', 'dry_run': False, 'ops': [
        {'op': 'write', 'path': str(outside), 'text': 'ABS'}]}
    rc, out, err = ctx.run('write', ['batch', '--ops', '-'],
                           inp=json.dumps(payload2), cwd=str(tree))
    check(rc == 0 and outside.read_bytes() == b'ABS',
          'absolute batch path rc=%d outside=%r' % (rc, outside.read_bytes()))


@case('guards', 'batch_atomic_mixed_invalid')
def _(ctx):
    data = b'alpha\n'
    p = fresh(ctx, 'bam.txt', data)
    q = fresh(ctx, 'bam2.txt', b'one one\n')
    payload = {'mode': 'sequential', 'dry_run': False, 'ops': [
        {'op': 'replace', 'path': str(p), 'old': 'alpha', 'new': 'ALPHA',
         'count': '1', 'backup': False},
        {'op': 'replace', 'path': str(q), 'old': 'one', 'new': 'ONE',
         'count': '1', 'backup': False}]}
    rc, out, err = ctx.run('write', ['batch', '--ops', '-'], inp=json.dumps(payload))
    check(rc != 0, 'count-failing batch rc=%d' % rc)
    ctx.expect_unchanged('bam.txt', sha12(data), 'batch_atomic_first')
    ctx.expect_unchanged('bam2.txt', sha12(b'one one\n'), 'batch_atomic_second')


# ---------------------------------------------------------------- links
@case('links', 'symlink_target_edited_link_preserved')
def _(ctx):
    tgt = fresh(ctx, 'target.txt', b'alpha\n')
    link = ctx.root / 'link.txt'
    try:
        os.symlink(tgt, link)
    except OSError as exc:
        raise CaseFail('symlink unavailable: %s' % exc)
    rc, out, err = ctx.run('write', ['replace', str(link), 'alpha', 'ALPHA',
                                     '--no-backup'])
    check(rc == 0 and ctx.rb('target.txt') == b'ALPHA\n',
          'symlink replace rc=%d target=%r' % (rc, ctx.rb('target.txt')))
    check(link.is_symlink() and os.path.realpath(link) == os.path.realpath(tgt),
          'link not preserved (symlink=%s readlink=%r)' % (link.is_symlink(), os.readlink(link)))
    check(not (ctx.root / 'link.txt.pre-edit.bak').exists(),
          '--no-backup left a backup beside the link')


@case('links', 'symlink_backup_beside_target')
def _(ctx):
    tgt = fresh(ctx, 'target.txt', b'alpha\n')
    link = ctx.root / 'link.txt'
    try:
        os.symlink(tgt, link)
    except OSError as exc:
        raise CaseFail('symlink unavailable: %s' % exc)
    rc, out, err = ctx.run('write', ['replace', str(link), 'alpha', 'ALPHA'])
    check(rc == 0, 'symlink replace (backup on) rc=%d' % rc)
    check(link.is_symlink(), 'link replaced by regular file')
    bak = ctx.root / 'target.txt.pre-edit.bak'
    check(bak.exists() and bak.read_bytes() == b'alpha\n',
          'backup must land beside the target with old bytes; files=%s'
          % sorted(x.name for x in ctx.root.iterdir()))
    check(not (ctx.root / 'link.txt.pre-edit.bak').exists(),
          'backup wrongly landed beside the link')


@case('links', 'symlink_dangling_refuses')
def _(ctx):
    dang = ctx.root / 'dang.txt'
    missing = ctx.root / 'missing.txt'
    try:
        os.symlink(missing, dang)
    except OSError as exc:
        raise CaseFail('symlink unavailable: %s' % exc)
    rc, out, err = ctx.run('write', ['replace', str(dang), 'a', 'b', '--no-backup'])
    check(rc == 2, 'dangling symlink replace rc=%d' % rc)
    check(dang.is_symlink() and not missing.exists(),
          'dangling link changed or target created')


@case('links', 'hardlink_inplace_nlink_preserved')
def _(ctx):
    h1 = fresh(ctx, 'h1.txt', b'alpha\n')
    h2 = ctx.root / 'h2.txt'
    try:
        os.link(h1, h2)
    except OSError as exc:
        raise CaseFail('hardlink unavailable: %s' % exc)
    rc, out, err = ctx.run('write', ['replace', str(h1), 'alpha', 'ALPHA',
                                     '--no-backup'])
    check(rc == 0 and ctx.rb('h2.txt') == b'ALPHA\n',
          'hardlink replace rc=%d h2=%r (in-place write, SPEC v4)' % (rc, ctx.rb('h2.txt')))
    s1, s2 = os.stat(h1), os.stat(h2)
    check(s1.st_nlink == 2 and s2.st_nlink == 2 and s1.st_ino == s2.st_ino,
          'nlink/inode changed: nlink=%s/%s ino=%s/%s'
          % (s1.st_nlink, s2.st_nlink, s1.st_ino, s2.st_ino))


# ---------------------------------------------------------- concurrency
def _spawn(ctx, args):
    argv = list(ENGINES[ctx.engine]['write']) + list(args)
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=180)
    return proc.returncode, proc.stderr.strip()[:160]


@case('concurrency', 'disjoint_parallel_all_land')
def _(ctx):
    files = []
    for i in range(4):
        p = fresh(ctx, 'd%d.txt' % i, b'alpha %d\n' % i)
        files.append(p)
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        futs = [ex.submit(_spawn, ctx,
                          ['replace', str(p), 'alpha', 'A%d' % i, '--no-backup'])
                for i, p in enumerate(files)]
        results = [f.result() for f in futs]
    check(all(rc == 0 for rc, _e in results),
          'disjoint parallel rcs=%s' % (results,))
    for i in range(4):
        check(ctx.rb('d%d.txt' % i) == b'A%d %d\n' % (i, i),
              'disjoint file %d bytes=%r' % (i, ctx.rb('d%d.txt' % i)))


@case('concurrency', 'samefile_disjoint_serialize')
def _(ctx):
    p = fresh(ctx, 'same.txt', b'alpha one\nbeta two\n')
    with concurrent.futures.ThreadPoolExecutor(2) as ex:
        futs = [ex.submit(_spawn, ctx, ['replace', str(p), 'alpha', 'ALPHA', '--no-backup']),
                ex.submit(_spawn, ctx, ['replace', str(p), 'beta', 'BETA', '--no-backup'])]
        results = [f.result() for f in futs]
    check(all(rc == 0 for rc, _e in results),
          'same-file parallel rcs=%s (SPEC v7 serialize)' % (results,))
    check(ctx.rb('same.txt') == b'ALPHA one\nBETA two\n',
          'same-file final bytes=%r sha=%s' % (ctx.rb('same.txt'), ctx.sha('same.txt')))


@case('concurrency', 'stale_hash_guard_rc2')
def _(ctx):
    p = fresh(ctx, 'stale.txt', b'alpha beta\n')
    h0 = hashlib.sha256(ctx.rb('stale.txt')).hexdigest()
    rc, err = _spawn(ctx, ['replace', str(p), 'alpha', 'ALPHA', '--no-backup'])
    check(rc == 0, 'first edit rc=%d' % rc)
    after_a = ctx.sha('stale.txt')
    rc, err = _spawn(ctx, ['replace', str(p), 'beta', 'BETA',
                           '--hash=' + h0[:12], '--no-backup'])
    check(rc == 2, 'stale --expect-hash must fail rc2 (SPEC v7), got rc=%d sha=%s'
          % (rc, ctx.sha('stale.txt')))
    check(ctx.sha('stale.txt') == after_a,
          'stale-guard file changed: %s -> %s (after-A sha %s)'
          % (after_a, ctx.sha('stale.txt'), after_a))


# ----------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--quick', action='store_true',
                    help='rust+python only (all sections still run)')
    ap.add_argument('--engines', default='rust,go,blood,python')
    ap.add_argument('--section', default=None,
                    help='damaged|guards|links|concurrency')
    args = ap.parse_args()
    requested = ['rust', 'python'] if args.quick else \
        [e.strip() for e in args.engines.split(',') if e.strip()]
    engines = []
    for eng in requested:
        if eng not in ENGINES:
            print('unknown engine %r' % eng)
            return 2
        if engine_available(eng):
            engines.append(eng)
        else:
            print('SKIP engine %s: binaries missing' % eng)
    cases = [(s, n, f) for s, n, f in CASES
             if args.section is None or s == args.section]
    print('engines=%s cases=%d per engine' % (','.join(engines), len(cases)))
    total_pass = total_fail = 0
    for eng in engines:
        for section, name, fn in cases:
            with tempfile.TemporaryDirectory(prefix='forgers-adv-') as td:
                ctx = Ctx(eng, Path(td))
                try:
                    fn(ctx)
                    print('PASS %s %s/%s' % (eng, section, name))
                    total_pass += 1
                except CaseFail as exc:
                    print('FAIL %s %s/%s: %s' % (eng, section, name, exc))
                    total_fail += 1
                except Exception as exc:
                    print('FAIL %s %s/%s: harness error %r' % (eng, section, name, exc))
                    total_fail += 1
    print('TOTAL pass=%d fail=%d' % (total_pass, total_fail))
    return 1 if total_fail else 0


if __name__ == '__main__':
    sys.exit(main())