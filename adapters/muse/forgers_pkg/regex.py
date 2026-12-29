import os
import sys
from forgers_pkg.common import (BOM, OpError, _UTF16_BE_BOM, _UTF16_LE_BOM, _write_stdout, count_ok, decode_once, to_file_nl)
from forgers_pkg.glob import (_walk_files_rel)
from forgers_pkg.read import (_elide_line, _exotic_breaks_present)

def _compile_regex(pattern):
    import re

    try:
        return re.compile(_translate_re_backrefs(pattern))
    except re.error as e:
        raise OpError(f"unsupported regex construct: {e}")


def _parse_repl_tokens(repl, rx):
    tokens = []
    lit = []
    i = 0
    n = len(repl)

    def flush():
        if lit:
            tokens.append(("lit", "".join(lit)))
            lit.clear()

    while i < n:
        c = repl[i]
        if c != "\\":
            lit.append(c)
            i += 1
            continue
        if i + 1 >= n:
            raise OpError("unsupported regex construct: trailing backslash")
        nxt = repl[i + 1]
        if nxt == "\\":
            lit.append("\\")
            i += 2
            continue
        if nxt in "123456789":
            g = int(nxt)
            if g > rx.groups:
                raise OpError(f"unsupported regex construct: \\{g}")
            flush()
            tokens.append(("group", g))
            i += 2
            continue
        if nxt == "g":
            if i + 2 < n and repl[i + 2] == "<":
                j = repl.find(">", i + 3)
                if j == -1:
                    raise OpError("unsupported regex construct: \\g<")
                name = repl[i + 3:j]
                if name.isdigit():
                    g = int(name)
                    if g > rx.groups:
                        raise OpError(f"unsupported regex construct: \\g<{name}>")
                    flush()
                    tokens.append(("group", g))
                elif name in rx.groupindex:
                    flush()
                    tokens.append(("name", name))
                else:
                    raise OpError(f"unsupported regex construct: \\g<{name}>")
                i = j + 1
                continue
            raise OpError("unsupported regex construct: \\g")
        raise OpError(f"unsupported regex construct: \\{nxt}")
    flush()
    return tokens


def apply_regex(text, pattern, repl, count_spec, nl):
    if pattern is None or repl is None:
        raise OpError("regex needs pattern and new")
    if not isinstance(pattern, str):
        pattern = str(pattern)
    if not isinstance(repl, str):
        repl = str(repl)
    if pattern == "":
        raise OpError("regex: pattern must not be empty")
    pat = to_file_nl(pattern, nl)
    repl_t = to_file_nl(repl, nl)
    rx = _compile_regex(pat)
    tokens = _parse_repl_tokens(repl_t, rx)

    def _fn(m):
        parts = []
        for kind, val in tokens:
            if kind == "lit":
                parts.append(val)
            else:
                got = m.group(val)
                parts.append(got if got is not None else "")
        return "".join(parts)

    if len(tokens) == 1 and tokens[0][0] == "lit" and "\\" not in tokens[0][1]:
        cur, made = rx.subn(tokens[0][1], text)
    else:
        cur, made = rx.subn(_fn, text)
    if not count_ok(made, count_spec):
        kind, n = count_spec
        want = "any" if kind == "any" else (f">={n}" if kind == "min" else str(n))
        raise OpError(f"count guard failed (expected {want}, found {made})")
    return cur, made


def _re_bytes_ok(pattern):
    """Conservative allowlist for whole-content bytes-regex grep: no anchors,
    no boundary/space classes, no lookarounds, no DOTALL/MULTILINE flags, no
    literal newline/carriage-return in the pattern. Anything else falls back
    to the per-line str oracle."""
    if not pattern.isascii() or "\n" in pattern or "\r" in pattern:
        return False
    i = 0
    n = len(pattern)
    in_class = False
    while i < n:
        c = pattern[i]
        if c == "\\":
            if i + 1 >= n:
                return False
            nxt = pattern[i + 1]
            if nxt in "AZbBsSnrN":
                return False
            if nxt == "x" and pattern[i + 2:i + 4].lower() in ("0a", "0d"):
                return False
            i += 2
            continue
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif not in_class and c in "^$":
            return False
        elif not in_class and c == "(" and pattern[i + 1:i + 2] == "?":
            nxt = pattern[i + 2:i + 3]
            if nxt in ("=", "!", "("):
                return False
            if nxt == "<" and pattern[i + 3:i + 4] in ("=", "!"):
                return False
            if nxt == "#":
                return False
            if nxt not in ("P", ":"):
                j = i + 2
                flags = []
                while j < n and pattern[j] not in ":)":
                    flags.append(pattern[j])
                    j += 1
                flags = "".join(flags)
                if "s" in flags or "m" in flags or "(" in flags:
                    return False
        i += 1
    return True


_RE_BYTES_CACHE = {}


def _bytes_rx(pat, icase):
    key = (pat, icase)
    r = _RE_BYTES_CACHE.get(key)
    if r is None:
        import re

        r = re.compile(pat.encode("ascii"), re.IGNORECASE if icase else 0)
        if len(_RE_BYTES_CACHE) < 64:
            _RE_BYTES_CACHE[key] = r
    return r


_O_BINARY = getattr(os, "O_BINARY", 0)


def _read_file_raw(path):
    # os.open + os.read skips Python's buffered-file object setup; on a tree
    # of hundreds of small files (grep -r) that overhead dominated the scan.
    fd = os.open(path, os.O_RDONLY | _O_BINARY)
    try:
        first = os.read(fd, 262144)
        if len(first) < 262144:
            return first
        # Large file: rewind and read it in one fstat-sized syscall so a
        # whole-file grep does not pay a chunked-read + join copy.
        remaining = os.fstat(fd).st_size
        os.lseek(fd, 0, 0)
        b = os.read(fd, remaining)
        chunks = [b]
        while True:
            b = os.read(fd, 4194304)
            if not b:
                break
            chunks.append(b)
        return chunks[0] if len(chunks) == 1 else b"".join(chunks)
    finally:
        os.close(fd)


def _grep_scan(args):
    path, rx, needle, max_hits, fast_read = args
    try:
        if fast_read:
            raw = _read_file_raw(path)
        else:
            with open(path, "rb") as fh:
                raw = fh.read()
    except OSError:
        return [], []
    if needle is not None and needle.isascii() and "\n" not in needle and "\r" not in needle \
            and not raw.startswith(_UTF16_LE_BOM) and not raw.startswith(_UTF16_BE_BOM) \
            and not raw.startswith(BOM) and b"\x00" not in raw[:8192] \
            and not _exotic_breaks_present(raw):
        if not raw:
            return [], []
        nb = needle.encode("ascii")
        hits = []
        n = len(raw)
        pos = 0
        counted_to = 0
        line_no = 1
        while pos <= n:
            idx = raw.find(nb, pos)
            if idx < 0 or idx >= n:
                break
            line_no += raw.count(b"\n", counted_to, idx)
            counted_to = idx
            ls = raw.rfind(b"\n", 0, idx) + 1
            le = raw.find(b"\n", idx)
            if le < 0:
                le = n
            lb = raw[ls:le]
            try:
                line = lb.decode("utf-8")
            except UnicodeDecodeError:
                line = lb.decode("latin-1")
            hits.append((path, line_no, line))
            if len(hits) >= max_hits:
                break
            pos = le + 1
        return hits, []
    if rx is not None:
        pat = rx.pattern
        if pat.isascii() and _re_bytes_ok(pat) and raw.isascii() \
                and not raw.startswith(_UTF16_LE_BOM) and not raw.startswith(_UTF16_BE_BOM) \
                and not raw.startswith(BOM) and b"\x00" not in raw[:8192] \
                and raw.count(b"\r") == raw.count(b"\r\n") \
                and not _exotic_breaks_present(raw, include_cr=False):
            import re as _re

            try:
                rxb = _bytes_rx(pat, bool(rx.flags & _re.IGNORECASE))
            except _re.error:
                rxb = None
            if rxb is not None:
                hits = []
                counted_to = 0
                breaks = 0
                last_line = 0
                n = len(raw)
                fell_back = False
                for m in rxb.finditer(raw):
                    g = m.group()
                    if b"\n" in g or b"\r" in g:
                        fell_back = True
                        break
                    s = m.start()
                    breaks += raw.count(b"\n", counted_to, s)
                    counted_to = s
                    ln = breaks + 1
                    if ln == last_line:
                        continue
                    ls = raw.rfind(b"\n", 0, s) + 1
                    if ls >= n:
                        continue
                    le = raw.find(b"\n", s)
                    if le < 0:
                        le = n
                    lb = raw[ls:le]
                    if lb.endswith(b"\r"):
                        lb = lb[:-1]
                    hits.append((path, ln, lb.decode("ascii")))
                    last_line = ln
                    if len(hits) >= max_hits:
                        break
                if not fell_back:
                    return hits, []
    try:
        text, enc = decode_once(raw)
    except UnicodeDecodeError:
        return [], [path]
    if enc == "utf-8":
        if b"\x00" in raw[:8192]:
            return [], [path]
    elif enc != "latin-1":
        if "\x00" in text:
            return [], [path]
    hits = []
    for i, line in enumerate(text.splitlines(), 1):
        if (needle in line) if needle is not None else rx.search(line):
            hits.append((path, i, line))
            if len(hits) >= max_hits:
                break
    return hits, []


def _translate_re_backrefs(pattern):
    # Python re has \1..\9 but no \k<name> / \k'name' spellings; translate
    # those to (?P=name) outside character classes. Escaped pairs (including
    # a literal backslash) pass through untouched.
    out = []
    i = 0
    n = len(pattern)
    in_class = False
    while i < n:
        c = pattern[i]
        if c == "\\" and i + 1 < n:
            nxt = pattern[i + 1]
            if not in_class and nxt == "k" and i + 2 < n and pattern[i + 2] in "<'":
                close = ">" if pattern[i + 2] == "<" else "'"
                j = pattern.find(close, i + 3)
                if j != -1:
                    name = pattern[i + 3:j]
                    if name.isidentifier():
                        out.append(f"(?P={name})")
                        i = j + 1
                        continue
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if c == "[" and not in_class:
            in_class = True
        elif c == "]" and in_class:
            in_class = False
        out.append(c)
        i += 1
    return "".join(out)


def _expand_grep_paths(paths, glob_pat=None):
    import fnmatch
    import re

    out = []
    g_lower = str(glob_pat).lower() if glob_pat else None
    g_re = re.compile(fnmatch.translate(g_lower)) if g_lower is not None else None
    for p in paths:
        sp = str(p)
        if os.path.isdir(sp):
            if os.path.basename(os.path.normpath(sp)).lower() == ".git":
                continue
            collected = []
            for full, rel in _walk_files_rel(sp):
                collected.append((rel, full, os.path.basename(full)))
            collected.sort(key=lambda t: t[0])
            for rel, full, fn in collected:
                if g_re is not None and not (
                    g_re.match(fn.lower()) is not None
                    or g_re.match(rel.lower()) is not None
                ):
                    continue
                out.append(full)
        else:
            out.append(sp)
    return out


def _grep_scan_parallel(jobs):
    """Scan files on a few raw worker threads. Whole-file scans are I/O
    bound (open/read per file), so contiguous slices go to each worker;
    using _thread directly avoids importing concurrent.futures/logging,
    which cost more than the scans on a grep -r of small files."""
    import _thread

    n = len(jobs)
    workers = 8 if n < 64 else 16
    if workers > n:
        workers = n
    step = (n + workers - 1) // workers
    parts = [(i, i + step if i + step < n else n) for i in range(0, n, step)]
    results = [None] * n
    err = [None]
    lock = _thread.allocate_lock()
    remaining = [len(parts)]

    def run(start, stop):
        try:
            r = [_grep_scan(j) for j in jobs[start:stop]]
        except BaseException as e:
            lock.acquire()
            if err[0] is None:
                err[0] = e
            lock.release()
        else:
            lock.acquire()
            results[start:stop] = r
            lock.release()
        lock.acquire()
        remaining[0] -= 1
        lock.release()

    started = 0
    for start, stop in parts:
        try:
            _thread.start_new_thread(run, (start, stop))
            started += 1
        except Exception:
            break
    for start, stop in parts[started:]:
        run(start, stop)
    while True:
        lock.acquire()
        done = remaining[0] <= 0
        lock.release()
        if done:
            break
        import time

        time.sleep(0.0002)
    if err[0] is not None:
        raise err[0]
    return results


def core_grep(pattern, files, ignore_case=False, max_matches=200, full=False, glob_pat=None):
    pat = str(pattern)
    # Literal fast path: a pattern with no regex metacharacters (and no
    # case folding, whose Unicode semantics differ from str casing) is a
    # plain substring search; it never imports re.
    _META = ".^$*+?{}[]|()\\"
    needle = pat if (not ignore_case and not any(c in _META for c in pat)) else None
    rx = None
    if needle is None:
        import re

        try:
            rx = re.compile(_translate_re_backrefs(pat), re.IGNORECASE if ignore_case else 0)
        except re.error as e:
            raise OpError(f"unsupported regex construct: {e}")
    files = _expand_grep_paths(list(files), glob_pat)
    max_matches = int(max_matches)
    cap = max_matches if max_matches > 0 else None
    per_file = (cap + 1) if cap is not None else float("inf")
    fast_read = len(files) >= 4
    jobs = [(p, rx, needle, per_file, fast_read) for p in files]
    skipped = []
    if len(files) >= 4:
        results = _grep_scan_parallel(jobs)
    else:
        results = [_grep_scan(j) for j in jobs]
    out = []
    truncated = False
    for hits, skip in results:
        skipped.extend(skip)
        for p, i, line in hits:
            if cap is not None and len(out) >= cap:
                truncated = True
                continue
            content = line if full else _elide_line(line)
            out.append(f"{p}:{i}:{content}")
    return "\n".join(out), len(out), skipped, truncated


def op_grep(args):
    out, count, skipped, truncated = core_grep(
        args.pattern, args.files, args.ignore_case, args.max,
        full=getattr(args, "full", False), glob_pat=getattr(args, "glob", None),
    )
    if out:
        _write_stdout(out + "\n")
    for p in skipped:
        print(f"edit.py: skipped binary {p}", file=sys.stderr)
    if truncated:
        cap_n = int(args.max) if getattr(args, "max", None) else 200
        print(f"# grep capped at {cap_n} matches (use --max=0 for all matches)", file=sys.stderr)
    return 0 if count else 1


