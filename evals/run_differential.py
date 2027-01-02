#!/usr/bin/env python3
"""Seeded differential runner (Wave 2, ticket T4).

One seeded op sequence is generated against an independent SPEC oracle
(evals/oracle.py; plain hashlib/json/string ops, never an engine) and then
replayed verbatim on every engine's scratch tree.  After each op the
engine tree (relpath -> sha256) must equal the oracle model tree, the exit
code must equal the oracle expectation, and read-only ops must reproduce
the oracle stdout exactly (tree-root path normalized away).

Usage:
  python run_differential.py                 # full: 240 ops x all engines
  python run_differential.py --quick         # 60 ops x all engines
  python run_differential.py --engines rust,python
  python run_differential.py --seed 20261229  # printed; fixed default
  python run_differential.py --parity         # regenerate parity-matrix.md
                                              # from the four per-home suites

Seeded/deterministic: same seed -> same sequence, same digests, every run.
'Insert' has no SPEC command; the generator expresses it as a literal
replace of an anchor line (recorded kind 'insert', ability write).
Divergences are never xfailed or bent to match: oracle bugs are fixed in
oracle.py, engine bugs are reported as FINDINGs (tracked in `evals/parity-matrix.md` and `docs/reports/BENCHMARKS.md`).
"""
import argparse
import hashlib
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO = SCRIPT_DIR.parent
sys.path.insert(0, str(SCRIPT_DIR))
import oracle as O  # noqa: E402

DEFAULT_SEED = 20261229
FULL_OPS = 240
QUICK_OPS = 60

ENGINES = {
    'rust': {
        'read': [str(REPO / 'rust/dist/editrs-read.exe')],
        'write': [str(REPO / 'rust/dist/editrs-write.exe')],
        'regex': [str(REPO / 'rust/dist/editrs-regex.exe')],
        'glob': [str(REPO / 'rust/dist/editrs-glob.exe')],
    },
    'go': {
        'read': [str(REPO / 'go/dist/edit-read.exe')],
        'write': [str(REPO / 'go/dist/edit-write.exe')],
        'regex': [str(REPO / 'go/dist/edit-regex.exe')],
        'glob': [str(REPO / 'go/dist/edit-glob.exe')],
    },
    'blood': {
        'read': [str(REPO / 'blood/dist/blood-forge-read.exe')],
        'write': [str(REPO / 'blood/dist/blood-forge-write.exe')],
        'regex': [str(REPO / 'blood/dist/blood-forge-regex.exe')],
        'glob': [str(REPO / 'blood/dist/blood-forge-glob.exe')],
    },
    'python': {
        'read': [sys.executable, str(REPO / 'python/edit-read.py')],
        'write': [sys.executable, str(REPO / 'python/edit-write.py')],
        'regex': [sys.executable, str(REPO / 'python/edit-regex.py')],
        'glob': [sys.executable, str(REPO / 'python/edit-glob.py')],
    },
}


def engine_available(eng):
    return all(Path(argv[-1]).exists() for argv in ENGINES[eng].values())


SEED_TREE = {
    'a.txt': b'alpha one\nbeta two\ngamma three\n',
    'b.txt': b'one two one\ntwo one\n',
    'crlf.txt': b'one\r\ntwo\r\n',
    'notes.md': b'# Title\nbody alpha\nbody beta\n',
    'j.json': b'{"a": 1, "b": {"c": 2}, "name": "x"}\n',
    'pretty.json': b'{\n  "host": "localhost",\n  "port": 8080\n}\n',
    's.toml': b'[server]\nhost = "localhost"\nport = 8080 # keep\n[paths]\nroot = "/srv"\n',
    'a.env': b'export FOO=old # keepme\nBAR=keep\nSPACED=  value  \n',
    'data/x.txt': b'data alpha\nsecond line\n',
    'data/y.json': b'{"k": true}\n',
}


def tree_digest(tree):
    h = hashlib.sha256()
    for rel in sorted(tree):
        h.update(rel.encode('utf-8'))
        h.update(b'\x00')
        h.update(hashlib.sha256(tree[rel]).hexdigest().encode('ascii'))
        h.update(b'\n')
    return h.hexdigest()


def decode_model(data):
    text, enc = O.sniff_decode(data)
    return text, enc, O.newline_style(data)


def encode_model(text, enc, nl):
    return O.encode_like(text, enc, nl)


WORDS = ['alpha', 'beta', 'gamma', 'one', 'two', 'three', 'delta', 'omega']
NEWKEYS = ['new', 'extra', 'z9', 'deep']
STRVALS = ['hello', 'world', 'srv', 'v2']


class Generator:
    def __init__(self, rng):
        self.rng = rng
        self.model = dict(SEED_TREE)
        self.ops = []
        self.counter = 0

    def txt_files(self):
        return sorted(r for r in self.model if r.endswith(('.txt', '.md')))

    def json_files(self):
        return sorted(r for r in self.model if r.endswith('.json'))

    def record(self, kind, ability, tool, args, expect_rc, stdout_expect=None,
               stdin_ops=None, stdout_contains=None):
        self.counter += 1
        self.ops.append({
            'n': self.counter, 'kind': kind, 'ability': ability, 'tool': tool,
            'args': args, 'expect_rc': expect_rc,
            'stdout_expect': stdout_expect, 'stdin_ops': stdin_ops,
            'stdout_contains': stdout_contains,
            'digest_after': tree_digest(self.model),
        })

    # -- mutating op generators (model updated before record) --------------
    def op_write(self):
        rng = self.rng
        if rng.random() < 0.5:
            rel = 'gen%d.txt' % rng.randint(1, 999)
            if rel in self.model:
                return False
        else:
            pool = self.txt_files()
            if not pool:
                return False
            rel = rng.choice(pool)
        lines = [' '.join(rng.choice(WORDS) for _ in range(rng.randint(1, 3)))
                 for _ in range(rng.randint(1, 3))]
        text = '\n'.join(lines) + ('\n' if rng.random() < 0.8 else '')
        self.model[rel] = text.encode('utf-8')
        self.record('write', 'write', 'write',
                    ['write', '{ROOT}/' + rel, '--text', text, '--no-backup'], 0)
        return True

    def op_append(self):
        pool = self.txt_files()
        if not pool:
            return False
        rel = self.rng.choice(pool)
        extra = ' ' + self.rng.choice(WORDS) + str(self.rng.randint(10, 99))
        text, enc, nl = decode_model(self.model[rel])
        self.model[rel] = encode_model(O.apply_append(text, extra), enc, nl)
        self.record('append', 'write', 'write',
                    ['append', '{ROOT}/' + rel, '--text', extra, '--no-backup'], 0)
        return True

    def op_replace(self):
        rng = self.rng
        pool = [r for r in self.txt_files() if r != 'crlf.txt']
        if not pool:
            return False
        rel = rng.choice(pool)
        text, enc, nl = decode_model(self.model[rel])
        old = rng.choice(WORDS)
        if old not in text:
            self.record('replace_miss', 'write', 'write',
                        ['replace', '{ROOT}/' + rel, old, 'ZZZ',
                         '--count=any', '--no-backup'], 0)
            return True
        new = rng.choice(WORDS)
        found = text.count(old)
        spec = rng.choice(['1', 'any', '>=1', str(found)])
        try:
            newtext, _f = O.apply_replace(text, old, new, spec)
        except O.OracleRefuse:
            self.record('replace_countfail', 'write', 'write',
                        ['replace', '{ROOT}/' + rel, old, new,
                         '--count=' + spec, '--no-backup'], 2)
            return True
        self.model[rel] = encode_model(newtext, enc, nl)
        args = ['replace', '{ROOT}/' + rel, old, new, '--no-backup']
        if spec != '1':
            args.append('--count=' + spec)
        self.record('replace', 'write', 'write', args, 0)
        return True

    def op_replace_crlf(self):
        rel = 'crlf.txt'
        if rel not in self.model:
            return False
        text, enc, nl = decode_model(self.model[rel])
        old = self.rng.choice(O.lines_of(text)[0].split())
        newtext, _f = O.apply_replace(text, old, old.upper(), 'any')
        self.model[rel] = encode_model(newtext, enc, nl)
        self.record('replace_crlf', 'write', 'write',
                    ['replace', '{ROOT}/' + rel, old, old.upper(),
                     '--count=any', '--no-backup'], 0)
        return True

    def op_insert(self):
        pool = [r for r in self.txt_files() if r != 'crlf.txt']
        if not pool:
            return False
        rel = self.rng.choice(pool)
        text, enc, nl = decode_model(self.model[rel])
        lines = [x for x in O.lines_of(text) if text.count(x + chr(10)) == 1]
        if not lines:
            return False
        anchor = self.rng.choice(lines)
        new_line = 'ins%d %s' % (self.rng.randint(10, 99), self.rng.choice(WORDS))
        try:
            newtext, _f = O.apply_insert_after(text, anchor, new_line)
        except O.OracleRefuse:
            return False
        self.model[rel] = encode_model(newtext, enc, nl)
        self.record('insert', 'write', 'write',
                    ['replace', '{ROOT}/' + rel, anchor + chr(10),
                     anchor + chr(10) + new_line + chr(10), '--no-backup'], 0)
        return True

    def op_hash_guard(self):
        pool = self.txt_files()
        if not pool:
            return False
        rel = self.rng.choice(pool)
        text, enc, nl = decode_model(self.model[rel])
        old = next((w for w in WORDS if w in text), None)
        if old is None:
            return False
        if self.rng.random() < 0.5:
            prefix = O.sha256_hex(self.model[rel])[:8]
            kind, rc = 'replace_hash_ok', 0
        else:
            prefix, kind, rc = 'deadbeef', 'replace_hash_fail', 2
        if rc == 0:
            newtext, _f = O.apply_replace(text, old, old.upper(), 'any')
            self.model[rel] = encode_model(newtext, enc, nl)
        self.record(kind, 'write', 'write',
                    ['replace', '{ROOT}/' + rel, old, old.upper(),
                     '--count=any', '--hash=' + prefix, '--no-backup'], rc)
        return True

    def op_regex(self):
        pool = [r for r in self.txt_files() if r != 'crlf.txt']
        if not pool:
            return False
        rel = self.rng.choice(pool)
        text, enc, nl = decode_model(self.model[rel])
        pattern, repl = self.rng.choice([
            ('[0-9]+', 'N'), ('one|two', 'X'), ('[a-z]+', 'word'),
            (r'\b%s\b' % self.rng.choice(WORDS), 'hit')])
        try:
            newtext, _f = O.apply_regex(text, pattern, repl, 'any')
        except O.OracleRefuse:
            return False
        self.model[rel] = encode_model(newtext, enc, nl)
        self.record('regex_replace', 'regex', 'regex',
                    ['regex', '{ROOT}/' + rel, pattern, repl,
                     '--count=any', '--no-backup'], 0)
        return True

    def op_json_set(self):
        pool = self.json_files()
        if not pool:
            return False
        rel = self.rng.choice(pool)
        text, enc, nl = decode_model(self.model[rel])
        try:
            obj = json.loads(text)
        except Exception:
            return False
        if not isinstance(obj, dict):
            return False
        leaves = []

        def walk(o, prefix):
            for k in sorted(o):
                p = prefix + '.' + k if prefix else k
                if isinstance(o[k], dict):
                    walk(o[k], p)
                else:
                    leaves.append(p)

        walk(obj, '')
        if leaves and self.rng.random() < 0.6:
            key = self.rng.choice(leaves)
        else:
            key = self.rng.choice(NEWKEYS) + '.inner' if self.rng.random() < 0.4 \
                else self.rng.choice(NEWKEYS)
            if O._path_exists(obj, key.split('.')):
                return False
        raw, targs = self.rng.choice([
            (str(self.rng.randint(2, 999)), []),
            (self.rng.choice(['true', 'false']), []),
            (self.rng.choice(STRVALS), ['--type=str'])])
        try:
            newtext = O.apply_json_set(text, key, raw,
                                       'str' if targs else 'auto')
        except O.OracleRefuse:
            return False
        self.model[rel] = encode_model(newtext, enc, nl)
        self.record('json_set', 'write', 'write',
                    ['json-set', '{ROOT}/' + rel, key, raw] + targs + ['--no-backup'], 0)
        return True

    def op_toml_set(self):
        if 's.toml' not in self.model:
            return False
        text, enc, nl = decode_model(self.model['s.toml'])
        choices = [('server.host', None), ('server.port', None),
                   ('paths.root', None), ('server.new', None),
                   ('paths.extra', None), ('newsec.k', None)]
        key, _ = self.rng.choice(choices)
        raw, targs = self.rng.choice([
            (str(self.rng.randint(2, 9999)), []),
            (self.rng.choice(STRVALS), ['--type=str']),
            (self.rng.choice(['true', 'false']), [])])
        try:
            newtext = O.apply_toml_set(text, key, raw, 'str' if targs else 'auto')
        except O.OracleRefuse:
            return False
        self.model['s.toml'] = encode_model(newtext, enc, nl)
        self.record('toml_set', 'write', 'write',
                    ['toml-set', '{ROOT}/s.toml', key, raw] + targs + ['--no-backup'], 0)
        return True

    def op_env_set(self):
        if 'a.env' not in self.model:
            return False
        text, enc, nl = decode_model(self.model['a.env'])
        key = self.rng.choice(['FOO', 'BAR', 'NEWKEY', 'EXTRA'])
        raw = self.rng.choice(STRVALS + [str(self.rng.randint(2, 99))])
        try:
            newtext = O.apply_env_set(text, key, raw)
        except O.OracleRefuse:
            return False
        self.model['a.env'] = encode_model(newtext, enc, nl)
        self.record('env_set', 'write', 'write',
                    ['env-set', '{ROOT}/a.env', key, raw, '--no-backup'], 0)
        return True

    def op_delete(self):
        pool = ['gen_new.txt'] + self.txt_files()
        rel = self.rng.choice([r for r in pool if r not in ('a.txt',)])
        if rel not in self.model:
            return False
        data = self.model.pop(rel)
        if self.rng.random() < 0.5:
            self.model[rel + '.pre-edit.bak'] = data
            self.record('delete_backup', 'write', 'write',
                        ['delete', '{ROOT}/' + rel], 0)
        else:
            self.record('delete', 'write', 'write',
                        ['delete', '{ROOT}/' + rel, '--no-backup'], 0)
        return True

    def op_rename(self):
        pool = self.txt_files()
        if not pool:
            return False
        rel = self.rng.choice(pool)
        newrel = self.rng.choice(['data/moved.txt', 'renamed.txt']) + \
            ('' if self.rng.random() < 0.7 else str(self.rng.randint(1, 99)))
        if newrel in self.model:
            newrel = newrel + '.r%d' % self.rng.randint(1, 999)
        self.model[newrel] = self.model.pop(rel)
        self.record('rename', 'write', 'write',
                    ['rename', '{ROOT}/' + rel, '{ROOT}/' + newrel], 0)
        return True

    def op_batch(self):
        rng = self.rng
        backup_model = dict(self.model)
        work = dict(self.model)
        stdin_ops = []
        for _ in range(rng.randint(2, 3)):
            kind = rng.choice(['replace', 'append', 'json_set', 'env_set'])
            if kind == 'replace':
                pool = [r for r in work if r.endswith(('.txt', '.md')) and r != 'crlf.txt']
                if not pool:
                    break
                rel = rng.choice(pool)
                text, enc, nl = decode_model(work[rel])
                old = next((w for w in WORDS if w in text), None)
                if old is None:
                    break
                try:
                    newtext, _f = O.apply_replace(text, old, old.upper(), 'any')
                except O.OracleRefuse:
                    break
                work[rel] = encode_model(newtext, enc, nl)
                stdin_ops.append({'op': 'replace', 'path': '{ROOT}/' + rel,
                                  'old': old, 'new': old.upper(),
                                  'count': 'any', 'backup': False})
            elif kind == 'append':
                pool = [r for r in work if r.endswith(('.txt', '.md'))]
                if not pool:
                    break
                rel = rng.choice(pool)
                extra = ' +' + rng.choice(WORDS)
                text, enc, nl = decode_model(work[rel])
                work[rel] = encode_model(O.apply_append(text, extra), enc, nl)
                stdin_ops.append({'op': 'append', 'path': '{ROOT}/' + rel,
                                  'text': extra})
            elif kind == 'json_set':
                pool = [r for r in work if r.endswith('.json')]
                if not pool:
                    break
                rel = rng.choice(pool)
                text, enc, nl = decode_model(work[rel])
                try:
                    obj = json.loads(text)
                except Exception:
                    break
                if not isinstance(obj, dict) or not obj:
                    break
                key = sorted(obj)[0]
                raw = str(rng.randint(2, 999))
                try:
                    newtext = O.apply_json_set(text, key, raw)
                except O.OracleRefuse:
                    break
                work[rel] = encode_model(newtext, enc, nl)
                stdin_ops.append({'op': 'json-set', 'path': '{ROOT}/' + rel,
                                  'key': key, 'value': int(raw), 'type': 'auto'})
            else:
                if 'a.env' not in work:
                    break
                text, enc, nl = decode_model(work['a.env'])
                key = rng.choice(['FOO', 'BAR', 'BNEW'])
                raw = rng.choice(STRVALS)
                try:
                    newtext = O.apply_env_set(text, key, raw)
                except O.OracleRefuse:
                    break
                work['a.env'] = encode_model(newtext, enc, nl)
                stdin_ops.append({'op': 'env-set', 'path': '{ROOT}/a.env',
                                  'key': key, 'value': raw})
        if len(stdin_ops) < 2:
            return False
        seen_bak = set()
        for so in stdin_ops:
            rel = so['path'][len('{ROOT}/'):]
            if so.get('backup', True) and rel in backup_model and rel not in seen_bak and work.get(rel) != backup_model[rel]:
                work[rel + '.pre-edit.bak'] = backup_model[rel]
                seen_bak.add(rel)
        self.model = work
        self.record('batch', 'write', 'write', ['batch', '--ops', '-'], 0,
                    stdin_ops=stdin_ops, stdout_contains='--- ')
        return True

    # -- read-only op generators (model unchanged) -------------------------
    def op_read_window(self):
        pool = self.txt_files() + self.json_files()
        if not pool:
            return False
        rel = self.rng.choice(pool)
        text, enc, nl = decode_model(self.model[rel])
        mode = self.rng.choice(['head', 'tail', 'lines', 'full'])
        if mode == 'head':
            n = self.rng.randint(0, 3)
            expect = O.apply_read_window(text, head=n)
            args = ['read', '{ROOT}/' + rel, '--head=%d' % n]
        elif mode == 'tail':
            n = self.rng.randint(0, 3)
            expect = O.apply_read_window(text, tail=n)
            args = ['read', '{ROOT}/' + rel, '--tail=%d' % n]
        elif mode == 'lines':
            nlines = len(O.lines_of(text))
            a = self.rng.randint(1, max(1, nlines)) if nlines else 1
            b = a + self.rng.randint(0, 2)
            expect = O.apply_read_window(text, lines_spec=(a, b))
            args = ['read', '{ROOT}/' + rel, '--lines=%d-%d' % (a, b)]
        else:
            expect = O.apply_read_window(text)
            args = ['read', '{ROOT}/' + rel]
        self.record('read_' + mode, 'read', 'read', args, 0,
                    stdout_expect=expect)
        return True

    def op_grep(self):
        pool = self.txt_files()
        if not pool:
            return False
        rel = self.rng.choice(pool)
        text, enc, nl = decode_model(self.model[rel])
        pattern = self.rng.choice(WORDS + ['nomatch'])
        hits = O.grep_matches(text, pattern)
        expect = ''.join('{ROOT}/%s:%d:%s\n' % (rel, ln, tx) for ln, tx in hits)
        expect_rc = 0 if hits else 1
        self.record('grep', 'regex', 'regex',
                    ['grep', pattern, '{ROOT}/' + rel], expect_rc,
                    stdout_expect=expect)
        return True

    def op_glob(self):
        pattern = self.rng.choice(['*.txt', 'data/*.txt', 'data/*', '*.json'])
        hits = sorted(r for r in self.model if O.glob_match(r, pattern))
        expect = ''.join(h + '\n' for h in hits)
        self.record('glob', 'glob', 'glob',
                    ['glob', pattern, '--root={ROOT}'], 0 if hits else 1,
                    stdout_expect=expect)
        return True

    def op_hash(self):
        pool = sorted(self.model)
        rels = self.rng.sample(pool, min(len(pool), self.rng.randint(1, 2)))
        expect = ''.join('%s  {ROOT}/%s\n' % (O.sha256_hex(self.model[r]), r)
                         for r in rels)
        self.record('hash', 'read', 'read',
                    ['hash'] + ['{ROOT}/' + r for r in rels], 0,
                    stdout_expect=expect)
        return True

    def op_check(self):
        pool = sorted(self.model)
        rels = self.rng.sample(pool, min(len(pool), self.rng.randint(1, 2)))
        lines, rc = [], 0
        for r in rels:
            f = O.check_field(self.model[r], r)
            lines.append('{ROOT}/%s: bytes=%d bom=%s nl=%s json=%s sha256=%s\n'
                         % (r, f['bytes'], f['bom'], f['nl'], f['json'], f['sha256']))
            if f['bom'] == 'true' or f['json'] == 'INVALID':
                rc = 1
        self.record('check', 'read', 'read',
                    ['check'] + ['{ROOT}/' + r for r in rels], rc,
                    stdout_expect=''.join(lines))
        return True


OP_POOL = [
    ('op_replace', 10), ('op_append', 7), ('op_write', 7), ('op_read_window', 10),
    ('op_json_set', 8), ('op_toml_set', 7), ('op_env_set', 7), ('op_regex', 7),
    ('op_grep', 7), ('op_hash', 5), ('op_check', 5), ('op_glob', 5),
    ('op_insert', 5), ('op_batch', 6), ('op_delete', 4), ('op_rename', 4),
    ('op_hash_guard', 5), ('op_replace_crlf', 3),
]


def generate_sequence(seed, n_ops):
    rng = random.Random(seed)
    gen = Generator(rng)
    names = [n for n, _w in OP_POOL]
    weights = [w for _n, w in OP_POOL]
    attempts = 0
    while len(gen.ops) < n_ops and attempts < n_ops * 30:
        attempts += 1
        fn = getattr(gen, rng.choices(names, weights=weights)[0])
        try:
            fn()
        except Exception:
            continue
    return gen.ops
# ------------------------------------------------------------------ replay
def materialize(root):
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in SEED_TREE.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)


def snapshot(root):
    out = {}
    for path in sorted(root.rglob('*')):
        if path.is_file():
            out[path.relative_to(root).as_posix()] = path.read_bytes()
    return out


def normalize(text, root):
    text = text.replace(str(root), '{ROOT}')
    text = text.replace(str(root).replace(chr(92), '/'), '{ROOT}')
    return text


def build_argv(engine, op, root):
    argv = list(ENGINES[engine][op['tool']])
    for a in op['args']:
        argv.append(a.replace('{ROOT}', str(root)))
    stdin = None
    if op['stdin_ops'] is not None:
        ops = []
        for so in op['stdin_ops']:
            item = {}
            for k, v in so.items():
                item[k] = v.replace('{ROOT}', str(root)) if isinstance(v, str) else v
            ops.append(item)
        stdin = json.dumps({'mode': 'sequential', 'dry_run': False, 'ops': ops})
    return argv, stdin


def replay_engine(engine, ops):
    divergences = []
    with tempfile.TemporaryDirectory(prefix='forgers-diff-') as td:
        root = Path(td) / 'tree'
        materialize(root)
        for op in ops:
            argv, stdin = build_argv(engine, op, root)
            proc = subprocess.run(argv, capture_output=True, text=True,
                                  input=stdin, timeout=120)
            problems = []
            if proc.returncode != op['expect_rc']:
                problems.append('rc expected %d got %d (stderr: %s)'
                                % (op['expect_rc'], proc.returncode,
                                   proc.stderr.strip()[:200]))
            got_digest = tree_digest(snapshot(root))
            if got_digest != op['digest_after']:
                problems.append('tree digest expected %s got %s'
                                % (op['digest_after'][:16], got_digest[:16]))
            out_n = normalize(proc.stdout, root)
            if op['stdout_expect'] is not None and out_n != op['stdout_expect']:
                problems.append('stdout expected %r got %r'
                                % (op['stdout_expect'][:200], out_n[:200]))
            if op['stdout_contains'] is not None and \
                    op['stdout_contains'] not in proc.stdout:
                problems.append('stdout missing %r (got %r)'
                                % (op['stdout_contains'], out_n[:200]))
            if proc.returncode == 0 and op['tool'] in ('write', 'regex', 'glob') \
                    and op['kind'] not in ('glob',) and not proc.stdout.strip() \
                    and op['stdout_expect'] is None:
                problems.append('mutating op rc0 but empty stdout (shape)')
            if problems:
                divergences.append({'engine': engine, 'op_n': op['n'],
                                    'kind': op['kind'], 'ability': op['ability'],
                                    'problems': problems})
                break
    return divergences


# ------------------------------------------------------------------ parity
SUITES = {
    'rust': SCRIPT_DIR / 'rust' / 'run_rust_evals.py',
    'python': SCRIPT_DIR / 'python' / 'run_python_evals.py',
    'go': SCRIPT_DIR / 'go' / 'run_go_evals.py',
    'blood': SCRIPT_DIR / 'blood' / 'run_blood_evals.py',
}


def run_parity():
    counts = {}
    suite_totals = {}
    with tempfile.TemporaryDirectory(prefix='forgers-parity-') as td:
        for eng, runner in SUITES.items():
            if not engine_available(eng):
                counts[eng] = None
                continue
            report = str(Path(td) / ('suite-%s.json' % eng))
            proc = subprocess.run([sys.executable, str(runner), '--json', report],
                                  capture_output=True, text=True, timeout=900)
            if proc.returncode != 0 or not Path(report).exists():
                print('suite %s failed to run rc=%d' % (eng, proc.returncode))
                print((proc.stdout + proc.stderr)[-500:])
                counts[eng] = None
                continue
            data = json.loads(Path(report).read_text(encoding='utf-8'))
            agg = {}
            for r in data['results']:
                ab = r['ability']
                cell = agg.setdefault(ab, {'pass': 0, 'fail': 0, 'xfail': 0,
                                           'skip': 0, 'xpass': 0})
                cell[r['status']] = cell.get(r['status'], 0) + 1
            counts[eng] = agg
            tot = {'pass': 0, 'fail': 0, 'xfail': 0, 'skip': 0}
            for cell in data.get('summary', {}).values():
                for k in tot:
                    tot[k] += cell.get(k, 0)
            suite_totals[eng] = tot
    abilities = ['read', 'write', 'regex', 'glob', 'cross']
    lines = [
        '# blood-forge parity matrix',
        '',
        'Generated by: `python evals/run_differential.py --parity`',
        '(runs the four per-home suites below; do not hand-edit counts).',
        '',
        'Source cases: the single shared CASES list in `evals/run_evals.py`,',
        'run by `evals/rust/run_rust_evals.py`, `evals/python/run_python_evals.py`,',
        '`evals/go/run_go_evals.py`, `evals/blood/run_blood_evals.py` against',
        'fixtures frozen in `evals/manifest.json` (`evals/gen_fixtures.py`).',
        'Cell format: pass/fail/xfail/skip.  Tracked records: this file',
        '(`evals/parity-matrix.md`), `evals/manifest.json`, `docs/reports/BENCHMARKS.md`,',
        '`docs/BLOOD-BENCH.md`; regenerate with the command above.',
        '',
    ]
    header = '| engine | ' + ' | '.join(abilities) + ' | total |'
    lines.append(header)
    lines.append('|' + '---|' * (len(abilities) + 2))
    ok = True
    for eng in ('rust', 'python', 'go', 'blood'):
        agg = counts.get(eng)
        if agg is None:
            lines.append('| %s | %s |' % (eng, ' | '.join(['SKIP'] * (len(abilities) + 1))))
            ok = False
            continue
        cells, tot = [], {'pass': 0, 'fail': 0, 'xfail': 0, 'skip': 0, 'xpass': 0}
        for ab in abilities:
            c = agg.get(ab, {})
            for k in tot:
                tot[k] += c.get(k, 0)
            cells.append('%dp/%df/%dx/%ds' % (c.get('pass', 0), c.get('fail', 0),
                                              c.get('xfail', 0), c.get('skip', 0)))
        total = '%dp/%df/%dx/%ds' % (tot['pass'], tot['fail'], tot['xfail'], tot['skip'])
        if tot['fail'] or tot['xfail'] or tot['xpass']:
            ok = False
        lines.append('| %s | %s | %s |' % (eng, ' | '.join(cells), total))
    lines.append('')
    lines.append('Per-home suite totals (pass/fail/xfail/skip):')
    for eng in ('rust', 'python', 'go', 'blood'):
        s = suite_totals.get(eng)
        if s:
            lines.append('- %s: %s/%s/%s/%s' % (
                eng, s.get('pass'), s.get('fail'), s.get('xfail'), s.get('skip')))
        else:
            lines.append('- %s: not run (engine binaries missing)' % eng)
    lines.append('')
    out = SCRIPT_DIR / 'parity-matrix.md'
    out.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
    print('wrote %s (ok=%s)' % (out, ok))
    print('\n'.join(lines))
    return 0 if ok else 1


# -------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--quick', action='store_true',
                    help='60 ops instead of 240 (still covers every ability)')
    ap.add_argument('--engines', default='rust,go,blood,python',
                    help='comma list; missing engines are skipped and quoted')
    ap.add_argument('--seed', type=int, default=DEFAULT_SEED)
    ap.add_argument('--parity', action='store_true',
                    help='regenerate evals/parity-matrix.md from per-home suites')
    args = ap.parse_args()
    if args.parity:
        return run_parity()
    n_ops = QUICK_OPS if args.quick else FULL_OPS
    requested = [e.strip() for e in args.engines.split(',') if e.strip()]
    engines = []
    for eng in requested:
        if eng not in ENGINES:
            print('unknown engine %r' % eng)
            return 2
        if engine_available(eng):
            engines.append(eng)
        else:
            print('SKIP engine %s: binaries missing (%s)'
                  % (eng, ', '.join(a[-1] for a in ENGINES[eng].values())))
    if not engines:
        print('no engines available; nothing run')
        return 2
    print('seed=%d ops=%d engines=%s' % (args.seed, n_ops, ','.join(engines)))
    ops = generate_sequence(args.seed, n_ops)
    by_ability = {}
    for op in ops:
        by_ability[op['ability']] = by_ability.get(op['ability'], 0) + 1
    print('generated %d ops; by ability: %s' % (len(ops), by_ability))
    all_div = []
    for eng in engines:
        div = replay_engine(eng, ops)
        ran = ops[-1]['n'] if not div else div[0]['op_n'] - 1
        print('%s: replayed %d/%d ops, divergences=%d' % (eng, ran, len(ops), len(div)))
        all_div.extend(div)
    for d in all_div:
        print('DIVERGENCE engine=%s op#%d kind=%s ability=%s'
              % (d['engine'], d['op_n'], d['kind'], d['ability']))
        for p in d['problems']:
            print('  - %s' % p)
    print('TOTAL ops=%d engines=%d divergences=%d'
          % (len(ops) * len(engines), len(engines), len(all_div)))
    return 1 if all_div else 0


if __name__ == '__main__':
    sys.exit(main())