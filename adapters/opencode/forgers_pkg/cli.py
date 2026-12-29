import os
import sys
from forgers_pkg import common as _common
from forgers_pkg.common import (BOM, OpError, WRITE_OPS, _CliError, _clean_decode_msg, decode_clean, decode_strict, fail, frag_text, sha256_hex)
from forgers_pkg.glob import (core_glob, op_glob)
from forgers_pkg.read import (_elide_line, core_check, core_hash, core_read, op_check, op_hash, op_read)
from forgers_pkg.regex import (core_grep, op_grep)
from forgers_pkg.write import (_SERVE_FILE_CACHE, _SERVE_FILE_MAX_BYTES, _SERVE_FILE_MAX_TOTAL, _SERVE_READ_CACHE, _serve_read_lock, apply_op_to_state, core_file_op, core_run, normalize_op, op_append, op_batch, op_delete, op_env_set, op_files, op_json_set, op_path, op_regex, op_rename, op_replace, op_strip_bom, op_toml_set, op_write, state_for, unified_diff)

def _serve_read_window(p, head, tail, lines, mtime_ns, size):
    """Windowed serve read over a per-file cache of decoded lines. The file
    is read, hashed and split once per (mtime_ns, size); later windows in the
    same serve session only slice the cached line list. Returns None when
    the file is too large to cache (caller falls back to a whole read)."""
    if size > _SERVE_FILE_MAX_BYTES:
        return None
    ap = os.path.abspath(p)
    lock = _serve_read_lock()
    ent = None
    with lock:
        cand = _SERVE_FILE_CACHE.get(ap)
        if cand is not None and cand["mtime_ns"] == mtime_ns and cand["size"] == size:
            _SERVE_FILE_CACHE[ap] = _SERVE_FILE_CACHE.pop(ap)
            ent = cand
    if ent is None:
        with open(p, "rb") as fh:
            raw = fh.read()
        text, _enc = decode_clean(raw, p)
        ls_all = text.splitlines()
        ent = {
            "mtime_ns": mtime_ns,
            "size": len(raw),
            "sha256": sha256_hex(raw),
            "line_count": len(ls_all),
            "lines": ls_all,
        }
        with lock:
            _SERVE_FILE_CACHE.pop(ap, None)
            _SERVE_FILE_CACHE[ap] = ent
            total = sum(e["size"] for e in _SERVE_FILE_CACHE.values())
            while len(_SERVE_FILE_CACHE) > 8 or total > _SERVE_FILE_MAX_TOTAL:
                old = next(iter(_SERVE_FILE_CACHE))
                if old == ap:
                    break
                total -= _SERVE_FILE_CACHE.pop(old)["size"]
    ls = ent["lines"]
    if lines:
        a, _, b = str(lines).partition("-")
        start = max(1, int(a)) if a.strip() else 1
        end = int(b) if b.strip() else len(ls)
        ls = ls[start - 1:end]
    elif head is not None:
        ls = ls[:int(head)]
    elif tail is not None:
        n = int(tail)
        ls = ls[-n:] if n > 0 else []
    out = "\n".join(_elide_line(line) for line in ls) + ("\n" if ls else "")
    meta = {"sha256": ent["sha256"], "raw_len": ent["size"], "line_count": ent["line_count"]}
    return out, meta


def _serve_read(op):
    p = op_path(op)
    if not p:
        raise OpError("read: missing file/path")
    head = op.get("head")
    tail = op.get("tail")
    lines = op.get("lines")
    full = bool(op.get("full", False))
    key = (p, repr(head), repr(tail), repr(lines), full)
    lock = _serve_read_lock()
    if not full:
        with lock:
            entry = _SERVE_READ_CACHE.get(key)
        if entry is not None and entry.get("mtime_ns") is not None:
            try:
                st = os.stat(p)
            except OSError:
                st = None
            if st is not None and st.st_mtime_ns == entry["mtime_ns"] and st.st_size == entry["size"]:
                return (
                    f"UNCHANGED sha256:{entry['sha256'][:12]} "
                    f"bytes:{st.st_size} lines:{entry['line_count']}"
                )
    try:
        st0 = os.stat(p)
        mtime_ns, size = st0.st_mtime_ns, st0.st_size
    except OSError:
        mtime_ns, size = None, None
    meta = {}
    win = None
    if not full and mtime_ns is not None:
        win = _serve_read_window(p, head, tail, lines, mtime_ns, size)
    if win is not None:
        out, meta = win
    else:
        out = core_read(p, head, tail, lines, full=full, meta=meta)
    entry = {
        "sha256": meta.get("sha256"),
        "mtime_ns": mtime_ns,
        "size": size,
        "out": out,
        "line_count": meta.get("line_count", 0),
    }
    with lock:
        if key in _SERVE_READ_CACHE:
            del _SERVE_READ_CACHE[key]
        _SERVE_READ_CACHE[key] = entry
        while len(_SERVE_READ_CACHE) > 64:
            _SERVE_READ_CACHE.pop(next(iter(_SERVE_READ_CACHE)))
    return out


def execute_op(op, _serve=False):
    kind = op.get("op") or op.get("kind")
    if kind == "set":
        kind = "json-set"
    if kind == "ping":
        return "pong"
    if kind == "echo":
        if "text" in op and op["text"] is not None:
            return str(op["text"])
        if "echo" in op:
            return str(op["echo"])
        return str(op.get("message", ""))
    if kind == "glob":
        pats = op.get("patterns")
        if pats is None:
            pats = op.get("pattern")
        if pats is None:
            pats = []
        if isinstance(pats, str):
            pats = [pats]
        root = op.get("root") or "."
        return "\n".join(core_glob(pats, root))
    if kind == "regex" and (op.get("dry_run") or op.get("dry-run")):
        op2 = normalize_op(op)
        p = op_path(op2)
        if not p:
            raise OpError("regex: missing file/path")
        cache = {}
        state = state_for(p, cache)
        apply_op_to_state(state, op2, cache=cache)
        return unified_diff(p, state["original_text"], state["current"])
    if kind in ("delete", "rename"):
        return core_file_op(op)
    if kind in WRITE_OPS:
        return core_file_op(op)
    if kind == "read":
        if _serve:
            return _serve_read(op)
        p = op_path(op)
        if not p:
            raise OpError("read: missing file/path")
        return core_read(p, op.get("head"), op.get("tail"), op.get("lines"), full=bool(op.get("full", False)))
    if kind == "grep":
        ignore = bool(op.get("ignore_case") or op.get("i") or op.get("case_insensitive"))
        maxm = op.get("max", op.get("max_matches", 200))
        out, count, _, truncated = core_grep(
            op.get("pattern", ""), op_files(op), ignore, maxm,
            full=bool(op.get("full", False)), glob_pat=op.get("glob"),
        )
        if truncated and out:
            cap_n = int(maxm)
            out = out + f"\n# capped at {cap_n} matches (max=0 for all)"
        return out if out else "0 matches"
    if kind == "hash":
        return core_hash(op_files(op))
    if kind == "check":
        text, bad = core_check(op_files(op))
        if bad:
            raise OpError(text)
        return text
    if kind == "run":
        return core_run(op)
    raise OpError(f"unknown op {kind!r}")


def load_ops(source):
    import json

    if source == "-":
        data = decode_strict(sys.stdin.buffer.read(), "ops payload")[0]
    else:
        data = frag_text(source)
    t = data.strip()
    if t.startswith("{"):
        payload = json.loads(t)
        if isinstance(payload, dict) and isinstance(payload.get("ops"), list):
            return payload["ops"]
    if t.startswith("["):
        ops = json.loads(t)
        if not isinstance(ops, list):
            raise OpError("ops JSON must be a list")
        return ops
    return [json.loads(l) for l in t.splitlines() if l.strip()]


def _run_one(i_op):
    import time

    i, op = i_op
    t0 = time.perf_counter()
    try:
        out = execute_op(op)
        return (i, op.get("op", "?"), True, out, round((time.perf_counter() - t0) * 1000))
    except Exception as e:
        if isinstance(e, UnicodeDecodeError):
            return (i, op.get("op", "?"), False, f"OpError: {_clean_decode_msg(e)}", round((time.perf_counter() - t0) * 1000))
        return (i, op.get("op", "?"), False, f"{type(e).__name__}: {e}", round((time.perf_counter() - t0) * 1000))


def op_exec(args):
    try:
        ops = load_ops(args.ops)
    except Exception as e:
        return fail(f"cannot load ops: {e}")
    if args.mode == "parallel":
        seen = {}
        for i, op in enumerate(ops):
            if op.get("op") in WRITE_OPS or op.get("op") in ("delete", "rename"):
                check_paths = [op_path(op)]
                if op.get("op") == "rename":
                    check_paths.append(op.get("to") or op.get("dest"))
                for f in check_paths:
                    if f in seen:
                        return fail(f"parallel mode: ops {seen[f]} and {i} both write {f}; refused before executing anything")
                    seen[f] = i
    results = [None] * len(ops)
    ok_count = 0
    if args.mode == "sequential":
        stopped = False
        for i, op in enumerate(ops):
            if stopped:
                results[i] = (i, op.get("op", "?"), False, "SKIPPED (earlier failure)", 0)
                continue
            r = _run_one((i, op))
            results[i] = r
            print(f"[{i}] {r[1]} {'OK' if r[2] else 'FAIL'} {r[4]}ms", flush=True)
            if r[2]:
                ok_count += 1
            elif not args.continue_on_error:
                stopped = True
    else:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = {ex.submit(_run_one, (i, op)): i for i, op in enumerate(ops)}
            for fut in as_completed(futs):
                r = fut.result()
                results[r[0]] = r
                print(f"[{r[0]}] {r[1]} {'OK' if r[2] else 'FAIL'} {r[4]}ms", flush=True)
                if r[2]:
                    ok_count += 1
    for r in results:
        if r and not r[2]:
            print(f"  op{r[0]} {r[1]}: {r[3][:400]}")
    print(f"exec: {ok_count}/{len(ops)} ok mode={args.mode}")
    return 0 if ok_count == len(ops) else 1


def op_serve(args):
    import json
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    lock = threading.Lock()

    def emit(obj):
        with lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def handle(req):
        t0 = time.perf_counter()
        try:
            out = execute_op(req, _serve=True)
            return {"id": req.get("id"), "ok": True, "out": out, "ms": round((time.perf_counter() - t0) * 1000, 1)}
        except Exception as e:
            if isinstance(e, UnicodeDecodeError):
                err = f"OpError: {_clean_decode_msg(e)}"
            else:
                err = f"{type(e).__name__}: {e}"
            return {
                "id": req.get("id"),
                "ok": False,
                "error": err,
                "ms": round((time.perf_counter() - t0) * 1000, 1),
            }

    pool = ThreadPoolExecutor(max_workers=8)
    try:
        while True:
            line = sys.stdin.buffer.readline()
            if not line:
                break
            try:
                line = decode_strict(line, "serve")[0].strip()
            except OpError as e:
                emit({"id": None, "ok": False, "error": f"OpError: {e}", "ms": 0})
                continue
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                emit({"id": None, "ok": False, "error": "bad json request", "ms": 0})
                continue
            if not isinstance(req, dict):
                emit({"id": None, "ok": False, "error": "bad json request", "ms": 0})
                continue
            if req.get("async"):
                fut = pool.submit(handle, req)
                fut.add_done_callback(lambda f: emit(f.result()))
            else:
                emit(handle(req))
    finally:
        pool.shutdown(wait=True)
    return 0


class _NS:
    """Attribute bag with the fields the op_* functions read (argparse-shaped)."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


_VALUE_ALIASES = {"hash": "hash_prefix", "expect_hash": "hash_prefix", "max_matches": "max"}


def _is_known_flag_token(t, value_flags, bool_flags):
    if t in ("-h", "--help") or t in bool_flags or t in value_flags:
        return True
    if any(t.startswith(f + "=") for f in value_flags):
        return True
    return any(t.startswith(b + "=") for b in bool_flags if b.startswith("--"))


def _split_flags(tokens, value_flags, bool_flags, literal_slots=0, max_pos=None):
    """Parse simple argv into (positionals, opts); None means 'use argparse'.

    Flag-collision rules (SPEC v6.1): the first standalone '--' ends flag
    parsing and every later token is a positional verbatim. For fixed-arity
    commands (literal_slots = positional arity), an unknown dash token is
    consumed as the next positional literal while a literal slot is
    unfilled; known flags (exact names, --name=value forms, known short
    flags) still parse as flags anywhere. Once the slots are filled, an
    unknown dash token is a strict-tail error (_CliError, rc 2). Variadic
    commands pass literal_slots=0 (grep passes 1 for PATTERN only), so
    unknown dash tokens refuse rc 2 until '--'. Single '-' is a positional.
    -h/--help and missing-value forms return None so argparse decides.
    """
    pos, opts = [], {}

    def _append_pos(tok):
        if max_pos is not None and len(pos) >= max_pos:
            raise _CliError(f"unexpected extra positional {tok}")
        pos.append(tok)

    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t == "--":
            for extra_tok in tokens[i + 1:]:
                _append_pos(extra_tok)
            break
        if t in ("-h", "--help"):
            return None
        if t == "-i" and "-i" in bool_flags:
            opts["ignore_case"] = True
            i += 1
            continue
        if t in bool_flags:
            opts[t[2:].replace("-", "_")] = True
            i += 1
            continue
        matched = False
        for f in value_flags:
            raw_key = f[2:].replace("-", "_")
            key = _VALUE_ALIASES.get(raw_key, raw_key)
            if t == f:
                if i + 1 >= len(tokens) or _is_known_flag_token(tokens[i + 1], value_flags, bool_flags):
                    return None
                opts[key] = tokens[i + 1]
                i += 2
                matched = True
                break
            if t.startswith(f + "="):
                opts[key] = t[len(f) + 1:]
                i += 1
                matched = True
                break
        if matched:
            continue
        if any(t.startswith(b + "=") for b in bool_flags if b.startswith("--")):
            return None
        if t.startswith("-") and t != "-":
            if literal_slots is None or len(pos) < literal_slots:
                _append_pos(t)
                i += 1
                continue
            raise _CliError(f"unknown flag {t}")
        _append_pos(t)
        i += 1
    return pos, opts


def _fast_replace(rest):
    res = _split_flags(
        rest,
        {"--count", "--hash", "--hash-prefix", "--expect-hash", "--old", "--new", "--old-file", "--new-file"},
        {"--dry-run", "--no-backup", "--no-fsync"},
        literal_slots=3, max_pos=3,
    )
    if res is None:
        return None
    pos, opts = res
    if not pos:
        return None
    return op_replace, _NS(
        file=pos[0], old_new=pos[1:], old=opts.get("old"), new=opts.get("new"),
        old_file=opts.get("old_file"), new_file=opts.get("new_file"),
        count=opts.get("count", "1"), dry_run=bool(opts.get("dry_run", False)),
        no_backup=bool(opts.get("no_backup", False)), no_fsync=bool(opts.get("no_fsync", False)),
        hash_prefix=opts.get("hash_prefix"),
    )


def _fast_set(rest):
    res = _split_flags(
        rest,
        {"--type", "--hash", "--hash-prefix", "--expect-hash"},
        {"--dry-run", "--no-backup", "--no-fsync"},
        literal_slots=3, max_pos=3,
    )
    if res is None:
        return None
    pos, opts = res
    if len(pos) != 3:
        return None
    type_name = opts.get("type", "auto")
    if type_name not in ("auto", "str", "int", "bool", "float"):
        return None
    return op_json_set, _NS(
        file=pos[0], key=pos[1], value=pos[2], type_name=type_name,
        dry_run=bool(opts.get("dry_run", False)),
        no_backup=bool(opts.get("no_backup", False)), no_fsync=bool(opts.get("no_fsync", False)),
        hash_prefix=opts.get("hash_prefix"),
    )


def _fast_read(rest):
    res = _split_flags(rest, {"--head", "--tail", "--lines"}, {"--full"}, literal_slots=1, max_pos=1)
    if res is None:
        return None
    pos, opts = res
    if len(pos) != 1:
        return None
    head = tail = None
    try:
        if "head" in opts:
            head = int(opts["head"])
        if "tail" in opts:
            tail = int(opts["tail"])
    except ValueError:
        return None
    return op_read, _NS(file=pos[0], head=head, tail=tail, lines=opts.get("lines"), full=bool(opts.get("full", False)))


def _fast_grep(rest):
    res = _split_flags(rest, {"--max", "--max-matches", "--glob"}, {"--ignore-case", "--case-insensitive", "-i", "--full"}, literal_slots=1)
    if res is None:
        return None
    pos, opts = res
    if len(pos) < 2:
        return None
    try:
        maxv = int(opts.get("max", "200"))
    except ValueError:
        return None
    ignore = bool(opts.get("ignore_case") or opts.get("case_insensitive"))
    return op_grep, _NS(pattern=pos[0], files=pos[1:], ignore_case=ignore, max=maxv, full=bool(opts.get("full", False)), glob=opts.get("glob"))


def _fast_glob(rest):
    res = _split_flags(rest, {"--root"}, set(), literal_slots=0)
    if res is None:
        return None
    pos, opts = res
    if not pos:
        return None
    return op_glob, _NS(patterns=pos, root=opts.get("root", "."))


def _fast_regex(rest):
    res = _split_flags(
        rest,
        {"--count", "--hash", "--hash-prefix", "--expect-hash", "--pattern", "--repl", "--new"},
        {"--dry-run", "--no-backup", "--no-fsync"},
        literal_slots=3, max_pos=3,
    )
    if res is None:
        return None
    pos, opts = res
    if not pos:
        return None
    extra = pos[1:]
    pattern = opts.get("pattern")
    if pattern is None and len(extra) >= 1:
        pattern = extra[0]
    repl = opts.get("repl", opts.get("new"))
    if repl is None and len(extra) >= 2:
        repl = extra[1]
    return op_regex, _NS(
        file=pos[0], pattern=pattern, repl=repl, pattern_repl=extra,
        count=opts.get("count", "1"), dry_run=bool(opts.get("dry_run", False)),
        no_backup=bool(opts.get("no_backup", False)), no_fsync=bool(opts.get("no_fsync", False)),
        hash_prefix=opts.get("hash_prefix"),
    )


def _fast_files(rest, fn):
    res = _split_flags(rest, set(), set())
    if res is None:
        return None
    pos, _opts = res
    if not pos:
        return None
    return fn, _NS(files=pos)


def _fast_batch(rest):
    res = _split_flags(
        rest,
        {"--ops", "--mode", "--hash", "--hash-prefix", "--expect-hash"},
        {"--dry-run", "--no-backup", "--no-fsync", "--no-diff", "--full"},
        literal_slots=1, max_pos=1,
    )
    if res is None:
        return None
    pos, opts = res
    if len(pos) > 1 or "ops" not in opts:
        return None
    mode = opts.get("mode", "sequential")
    if mode not in ("sequential", "parallel"):
        return None
    return op_batch, _NS(
        file=pos[0] if pos else None, ops=opts["ops"], mode=mode,
        dry_run=bool(opts.get("dry_run", False)),
        no_backup=bool(opts.get("no_backup", False)), no_fsync=bool(opts.get("no_fsync", False)),
        hash_prefix=opts.get("hash_prefix"), no_diff=bool(opts.get("no_diff", False)),
        full=bool(opts.get("full", False)),
    )


def _fast_typed_set(rest, fn):
    res = _split_flags(
        rest,
        {"--type", "--hash", "--hash-prefix", "--expect-hash"},
        {"--dry-run", "--no-backup", "--no-fsync"},
        literal_slots=3, max_pos=3,
    )
    if res is None:
        return None
    pos, opts = res
    if len(pos) != 3:
        return None
    type_name = opts.get("type", "auto")
    if type_name not in ("auto", "str", "int", "bool", "float"):
        return None
    return fn, _NS(
        file=pos[0], key=pos[1], value=pos[2], type_name=type_name,
        dry_run=bool(opts.get("dry_run", False)),
        no_backup=bool(opts.get("no_backup", False)), no_fsync=bool(opts.get("no_fsync", False)),
        hash_prefix=opts.get("hash_prefix"),
    )


def _fast_delete(rest):
    res = _split_flags(rest, {"--hash", "--hash-prefix", "--expect-hash"}, {"--no-backup", "--no-fsync"}, literal_slots=1, max_pos=1)
    if res is None:
        return None
    pos, opts = res
    if len(pos) != 1:
        return None
    return op_delete, _NS(
        file=pos[0], no_backup=bool(opts.get("no_backup", False)),
        no_fsync=bool(opts.get("no_fsync", False)), hash_prefix=opts.get("hash_prefix"),
    )


def _fast_rename(rest):
    res = _split_flags(rest, {"--hash", "--hash-prefix", "--expect-hash"}, set(), literal_slots=2, max_pos=2)
    if res is None:
        return None
    pos, opts = res
    if len(pos) != 2:
        return None
    return op_rename, _NS(from_path=pos[0], to_path=pos[1], hash_prefix=opts.get("hash_prefix"))


def _fast_write_like(rest, fn):
    res = _split_flags(
        rest,
        {"--from", "--text", "--hash", "--hash-prefix", "--expect-hash"},
        {"--no-backup", "--no-fsync"},
        literal_slots=2, max_pos=2,
    )
    if res is None:
        return None
    pos, opts = res
    if not pos:
        return None
    return fn, _NS(
        file=pos[0], text_pos=pos[1] if len(pos) > 1 else None,
        text=opts.get("text"), from_file=opts.get("from"),
        no_backup=bool(opts.get("no_backup", False)), no_fsync=bool(opts.get("no_fsync", False)),
        hash_prefix=opts.get("hash_prefix"),
    )


def _fast_strip_bom(rest):
    res = _split_flags(rest, set(), set(), literal_slots=None, max_pos=None)
    if res is None:
        return None
    pos, _opts = res
    if not pos:
        return None
    return op_strip_bom, _NS(files=pos)


def _fast_dispatch(argv):
    """Return (fn, namespace) for simple argv forms, else None (argparse)."""
    if not argv:
        return None
    cmd, rest = argv[0], argv[1:]
    if cmd == "replace":
        return _fast_replace(rest)
    if cmd in ("set", "json-set"):
        return _fast_set(rest)
    if cmd == "toml-set":
        return _fast_typed_set(rest, op_toml_set)
    if cmd == "env-set":
        return _fast_typed_set(rest, op_env_set)
    if cmd == "delete":
        return _fast_delete(rest)
    if cmd == "rename":
        return _fast_rename(rest)
    if cmd == "read":
        return _fast_read(rest)
    if cmd == "grep":
        return _fast_grep(rest)
    if cmd == "glob":
        return _fast_glob(rest)
    if cmd == "regex":
        return _fast_regex(rest)
    if cmd == "hash":
        return _fast_files(rest, op_hash)
    if cmd == "check":
        return _fast_files(rest, op_check)
    if cmd == "write":
        return _fast_write_like(rest, op_write)
    if cmd == "append":
        return _fast_write_like(rest, op_append)
    if cmd == "strip-bom":
        return _fast_strip_bom(rest)
    if cmd == "batch":
        return _fast_batch(rest)
    if cmd == "serve" and not rest:
        return op_serve, _NS()
    return None


TOOL_SPECS = {
    "read": ("editpy-read", ("read", "check", "hash")),
    "write": ("editpy-write", ("strip-bom", "write", "append", "replace", "json-set", "batch", "toml-set", "env-set", "delete", "rename")),
    "regex": ("editpy-regex", ("grep", "regex")),
    "glob": ("editpy-glob", ("glob",)),
}


def _usage_for(tool):
    prog, cmds = TOOL_SPECS[tool]
    s = f"usage: {prog} [-h] {{{','.join(cmds)}}} ...\n\nBOM-proof atomic editor (v3).\n\ncommands:\n"
    for c in cmds:
        s += f"  {c}\n"
    return s


def main_for(tool, argv=None):
    spec = TOOL_SPECS.get(tool)
    if spec is None:
        return 2
    prog, cmds = spec
    _common.PROG = prog
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    rest = list(sys.argv[1:] if argv is None else argv)
    if not rest:
        sys.stderr.write(_usage_for(tool))
        return 2
    sub = rest[0]
    if sub in ("-h", "--help"):
        sys.stdout.write(_usage_for(tool))
        return 0
    allowed = sub in cmds or (sub == "set" and tool == "write")
    if not allowed:
        choices = ", ".join(f"'{c}'" for c in cmds)
        print(f"{prog}: error: argument op: invalid choice: '{sub}' (choose from {choices})", file=sys.stderr)
        return 2
    return main(rest)


def main(argv=None):
    tokens = list(sys.argv[1:] if argv is None else argv)
    try:
        fast = _fast_dispatch(tokens)
    except _CliError as e:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
        return fail(str(e))
    if fast is None:
        return _main_argparse(tokens)
    fn, args = fast
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        return fn(args)
    except FileNotFoundError as e:
        return fail(str(e))
    except OpError as e:
        return fail(str(e))
    except OSError as e:
        return fail(str(e))
    except UnicodeDecodeError as e:
        return fail(_clean_decode_msg(e))
    except Exception as e:
        import json as _json

        if isinstance(e, _json.JSONDecodeError):
            return fail(f"JSON parse error, file untouched: {e}")
        raise


def _add_hash_flags(p):
    p.add_argument("--hash", dest="hash_prefix", default=None, help="sha256 prefix guard")
    p.add_argument("--hash-prefix", dest="hash_prefix", default=None)
    p.add_argument("--expect-hash", dest="hash_prefix", default=None)


def _add_write_flags(p):
    p.add_argument("--no-backup", action="store_true")
    p.add_argument("--no-fsync", action="store_true")
    _add_hash_flags(p)


def _main_argparse(argv=None):
    import argparse

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    p = argparse.ArgumentParser(prog=_common.PROG, description="BOM-proof atomic editor (gauntlet SPEC).")
    sub = p.add_subparsers(dest="op", required=True)

    s = sub.add_parser("strip-bom")
    s.add_argument("files", nargs="+")
    s.set_defaults(fn=op_strip_bom)

    w = sub.add_parser("write")
    w.add_argument("file")
    w.add_argument("text_pos", nargs="?", default=None)
    w.add_argument("--from", dest="from_file")
    w.add_argument("--text")
    _add_write_flags(w)
    w.set_defaults(fn=op_write)

    a = sub.add_parser("append")
    a.add_argument("file")
    a.add_argument("text_pos", nargs="?", default=None)
    a.add_argument("--from", dest="from_file")
    a.add_argument("--text")
    _add_write_flags(a)
    a.set_defaults(fn=op_append)

    r = sub.add_parser("replace")
    r.add_argument("file")
    r.add_argument("old_new", nargs="*", help="OLD NEW (positional form)")
    r.add_argument("--old")
    r.add_argument("--new")
    r.add_argument("--old-file")
    r.add_argument("--new-file")
    r.add_argument("--count", default="1", help="N, >=N, or any (default 1)")
    r.add_argument("--dry-run", action="store_true")
    _add_write_flags(r)
    r.set_defaults(fn=op_replace)

    j = sub.add_parser("json-set", aliases=["set"])
    j.add_argument("file")
    j.add_argument("key")
    j.add_argument("value")
    j.add_argument("--type", dest="type_name", default="auto", choices=["auto", "str", "int", "bool", "float"])
    j.add_argument("--dry-run", action="store_true")
    _add_write_flags(j)
    j.set_defaults(fn=op_json_set)

    ts = sub.add_parser("toml-set")
    ts.add_argument("file")
    ts.add_argument("key")
    ts.add_argument("value")
    ts.add_argument("--type", dest="type_name", default="auto", choices=["auto", "str", "int", "bool", "float"])
    ts.add_argument("--dry-run", action="store_true")
    _add_write_flags(ts)
    ts.set_defaults(fn=op_toml_set)

    es = sub.add_parser("env-set")
    es.add_argument("file")
    es.add_argument("key")
    es.add_argument("value")
    es.add_argument("--type", dest="type_name", default="auto", choices=["auto", "str", "int", "bool", "float"])
    es.add_argument("--dry-run", action="store_true")
    _add_write_flags(es)
    es.set_defaults(fn=op_env_set)

    dl = sub.add_parser("delete")
    dl.add_argument("file")
    _add_write_flags(dl)
    dl.set_defaults(fn=op_delete)

    rn = sub.add_parser("rename")
    rn.add_argument("from_path")
    rn.add_argument("to_path")
    _add_hash_flags(rn)
    rn.set_defaults(fn=op_rename)

    b = sub.add_parser("batch")
    b.add_argument("file", nargs="?", default=None, help="legacy single-file batch only")
    b.add_argument("--ops", required=True, help="payload JSON file, or - for stdin")
    b.add_argument("--mode", choices=["sequential", "parallel"], default="sequential")
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--no-diff", action="store_true")
    b.add_argument("--full", action="store_true", help="do not elide long diff lines")
    _add_write_flags(b)
    b.set_defaults(fn=op_batch)

    c = sub.add_parser("check")
    c.add_argument("files", nargs="+")
    c.set_defaults(fn=op_check)

    rd = sub.add_parser("read")
    rd.add_argument("file")
    rd.add_argument("--head", type=int)
    rd.add_argument("--tail", type=int)
    rd.add_argument("--lines", help="A-B 1-based inclusive")
    rd.add_argument("--full", action="store_true")
    rd.set_defaults(fn=op_read)

    g = sub.add_parser("grep")
    g.add_argument("pattern")
    g.add_argument("files", nargs="+")
    g.add_argument("-i", "--ignore-case", "--case-insensitive", dest="ignore_case", action="store_true")
    g.add_argument("--full", action="store_true")
    g.add_argument("--max", type=int, default=200)
    g.add_argument("--max-matches", dest="max", type=int, default=200)
    g.add_argument("--glob", default=None, help="fnmatch on file name or walked-root-relative path")
    g.set_defaults(fn=op_grep)

    gl = sub.add_parser("glob")
    gl.add_argument("patterns", nargs="+")
    gl.add_argument("--root", default=".")
    gl.set_defaults(fn=op_glob)

    rxp = sub.add_parser("regex")
    rxp.add_argument("file")
    rxp.add_argument("pattern_repl", nargs="*", help="PATTERN REPL (positional form)")
    rxp.add_argument("--pattern", default=None)
    rxp.add_argument("--repl", "--new", dest="repl", default=None)
    rxp.add_argument("--count", default="1", help="N, >=N, or any (default 1)")
    rxp.add_argument("--dry-run", action="store_true")
    _add_write_flags(rxp)
    rxp.set_defaults(fn=op_regex)

    hh = sub.add_parser("hash")
    hh.add_argument("files", nargs="+")
    hh.set_defaults(fn=op_hash)

    ex = sub.add_parser("exec")
    ex.add_argument("--ops", required=True, help="JSON list or JSONL ops file, or - for stdin")
    ex.add_argument("--mode", choices=["sequential", "parallel"], default="sequential")
    ex.add_argument("--workers", type=int, default=8)
    ex.add_argument("--continue-on-error", action="store_true")
    ex.set_defaults(fn=op_exec)

    sv = sub.add_parser("serve")
    sv.set_defaults(fn=op_serve)

    args = p.parse_args(argv)
    import json

    try:
        return args.fn(args)
    except FileNotFoundError as e:
        return fail(str(e))
    except json.JSONDecodeError as e:
        return fail(f"JSON parse error, file untouched: {e}")
    except OpError as e:
        return fail(str(e))
    except OSError as e:
        return fail(str(e))
    except UnicodeDecodeError as e:
        return fail(_clean_decode_msg(e))

