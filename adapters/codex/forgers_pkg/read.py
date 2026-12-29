import os
import sys
from forgers_pkg.common import (BOM, OpError, _UTF16_BE_BOM, _UTF16_LE_BOM, _strip_jsonc, _write_stdout, decode_clean, decode_once, fail, has_bom, sha256_hex)

def check_json(path, text):
    if path.lower().endswith(".json"):
        import json

        try:
            json.loads(text)
        except json.JSONDecodeError as e:
            try:
                json.loads(_strip_jsonc(text))
                return
            except Exception:
                pass
            raise OpError(f"{path}: invalid JSON ({e.msg} line {e.lineno} col {e.colno})")


def core_check(files):
    lines = []
    bad = 0
    for path in files:
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as e:
            lines.append(f"{path}: ERROR {e}")
            bad += 1
            continue
        bom = has_bom(raw)
        try:
            text, enc = decode_once(raw)
            decodable = True
        except UnicodeDecodeError:
            text = None
            enc = "utf-8"
            decodable = False
        if decodable:
            nl = "CRLF" if "\r\n" in text else "LF"
        else:
            nl = "CRLF" if b"\r\n" in raw else "LF"
        js = "-"
        if decodable and enc != "latin-1" and path.lower().endswith(".json"):
            import json

            try:
                json.loads(text)
                js = "ok"
            except json.JSONDecodeError:
                js = "INVALID"
                bad += 1
        if bom:
            bad += 1
        lines.append(
            f"{path}: bytes={len(raw)} bom={'true' if bom else 'false'} "
            f"nl={nl} json={js} sha256={sha256_hex(raw)[:12]}"
        )
    return "\n".join(lines), bad


def _elide_line(line):
    if len(line) > 200:
        return line[:200] + f"...[+{len(line) - 200} chars]"
    return line


def _core_read_whole(path, head=None, tail=None, lines=None, full=False, meta=None):
    with open(path, "rb") as fh:
        raw = fh.read()
    text, _enc = decode_clean(raw, path)
    ls = text.splitlines()
    if meta is not None:
        meta["sha256"] = sha256_hex(raw)
        meta["raw_len"] = len(raw)
        meta["line_count"] = len(ls)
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
    if not full:
        ls = [_elide_line(line) for line in ls]
    return "\n".join(ls) + ("\n" if ls else "")


class _ReadFallback(Exception):
    """Windowed streaming cannot prove whole-file equivalence; use whole read."""


def _read_header_guard(fh, path):
    """First-8KB guard shared by streaming reads (mirrors decode_clean tiers)."""
    fh.seek(0)
    head8 = fh.read(8192)
    if head8.startswith(_UTF16_LE_BOM) or head8.startswith(_UTF16_BE_BOM):
        raise _ReadFallback
    if b"\x00" in head8:
        raise OpError(f"{path}: binary file (refusing to decode as text)")
    fh.seek(0)


def _decode_window(data):
    if data.startswith(BOM):
        data = data[len(BOM):]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise _ReadFallback


def _stream_prefix(fh, need_nl):
    chunks = []
    nl = 0
    for raw_line in fh:
        chunks.append(raw_line)
        nl += raw_line.count(b"\n")
        if nl >= need_nl:
            break
    return b"".join(chunks)


def _stream_window(fh, win_start, win_end):
    """Chunked forward window: validate every read byte with an incremental
    UTF-8 decoder, count newlines per chunk in C, retain only chunks from
    the window-start line onward. _ReadFallback on any exotic break byte
    before the window end, preserving whole-read splitlines semantics."""
    import codecs

    fh.seek(0)
    dec = codecs.getincrementaldecoder("utf-8")("strict")
    kept = []
    nl = 0
    pos = 0
    start_byte = None
    end_byte = None
    while True:
        chunk = fh.read(262144)
        if not chunk:
            break
        try:
            dec.decode(chunk)
        except UnicodeDecodeError:
            raise _ReadFallback
        if _exotic_breaks_present(chunk):
            raise _ReadFallback
        c = chunk.count(b"\n")
        if start_byte is None and nl + c >= win_start - 1:
            p = 0
            for _ in range((win_start - 1) - nl):
                p = chunk.find(b"\n", p) + 1
            start_byte = pos + p
            kept.append(chunk[p:])
        elif start_byte is not None:
            kept.append(chunk)
        if win_end is not None and end_byte is None and nl + c >= win_end:
            p = 0
            for _ in range(win_end - nl):
                p = chunk.find(b"\n", p) + 1
            end_byte = pos + p
            break
        nl += c
        pos += len(chunk)
    try:
        dec.decode(b"", final=True)
    except UnicodeDecodeError:
        raise _ReadFallback
    if start_byte is None:
        return []
    if end_byte is not None and end_byte <= start_byte:
        return []
    data = b"".join(kept)
    if end_byte is not None:
        data = data[:end_byte - start_byte]
    return _decode_window(data).splitlines()


def _stream_tail(fh, n):
    if n <= 0:
        return b""
    fh.seek(0, 2)
    size = fh.tell()
    data = b""
    pos = size
    while pos > 0:
        step = 65536 if pos > 65536 else pos
        pos -= step
        fh.seek(pos)
        data = fh.read(step) + data
        if data.count(b"\n") > n:
            break
    if pos > 0:
        # Align to just after a newline byte (never inside a UTF-8
        # multibyte sequence); the n+1 newline condition above guarantees
        # at least n complete lines remain after the partial fragment.
        idx = data.find(b"\n")
        data = data[idx + 1:]
    return data


def core_read(path, head=None, tail=None, lines=None, full=False, meta=None):
    if meta is not None:
        return _core_read_whole(path, head, tail, lines, full=full, meta=meta)
    # Window bounds with exactly the whole-read parse semantics.
    win_start = 1
    win_end = None  # None = to EOF
    tail_n = None
    if lines:
        a, _, b = str(lines).partition("-")
        win_start = max(1, int(a)) if a.strip() else 1
        win_end = int(b) if b.strip() else None
    elif head is not None:
        win_end = int(head)
    elif tail is not None:
        tail_n = int(tail)
    if tail_n is not None and tail_n < 0:
        return _core_read_whole(path, head, tail, lines, full=full)
    try:
        with open(path, "rb") as fh:
            _read_header_guard(fh, path)
            if tail_n is not None:
                text = _decode_window(_stream_tail(fh, tail_n))
                ls_all = text.splitlines()
                ls = ls_all[-tail_n:] if tail_n > 0 else []
            else:
                if win_end is not None and win_end < 0:
                    text = _decode_window(_stream_prefix(fh, float("inf")))
                    ls = text.splitlines()[win_start - 1:win_end]
                elif win_end == 0:
                    ls = []
                else:
                    ls = _stream_window(fh, win_start, win_end)
    except _ReadFallback:
        return _core_read_whole(path, head, tail, lines, full=full)
    if not full:
        ls = [_elide_line(line) for line in ls]
    return "\n".join(ls) + ("\n" if ls else "")


_IDENTITY_TABLE = bytes(range(256))
_EXOTIC_DEL = bytes(b for b in range(256) if b not in (0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0xC2, 0x85, 0xE2, 0x80, 0xA8, 0xA9))
_EXOTIC_DEL_NCR = bytes(b for b in range(256) if b not in (0x0B, 0x0C, 0x1C, 0x1D, 0x1E, 0xC2, 0x85, 0xE2, 0x80, 0xA8, 0xA9))
_EXOTIC_SINGLES = b"\x0b\x0c\x1c\x1d\x1e"
_EXOTIC_SINGLES_CR = b"\x0b\x0c\x1c\x1d\x1e\r"


def _exotic_breaks_present(raw, include_cr=True):
    # One C translate pass keeps only exotic-candidate bytes; multi-byte
    # U+0085/U+2028/U+2029 sequences are then confirmed with `in` probes.
    kept = raw.translate(_IDENTITY_TABLE, delete=_EXOTIC_DEL if include_cr else _EXOTIC_DEL_NCR)
    if not kept:
        return False
    singles = _EXOTIC_SINGLES_CR if include_cr else _EXOTIC_SINGLES
    for b in singles:
        if b in kept:
            return True
    return b"\xc2\x85" in raw or b"\xe2\x80\xa8" in raw or b"\xe2\x80\xa9" in raw


def core_hash(files):
    lines = []
    for path in files:
        with open(path, "rb") as fh:
            lines.append(f"{sha256_hex(fh.read())}  {path}")
    return "\n".join(lines)


def op_check(args):
    text, bad = core_check(args.files)
    print(text)
    return 1 if bad else 0


def op_read(args):
    try:
        _write_stdout(core_read(args.file, args.head, args.tail, args.lines, full=getattr(args, "full", False)))
    except OpError as e:
        return fail(str(e))
    return 0


def op_hash(args):
    try:
        print(core_hash(args.files))
    except OSError as e:
        return fail(str(e))
    return 0


