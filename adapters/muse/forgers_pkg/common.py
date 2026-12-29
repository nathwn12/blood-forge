#!/usr/bin/env python3
"""BOM-proof atomic editor (edit-gauntlet SPEC implementation, Python).

Guarantees: UTF-8 output without BOM (reading strips BOM), per-file
newline preservation, atomic writes (temp file in same directory +
rename, no temp leftovers), .pre-edit.bak backups unless disabled,
JSON parse-check before any write, count and hash guards that leave
the target byte-identical on failure. Batch validates every op in
memory first (all-or-nothing across files) and prints a unified diff
per changed file. Serve is JSONL on stdin/stdout (async pool allowed).
"""
import os
import sys

# Heavy stdlib modules (argparse, difflib, hashlib, json, re, tempfile) are
# imported lazily inside the branches that need them: measured on this host,
# importing all of them at startup cost tens of ms per cold invocation
# (tempfile alone measured ~27ms over the `python -c pass` floor).

ENC = "utf-8"
BOM = b"\xef\xbb\xbf"
_UTF16_LE_BOM = b"\xff\xfe"
_UTF16_BE_BOM = b"\xfe\xff"
WRITE_OPS = ("replace", "json-set", "write", "append", "toml-set", "env-set", "regex")


class OpError(Exception):
    pass


class _CliError(Exception):
    """Command-line parse failure: main() reports it via fail() (rc 2)."""


def sniff_encoding(raw):
    if raw.startswith(_UTF16_LE_BOM):
        return "utf-16-le"
    if raw.startswith(_UTF16_BE_BOM):
        return "utf-16-be"
    if raw.startswith(BOM):
        return "utf-8"
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        if b"\x00" in raw[:8192]:
            return "utf-8"
        return "latin-1"
    return "utf-8"


def has_bom(raw):
    return raw.startswith(BOM) or raw.startswith(_UTF16_LE_BOM) or raw.startswith(_UTF16_BE_BOM)


def decode_raw(raw, enc=None):
    if enc is None:
        enc = sniff_encoding(raw)
    if enc == "utf-16-le":
        body = raw[len(_UTF16_LE_BOM):] if raw.startswith(_UTF16_LE_BOM) else raw
        return body.decode("utf-16-le"), enc
    if enc == "utf-16-be":
        body = raw[len(_UTF16_BE_BOM):] if raw.startswith(_UTF16_BE_BOM) else raw
        return body.decode("utf-16-be"), enc
    if enc == "latin-1":
        return raw.decode("latin-1"), enc
    body = raw[len(BOM):] if raw.startswith(BOM) else raw
    return body.decode("utf-8"), enc


def _clean_decode_msg(exc):
    enc = str(getattr(exc, "encoding", "") or "").lower()
    if enc.startswith("latin"):
        return "cannot encode as latin-1 text"
    if enc.startswith("utf-16") or enc.startswith("utf16"):
        return "cannot decode as utf-16 text"
    return "cannot decode as utf-8 text"


def decode_once(raw):
    """Single-decode sniff+decode: (text, enc). Raises UnicodeDecodeError
    exactly where sniff_encoding reports utf-8/utf-16 and decode_raw
    would fail (BOM8-invalid body, NUL8k-invalid, truncated UTF-16)."""
    if raw.startswith(_UTF16_LE_BOM):
        return raw[len(_UTF16_LE_BOM):].decode("utf-16-le"), "utf-16-le"
    if raw.startswith(_UTF16_BE_BOM):
        return raw[len(_UTF16_BE_BOM):].decode("utf-16-be"), "utf-16-be"
    if raw.startswith(BOM):
        return decode_raw(raw, "utf-8")
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        if b"\x00" in raw[:8192]:
            raise
        return raw.decode("latin-1"), "latin-1"


def _decode_fail_msg(raw, path):
    if raw.startswith(_UTF16_LE_BOM) or raw.startswith(_UTF16_BE_BOM):
        return f"{path}: cannot decode as utf-16 text"
    return f"{path}: cannot decode as utf-8 text"


def decode_strict(raw, path):
    try:
        return decode_once(raw)
    except UnicodeDecodeError:
        raise OpError(_decode_fail_msg(raw, path))


def encode_text(text, enc):
    if text.startswith("\ufeff"):
        text = text[1:]
    if enc == "utf-16-le":
        return _UTF16_LE_BOM + text.encode("utf-16-le")
    if enc == "utf-16-be":
        return _UTF16_BE_BOM + text.encode("utf-16-be")
    if enc == "latin-1":
        try:
            return text.encode("latin-1")
        except UnicodeEncodeError:
            raise OpError("cannot encode as latin-1 text")
    return text.encode("utf-8")


def decode_clean(raw, path):
    try:
        text, enc = decode_once(raw)
    except UnicodeDecodeError:
        if not (raw.startswith(_UTF16_LE_BOM) or raw.startswith(_UTF16_BE_BOM)) and b"\x00" in raw[:8192]:
            raise OpError(f"{path}: binary file (refusing to decode as text)")
        raise OpError(_decode_fail_msg(raw, path))
    if enc == "utf-8" and b"\x00" in raw[:8192]:
        raise OpError(f"{path}: binary file (refusing to decode as text)")
    if enc.startswith("utf-16") and "\x00" in text:
        raise OpError(f"{path}: binary file (refusing to decode as text)")
    return text, enc


def read_text(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    text, _enc = decode_strict(raw, path)
    return text, raw


def dominant_nl(text):
    # Equivalent to '"\r\n" in text' but the find("\r") scan is much
    # faster on multi-MB text; step across rare lone CRs.
    i = text.find("\r")
    while i >= 0:
        if text[i + 1:i + 2] == "\n":
            return "\r\n"
        i = text.find("\r", i + 1)
    return "\n"


def to_file_nl(fragment, nl):
    f = fragment.replace("\r\n", "\n").replace("\r", "\n")
    return f.replace("\n", nl) if nl == "\r\n" else f


_sha256_impl = None


def sha256_hex(raw):
    global _sha256_impl
    if _sha256_impl is None:
        try:
            from _hashlib import openssl_sha256 as _f
        except ImportError:
            import hashlib as _h

            _f = _h.sha256
        _sha256_impl = _f
    return _sha256_impl(raw).hexdigest()


_LOCK_THREAD_LOCKS = {}
_LOCK_THREAD_GUARD = None
_LOCK_MOD = None
_LOCK_DIR_READY = False


def _lock_dir():
    base = os.environ.get("TEMP") or os.environ.get("TMP") or os.environ.get("TMPDIR")
    if not base:
        base = "/tmp" if os.name != "nt" else os.path.abspath(".")
    return os.path.join(base, "forgers-locks")


_LOCK_SHA = None


def _lock_key(path):
    global _LOCK_SHA
    ap = os.path.abspath(path)
    if os.name == "nt":
        ap = os.path.normcase(ap)
    raw = os.fsencode(ap)
    if _LOCK_SHA is None:
        try:
            from _sha2 import sha256 as _sha2_fn
        except ImportError:
            _sha2_fn = None
        if _sha2_fn is not None:
            _LOCK_SHA = lambda b: _sha2_fn(b).hexdigest()
        else:
            _LOCK_SHA = sha256_hex
    return _LOCK_SHA(raw)


def _lock_offset(key):
    return int(key[:12], 16) + 1


def _lock_file():
    global _LOCK_DIR_READY
    d = _lock_dir()
    if not _LOCK_DIR_READY:
        os.makedirs(d, exist_ok=True)
        _LOCK_DIR_READY = True
    return os.path.join(d, "targets.lock")


def _os_lock(fd, key):
    global _LOCK_MOD
    if _LOCK_MOD is None:
        if os.name == "nt":
            import msvcrt

            _LOCK_MOD = msvcrt
        else:
            import fcntl

            _LOCK_MOD = fcntl
    mod = _LOCK_MOD
    off = _lock_offset(key)
    if os.name == "nt":
        import time

        deadline = time.monotonic() + 60.0
        delay = 0.001
        while True:
            os.lseek(fd, off, os.SEEK_SET)
            try:
                mod.locking(fd, mod.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise OpError(f"{key[:12]}: timed out waiting for file lock")
                time.sleep(delay)
                if delay < 0.008:
                    delay *= 2
    else:
        mod.lockf(fd, mod.LOCK_EX, 1, off)


def _os_unlock(fd, key):
    mod = _LOCK_MOD
    if mod is None:
        return
    off = _lock_offset(key)
    if os.name == "nt":
        os.lseek(fd, off, os.SEEK_SET)
        mod.locking(fd, mod.LK_UNLCK, 1)
    else:
        mod.lockf(fd, mod.LOCK_UN, 1, off)


class _PathLocks:
    """Cross-process exclusive locks serializing read-modify-write per target.

    Each target maps to one byte of a shared lock file under
    %TEMP%/forgers-locks at offset (first 48 bits of sha256 of the
    normcased absolute target path) + 1, held with an OS byte-range lock.
    The OS drops the lock when the process exits or is killed, so no stale
    lock can remain. Multiple paths are acquired in sorted key order (no
    deadlock); threads inside one process take a per-key mutex first because
    Windows locks are per-process.
    """

    __slots__ = ("_keys", "_tls", "_fd", "_locked")

    def __init__(self, paths):
        self._keys = sorted({_lock_key(p) for p in paths if p is not None})
        self._tls = []
        self._fd = None
        self._locked = []

    def __enter__(self):
        if not self._keys:
            return self
        global _LOCK_THREAD_GUARD
        th = sys.modules.get("threading")
        try:
            if th is not None and th.active_count() > 1:
                if _LOCK_THREAD_GUARD is None:
                    _LOCK_THREAD_GUARD = th.Lock()
                for key in self._keys:
                    with _LOCK_THREAD_GUARD:
                        tl = _LOCK_THREAD_LOCKS.get(key)
                        if tl is None:
                            tl = _LOCK_THREAD_LOCKS[key] = th.Lock()
                    tl.acquire()
                    self._tls.append(tl)
            fd = os.open(_lock_file(), os.O_RDWR | os.O_CREAT, 0o666)
            self._fd = fd
            for key in self._keys:
                _os_lock(fd, key)
                self._locked.append(key)
        except BaseException:
            self._release()
            raise
        return self

    def _release(self):
        fd = self._fd
        if fd is not None:
            self._fd = None
            while self._locked:
                key = self._locked.pop()
                try:
                    _os_unlock(fd, key)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass
        while self._tls:
            self._tls.pop().release()

    def __exit__(self, exc_type, exc, tb):
        self._release()
        return False


def _mkstemp(dir_path):
    # tempfile.mkstemp equivalent (same naming scheme) without importing
    # tempfile, whose import cost ~27ms over the interpreter floor here.
    for _ in range(100):
        candidate = os.path.join(dir_path, f".edit-{os.getpid()}-{os.urandom(6).hex()}.tmp")
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        return fd, candidate
    raise OSError("cannot create temp file")


def _strip_jsonc(text):
    """Strict-JSON view of JSONC text: comments removed, trailing commas dropped.

    Strings are copied verbatim (comment markers inside strings survive).
    Used only to parse-check JSONC; the stored bytes keep their comments.
    """
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == '"':
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
        else:
            out.append(c)
            i += 1
    stripped = "".join(out)
    out = []
    i = 0
    n = len(stripped)
    while i < n:
        c = stripped[i]
        if c == '"':
            j = i + 1
            while j < n:
                if stripped[j] == "\\":
                    j += 2
                    continue
                if stripped[j] == '"':
                    j += 1
                    break
                j += 1
            out.append(stripped[i:j])
            i = j
        elif c == ",":
            j = i + 1
            while j < n and stripped[j] in " \t\r\n":
                j += 1
            if j < n and stripped[j] in "}]":
                i += 1
            else:
                out.append(c)
                i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def frag_text(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    text, _enc = decode_strict(raw, path)
    return text


PROG = "edit.py"


def fail(msg):
    print(f"{PROG}: error: {msg}", file=sys.stderr)
    return 2


def _write_stdout(text):
    # Write LF-terminated bytes directly: sys.stdout text mode on Windows
    # translates "\n" to CRLF, which makes batch diffs unapplyable by git.
    data = text.encode("utf-8") if isinstance(text, str) else text
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        try:
            buf.write(data)
            buf.flush()
            return
        except Exception:
            pass
    sys.stdout.write(data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else text)
    sys.stdout.flush()


def parse_count(spec):
    if spec is None:
        return ("eq", 1)
    if isinstance(spec, bool):
        raise OpError(f"invalid count spec {spec!r}")
    if isinstance(spec, int):
        return ("eq", spec)
    s = str(spec).strip()
    if s.lower() == "any":
        return ("any", 0)
    if s.startswith(">="):
        return ("min", int(s[2:].strip()))
    return ("eq", int(s))


def count_ok(found, spec):
    kind, n = spec
    if kind == "any":
        return True
    if kind == "min":
        return found >= n
    return found == n


_INT_RE = None
_FLOAT_RE = None


def parse_value(raw, type_name):
    """SPEC auto: true/false->bool, integer->int, float->float, null->null, else str."""
    global _INT_RE, _FLOAT_RE

    type_name = type_name or "auto"
    if not isinstance(raw, str):
        if type_name == "str":
            if isinstance(raw, bool):
                return "true" if raw else "false"
            if raw is None:
                return "null"
            return str(raw)
        if type_name == "int":
            return int(raw)
        if type_name == "float":
            return float(raw)
        if type_name == "bool":
            return bool(raw)
        return raw
    if type_name == "str":
        return raw
    low = raw.lower()
    if type_name == "bool":
        if low in ("true", "1"):
            return True
        if low in ("false", "0"):
            return False
        raise OpError(f"invalid bool value {raw!r}")
    if type_name == "int":
        return int(raw)
    if type_name == "float":
        return float(raw)
    # auto
    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None
    if _INT_RE is None:
        import re as _re

        _INT_RE = _re.compile(r"^[+-]?\d+$")
        _FLOAT_RE = _re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
    if _INT_RE.match(raw):
        return int(raw)
    if _FLOAT_RE.match(raw) and ("." in raw or "e" in low):
        return float(raw)
    return raw


def _json_path_exists(obj, keys):
    cur = obj
    for seg in keys:
        if isinstance(cur, dict):
            if seg not in cur:
                return False
            cur = cur[seg]
        elif isinstance(cur, list):
            if not str(seg).isdigit():
                return False
            idx = int(seg)
            if idx >= len(cur):
                return False
            cur = cur[idx]
        else:
            return False
    return True


def _json_skip_ws(text, i):
    # Whitespace plus JSONC comments (// and /* */) between tokens. Strict
    # JSON contains neither, so this is a no-op for plain JSON spans.
    n = len(text)
    while i < n:
        if text[i] in " \t\r\n":
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        break
    return i


def _json_value_end(text, i):
    n = len(text)
    if i >= n:
        raise ValueError("unexpected end of JSON")
    c = text[i]
    if c == '"':
        i += 1
        while i < n:
            ch = text[i]
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                return i + 1
            i += 1
        raise ValueError("unterminated string")
    if c in "{[":
        depth = 0
        while i < n:
            ch = text[i]
            if ch == '"':
                i = _json_value_end(text, i)
                continue
            if text.startswith("//", i):
                j = text.find("\n", i)
                i = n if j == -1 else j
                continue
            if text.startswith("/*", i):
                j = text.find("*/", i + 2)
                i = n if j == -1 else j + 2
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
        raise ValueError("unterminated container")
    j = i
    while (
        j < n
        and text[j] not in " \t\r\n,}]"
        and not text.startswith("//", j)
        and not text.startswith("/*", j)
    ):
        j += 1
    return j


def _json_find_span(text, keys):
    """Locate (start,end) of the value for dotted keys in raw JSON text.

    Scanner respects strings/escapes and bracket nesting. For duplicate
    object keys the last occurrence wins, matching json.loads semantics.
    Returns None when the path cannot be located in the text.
    """
    try:
        import json as _json

        pos = _json_skip_ws(text, 0)
        if pos >= len(text) or text[pos] not in "{[":
            return None
        cur = pos
        for seg_index, seg in enumerate(keys):
            last = seg_index == len(keys) - 1
            if text[cur] == "{":
                i = _json_skip_ws(text, cur + 1)
                if i < len(text) and text[i] == "}":
                    return None
                found = None
                while i < len(text):
                    i = _json_skip_ws(text, i)
                    if i < len(text) and text[i] == "}":
                        break
                    if i >= len(text) or text[i] != '"':
                        return None
                    ks = i
                    ke = _json_value_end(text, i)
                    try:
                        kstr = _json.loads(text[ks:ke])
                    except Exception:
                        return None
                    i = _json_skip_ws(text, ke)
                    if i >= len(text) or text[i] != ":":
                        return None
                    i = _json_skip_ws(text, i + 1)
                    vs = i
                    ve = _json_value_end(text, i)
                    if kstr == seg:
                        found = (vs, ve)
                    i = _json_skip_ws(text, ve)
                    if i < len(text) and text[i] == ",":
                        i += 1
                        continue
                    if i < len(text) and text[i] == "}":
                        break
                    return None
                if found is None:
                    return None
                if last:
                    return found
                cur = found[0]
                if cur >= len(text) or text[cur] not in "{[":
                    return None
            elif text[cur] == "[":
                if not str(seg).isdigit():
                    return None
                want = int(seg)
                i = _json_skip_ws(text, cur + 1)
                if i < len(text) and text[i] == "]":
                    return None
                found = None
                idx = 0
                while i < len(text):
                    i = _json_skip_ws(text, i)
                    if i < len(text) and text[i] == "]":
                        break
                    vs = i
                    ve = _json_value_end(text, i)
                    if idx == want:
                        found = (vs, ve)
                        break
                    i = _json_skip_ws(text, ve)
                    if i < len(text) and text[i] == ",":
                        i += 1
                        idx += 1
                        continue
                    return None
                if found is None:
                    return None
                if last:
                    return found
                cur = found[0]
                if cur >= len(text) or text[cur] not in "{[":
                    return None
            else:
                return None
        return None
    except Exception:
        return None


