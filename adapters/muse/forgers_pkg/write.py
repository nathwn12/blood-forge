import os
import sys
from forgers_pkg.common import (BOM, ENC, OpError, WRITE_OPS, _PathLocks, _json_find_span, _json_path_exists, _mkstemp, _strip_jsonc, _write_stdout, count_ok, decode_clean, decode_strict, dominant_nl, encode_text, fail, frag_text, has_bom, parse_count, parse_value, sha256_hex, to_file_nl)
from forgers_pkg.read import (check_json)
from forgers_pkg.regex import (apply_regex)

def write_atomic(path, text, backup=True, sync=True, enc="utf-8", orig_bytes=None):
    if os.path.islink(path):
        if not os.path.exists(path):
            raise OpError(f"{path}: dangling symlink (refusing to write)")
        target = os.path.realpath(path)
    else:
        # No final-component link to resolve: an absolute logical path
        # names the same file through any symlinked parent directory,
        # and temp+rename/backup beside it land in the same place.
        target = os.path.abspath(path)
    data = encode_text(text, enc)
    assert not data.startswith(BOM), "refusing to emit a BOM"
    d = os.path.dirname(target)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    try:
        st_nlink = os.stat(target).st_nlink
        existed = True
    except OSError:
        st_nlink = 1
        existed = False
    if backup and existed:
        # orig_bytes: caller already holds the target's current bytes
        # (batch/standalone state), so the backup needs no re-read.
        if orig_bytes is None:
            with open(target, "rb") as fh:
                orig_bytes = fh.read()
        with open(target + ".pre-edit.bak", "wb") as fh:
            fh.write(orig_bytes)
    if st_nlink > 1:
        # Hardlinked target: write in place so every link keeps the same
        # inode (temp+rename would silently break the link set).
        with open(target, "r+b") as fh:
            fh.seek(0)
            fh.truncate(0)
            fh.write(data)
            fh.flush()
            if sync:
                os.fsync(fh.fileno())
        return
    fd, tmp = _mkstemp(d)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            if sync:
                os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def apply_replace(text, old, new, count_spec, nl):
    if old == "":
        raise OpError("replace: old must not be empty")
    old = to_file_nl(old, nl)
    new = to_file_nl(new, nl)
    found = text.count(old)
    if not count_ok(found, count_spec):
        kind, n = count_spec
        want = "any" if kind == "any" else (f">={n}" if kind == "min" else str(n))
        raise OpError(f"count guard failed (expected {want}, found {found})")
    return text.replace(old, new), found


def apply_json_set(text, key, value, type_name):
    import json

    nl = dominant_nl(text)
    strict = True
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        try:
            obj = json.loads(_strip_jsonc(text))
            strict = False
        except Exception:
            raise OpError(f"invalid JSON ({e.msg} line {e.lineno} col {e.colno})")
    if not isinstance(obj, dict):
        raise OpError("top level is not a JSON object")
    keys = str(key).split(".")
    val = parse_value(value, type_name)
    if _json_path_exists(obj, keys):
        span = _json_find_span(text, keys)
        if span is not None:
            start, end = span
            compact = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
            return text[:start] + compact + text[end:]
        if not strict:
            raise OpError("cannot set key in JSONC file: comments would be lost by a structured rewrite")
    elif not strict:
        raise OpError("cannot create key in JSONC file: comments would be lost by a structured rewrite")
    cur = obj
    for k in keys[:-1]:
        if isinstance(cur, dict):
            nxt = cur.get(k)
            if not isinstance(nxt, (dict, list)):
                nxt = {}
                cur[k] = nxt
            cur = nxt
        elif isinstance(cur, list) and k.isdigit():
            idx = int(k)
            while len(cur) <= idx:
                cur.append({})
            if not isinstance(cur[idx], (dict, list)):
                cur[idx] = {}
            cur = cur[idx]
        else:
            raise OpError(f"cannot descend into {type(cur).__name__} at {k!r}")
    last = keys[-1]
    if isinstance(cur, dict):
        cur[last] = val
    elif isinstance(cur, list) and last.isdigit():
        idx = int(last)
        while len(cur) <= idx:
            cur.append(None)
        cur[idx] = val
    else:
        raise OpError(f"cannot set {last!r} on {type(cur).__name__}")
    out = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    return to_file_nl(out, nl)


def core_run(op):
    import subprocess

    timeout = op.get("timeout", 120)
    try:
        timeout = int(timeout) if timeout is not None else 120
    except (TypeError, ValueError):
        timeout = 120
    argv = op.get("argv")
    if argv:
        cmd = list(argv)
        shell = False
    elif op.get("cmd") is not None or op.get("command") is not None:
        cmd_str = op.get("cmd") if op.get("cmd") is not None else op.get("command")
        if os.name == "nt":
            cmd = ["powershell", "-NoProfile", "-Command", str(cmd_str)]
            shell = False
        else:
            cmd = str(cmd_str)
            shell = True
    else:
        raise OpError("run: needs argv or cmd")
    # never inherit our stdin: in serve mode it is the control channel
    has_input = "input" in op and op.get("input") is not None
    input_data = op.get("input") if has_input else None
    if input_data is not None and not isinstance(input_data, str):
        input_data = str(input_data)
    r = subprocess.run(
        cmd,
        shell=shell,
        cwd=op.get("cwd"),
        capture_output=True,
        stdin=subprocess.DEVNULL if input_data is None else None,
        input=input_data,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
    )
    out = r.stdout or ""
    if r.stderr:
        out += ("[stderr]\n" + r.stderr) if out else r.stderr
    if len(out) > 8000:
        out = out[:8000] + "\n...[truncated]"
    if r.returncode != 0:
        raise OpError(f"exit {r.returncode}: {out.strip()}")
    return out if out.strip() else "exit 0 (no output)"


def op_hash_prefix(op):
    for k in ("hash", "expect_hash", "expected_hash", "hash_prefix"):
        v = op.get(k)
        if v:
            return str(v)
    return None


def op_path(op):
    for k in ("path", "file"):
        v = op.get(k)
        if v is not None and str(v) != "":
            return str(v)
    return None


def state_for(path, cache):
    key = os.path.abspath(path)
    if key in cache:
        return cache[key]
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        raw = None
    if raw is not None:
        text, enc = decode_clean(raw, path)
        st = {
            "path": path,
            "existed": True,
            "inmem": True,
            "original_text": text,
            "original_raw": raw,
            "current": text,
            "enc": enc,
            "backup": True,
            "sync": True,
        }
    else:
        st = {
            "path": path,
            "existed": False,
            "inmem": False,
            "original_text": "",
            "original_raw": None,
            "current": "",
            "enc": "utf-8",
            "backup": True,
            "sync": True,
        }
    cache[key] = st
    return st


def check_op_hash(state, op):
    prefix = op_hash_prefix(op)
    if not prefix:
        return
    want = prefix.lower()
    candidates = []
    if state["original_raw"] is not None:
        candidates.append(sha256_hex(state["original_raw"]))
    if state["inmem"]:
        candidates.append(sha256_hex(encode_text(state["current"], state.get("enc", "utf-8"))))
    if not candidates:
        raise OpError(f"{state['path']}: hash guard failed (file does not exist, expected prefix {prefix})")
    if not any(c.startswith(want) for c in candidates):
        raise OpError(
            f"{state['path']}: hash guard failed (expected prefix {prefix}, "
            f"actual {candidates[0][:12]})"
        )


def _op_text(op):
    if "text" in op and op["text"] is not None:
        t = op["text"]
    elif op.get("from"):
        return frag_text(str(op["from"]))
    elif op.get("from_file"):
        return frag_text(str(op["from_file"]))
    else:
        raise OpError("missing text")
    if isinstance(t, bytes):
        decoded, _enc = decode_strict(t, "text")
        return decoded
    if not isinstance(t, str):
        raise OpError("text must be a string")
    return t


def _split_lines_keep(text):
    lines = []
    i = 0
    while i < len(text):
        j = text.find("\n", i)
        if j == -1:
            lines.append(text[i:])
            break
        lines.append(text[i:j + 1])
        i = j + 1
    return lines


def _line_parts(line):
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    return line, ""


def _toml_split_dotted(s):
    parts = []
    cur = []
    in_b = in_l = False
    i = 0
    while i < len(s):
        c = s[i]
        if in_b:
            cur.append(c)
            if c == "\\" and i + 1 < len(s):
                cur.append(s[i + 1])
                i += 2
                continue
            if c == '"':
                in_b = False
        elif in_l:
            cur.append(c)
            if c == "'":
                in_l = False
        elif c == '"':
            in_b = True
            cur.append(c)
        elif c == "'":
            in_l = True
            cur.append(c)
        elif c == ".":
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur).strip())
    return parts


def _toml_unquote(seg):
    seg = seg.strip()
    if len(seg) >= 2 and seg[0] == '"' and seg[-1] == '"':
        import json

        try:
            return json.loads(seg)
        except Exception:
            return seg[1:-1]
    if len(seg) >= 2 and seg[0] == "'" and seg[-1] == "'":
        return seg[1:-1]
    return seg


def _toml_segments(s):
    return [_toml_unquote(p) for p in _toml_split_dotted(str(s))]


def _toml_render_key(seg):
    import re

    if re.fullmatch(r"[A-Za-z0-9_-]+", str(seg)):
        return str(seg)
    import json

    return json.dumps(str(seg), ensure_ascii=False)


def _toml_render_section(segs):
    return ".".join(_toml_render_key(s) for s in segs)


def _toml_serialize(val):
    if val is None:
        raise OpError("null has no TOML representation")
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val)
    if isinstance(val, str):
        import json

        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, (list, tuple)):
        return "[" + ", ".join(_toml_serialize(v) for v in val) + "]"
    if isinstance(val, dict):
        inner = ", ".join(f"{_toml_render_key(k)} = {_toml_serialize(v)}" for k, v in val.items())
        return "{" + inner + "}"
    raise OpError(f"toml-set: unsupported value type {type(val).__name__}")


def _toml_parse_key_at(core, pos):
    import json
    import re

    segs = []
    n = len(core)
    while True:
        while pos < n and core[pos] in " \t":
            pos += 1
        if pos >= n:
            return None
        if core[pos] == '"':
            j = pos + 1
            while j < n:
                if core[j] == "\\":
                    j += 2
                    continue
                if core[j] == '"':
                    break
                j += 1
            if j >= n:
                return None
            try:
                segs.append(json.loads(core[pos:j + 1]))
            except Exception:
                segs.append(core[pos + 1:j])
            pos = j + 1
        elif core[pos] == "'":
            j = core.find("'", pos + 1)
            if j == -1:
                return None
            segs.append(core[pos + 1:j])
            pos = j + 1
        else:
            m = re.match(r"[A-Za-z0-9_-]+", core[pos:])
            if not m:
                return None
            segs.append(m.group(0))
            pos += m.end()
        while pos < n and core[pos] in " \t":
            pos += 1
        if pos < n and core[pos] == ".":
            pos += 1
            continue
        break
    return segs, pos


def _toml_value_end(core, start):
    i = start
    n = len(core)
    in_str = None
    while i < n:
        c = core[i]
        if in_str == '"':
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_str = None
            i += 1
            continue
        if in_str == "'":
            if c == "'":
                in_str = None
            i += 1
            continue
        if c in "\"'":
            in_str = c
        elif c == "#":
            break
        i += 1
    end = i
    while end > start and core[end - 1] in " \t":
        end -= 1
    return end


def apply_toml_set(text, key, value, type_name):
    import re

    val = parse_value(value, type_name)
    serialized = _toml_serialize(val)
    if key is None or str(key) == "":
        raise OpError("toml-set needs key")
    key_segs = _toml_segments(str(key))
    if not key_segs or any(s == "" for s in key_segs):
        raise OpError(f"toml-set: invalid key {key!r}")
    target_section = key_segs[:-1]
    final_key = key_segs[-1]
    nl = dominant_nl(text) if text else "\n"
    lines = _split_lines_keep(text)
    cores = []
    endings = []
    for ln in lines:
        c, e = _line_parts(ln)
        cores.append(c)
        endings.append(e)
    headers = []
    infos = [None] * len(lines)
    cur_section = []
    for idx, core in enumerate(cores):
        stripped = core.strip()
        if stripped == "" or stripped.startswith("#"):
            continue
        lstripped = core.lstrip(" \t")
        if lstripped.startswith("[["):
            close = lstripped.find("]]")
            if close != -1:
                rest = lstripped[close + 2:].strip()
                if rest == "" or rest.startswith("#"):
                    segs = _toml_segments(lstripped[2:close])
                    headers.append((idx, segs, True))
                    cur_section = segs
                    continue
        elif lstripped.startswith("["):
            close = lstripped.find("]")
            if close != -1:
                rest = lstripped[close + 1:].strip()
                if rest == "" or rest.startswith("#"):
                    segs = _toml_segments(lstripped[1:close])
                    headers.append((idx, segs, False))
                    cur_section = segs
                    continue
        pos = len(core) - len(core.lstrip(" \t"))
        parsed = _toml_parse_key_at(core, pos)
        if parsed is not None:
            ksegs, kend = parsed
            p = kend
            while p < len(core) and core[p] in " \t":
                p += 1
            if p < len(core) and core[p] == "=":
                infos[idx] = (list(cur_section), ksegs, p)
    if target_section:
        for _idx, segs, is_array in headers:
            if is_array and segs == target_section:
                raise OpError(
                    f"toml-set: array table [[{_toml_render_section(target_section)}]] target is unsupported"
                )
    for idx, info in enumerate(infos):
        if info is not None and info[0] + info[1] == key_segs:
            core = cores[idx]
            eq = info[2]
            vstart = eq + 1
            while vstart < len(core) and core[vstart] in " \t":
                vstart += 1
            vend = _toml_value_end(core, vstart)
            lines[idx] = core[:vstart] + serialized + core[vend:] + endings[idx]
            return "".join(lines)
    insert_line = f"{_toml_render_key(final_key)} = {serialized}"
    if target_section:
        found_idx = None
        for hidx, segs, is_array in headers:
            if not is_array and segs == target_section:
                found_idx = hidx
                break
        if found_idx is None:
            prefix = "".join(lines)
            if prefix and not prefix.endswith("\n"):
                prefix += nl
            return prefix + f"[{_toml_render_section(target_section)}]{nl}{insert_line}{nl}"
        boundary = len(lines)
        for hidx, _segs, _arr in headers:
            if hidx > found_idx:
                boundary = hidx
                break
    else:
        boundary = headers[0][0] if headers else len(lines)
    if boundary > 0 and lines[boundary - 1] and not lines[boundary - 1].endswith("\n"):
        lines[boundary - 1] += nl
    lines.insert(boundary, insert_line + nl)
    return "".join(lines)


def _env_serialize(val):
    if isinstance(val, bool):
        s = "true" if val else "false"
    elif val is None:
        s = "null"
    elif isinstance(val, int):
        s = str(val)
    elif isinstance(val, float):
        s = repr(val)
    elif isinstance(val, str):
        s = val
    else:
        s = str(val)
    if "\n" in s or "\r" in s:
        raise OpError("env-set: newline in value is not supported")
    if any(ch.isspace() for ch in s) or "#" in s or '"' in s:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return s


def _env_value_end(core, start):
    rest = core[start:]
    if rest.startswith('"'):
        i = 1
        while i < len(rest):
            if rest[i] == "\\":
                i += 2
                continue
            if rest[i] == '"':
                return start + i + 1
            i += 1
        return len(core)
    if rest.startswith("'"):
        j = rest.find("'", 1)
        return len(core) if j == -1 else start + j + 1
    i = 0
    while i < len(rest):
        if rest[i] == "#" and i > 0 and rest[i - 1] in " \t":
            end = start + i
            while end > start and core[end - 1] in " \t":
                end -= 1
            return end
        i += 1
    return len(core)


def apply_env_set(text, key, value, type_name):
    import re

    key_str = str(key) if key is not None else ""
    if "." in key_str:
        raise OpError("env-set: key must be a variable name without dots")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_str):
        raise OpError(f"env-set: invalid variable name {key_str!r}")
    val = parse_value(value, type_name)
    serialized = _env_serialize(val)
    nl = dominant_nl(text) if text else "\n"
    lines = _split_lines_keep(text)
    pat = re.compile(r"^(\s*(?:export[ \t]+)?" + re.escape(key_str) + r"[ \t]*=)(.*)$")
    for idx, line in enumerate(lines):
        core, ending = _line_parts(line)
        m = pat.match(core)
        if not m:
            continue
        vstart = len(m.group(1))
        while vstart < len(core) and core[vstart] in " \t":
            vstart += 1
        vend = _env_value_end(core, vstart)
        lines[idx] = core[:vstart] + serialized + core[vend:] + ending
        return "".join(lines)
    prefix = "".join(lines)
    if prefix and not prefix.endswith("\n"):
        prefix += nl
    return prefix + f"{key_str}={serialized}{nl}"


def apply_op_to_state(state, op, cache=None, actions=None):
    """Apply one write op in memory. Returns replacement count or None."""
    kind = op.get("op") or op.get("kind")
    if kind == "set":
        kind = "json-set"
    if state.get("deleted") or state.get("renamed_away"):
        raise OpError(f"{state['path']}: file was deleted or renamed earlier in this batch")
    if kind == "delete":
        path = state["path"]
        if os.path.isdir(path) and not os.path.islink(path):
            raise OpError(f"{path}: is a directory")
        if not state["inmem"]:
            raise OpError(f"{path}: file does not exist")
        check_op_hash(state, op)
        backup_val = op.get("backup") is not False and not op.get("no_backup")
        state["delete_backup"] = backup_val
        if op.get("backup") is False:
            state["backup"] = False
        if op.get("sync") is False:
            state["sync"] = False
        snapshot = state["current"]
        state["deleted"] = True
        state["tombstone"] = True
        if actions is not None:
            actions.append(
                {
                    "type": "delete",
                    "path": path,
                    "backup": backup_val,
                    "state": state,
                    "snapshot_text": snapshot,
                }
            )
        return None
    if kind == "rename":
        path = state["path"]
        if os.path.isdir(path) and not os.path.islink(path):
            raise OpError(f"{path}: is a directory")
        if not state["inmem"]:
            raise OpError(f"{path}: file does not exist")
        dest_raw = op.get("to") or op.get("dest") or op.get("new_path") or op.get("destination")
        if dest_raw is None or str(dest_raw) == "":
            raise OpError(f"{path}: rename needs to")
        dest = str(dest_raw)
        check_op_hash(state, op)
        if os.path.abspath(dest) == os.path.abspath(path):
            raise OpError(f"{dest}: rename destination exists (same as source)")
        if cache is None:
            cache = {os.path.abspath(path): state}
        dest_state = state_for(dest, cache)
        revived = bool(dest_state.get("deleted") or dest_state.get("renamed_away"))
        if not revived and (dest_state["inmem"] or dest_state["existed"] or os.path.lexists(dest)):
            raise OpError(f"{dest}: rename destination exists")
        snapshot = state["current"]
        dest_state["deleted"] = False
        dest_state["renamed_away"] = False
        dest_state["tombstone"] = False
        dest_state["current"] = snapshot
        dest_state["inmem"] = True
        dest_state["enc"] = state.get("enc", "utf-8")
        dest_state["renamed_from"] = path
        dest_state["rename_snapshot"] = snapshot
        dest_state["revived"] = revived
        dest_state["backup"] = state.get("backup", True)
        state["renamed_away"] = True
        state["tombstone"] = True
        if actions is not None:
            actions.append(
                {
                    "type": "rename",
                    "from": path,
                    "to": dest,
                    "src_state": state,
                    "dst_state": dest_state,
                    "snapshot_text": snapshot,
                }
            )
        return None
    if kind not in WRITE_OPS:
        raise OpError(f"unknown op {kind!r}")
    if op.get("backup") is False:
        state["backup"] = False
    if op.get("sync") is False:
        state["sync"] = False
    path = state["path"]
    check_op_hash(state, op)
    nl = dominant_nl(state["current"]) if state["current"] else "\n"
    found = None
    if kind == "write":
        text = _op_text(op)
        cur = to_file_nl(text.lstrip("\ufeff") if text.startswith("\ufeff") else text, nl)
        state["current"] = cur
        state["inmem"] = True
    elif kind == "append":
        frag = _op_text(op)
        if frag.startswith("\ufeff"):
            frag = frag[1:]
        state["current"] = state["current"] + to_file_nl(frag, nl)
        state["inmem"] = True
    elif kind == "replace":
        if not state["inmem"]:
            raise OpError(f"{path}: file does not exist")
        old = op.get("old")
        new = op.get("new")
        if old is None and op.get("old_file"):
            old = frag_text(str(op["old_file"]))
        if new is None and op.get("new_file"):
            new = frag_text(str(op["new_file"]))
        if old is None or new is None:
            raise OpError(f"{path}: replace needs old and new")
        if not isinstance(old, str):
            old = str(old)
        if not isinstance(new, str):
            new = str(new)
        try:
            cur, found = apply_replace(state["current"], old, new, parse_count(op.get("count", "1")), nl)
        except OpError as e:
            raise OpError(f"{path}: {e}")
        state["current"] = cur
    elif kind == "regex":
        if not state["inmem"]:
            raise OpError(f"{path}: file does not exist")
        pattern = op.get("pattern")
        if pattern is None:
            pattern = op.get("old")
        new = op.get("new")
        if new is None:
            new = op.get("repl")
        if new is None:
            new = op.get("replacement")
        if pattern is None or new is None:
            raise OpError(f"{path}: regex needs pattern and new")
        if not isinstance(pattern, str):
            pattern = str(pattern)
        if not isinstance(new, str):
            new = str(new)
        try:
            cur, found = apply_regex(state["current"], pattern, new, parse_count(op.get("count", "1")), nl)
        except OpError as e:
            raise OpError(f"{path}: {e}")
        state["current"] = cur
    elif kind == "json-set":
        if not state["inmem"]:
            raise OpError(f"{path}: file does not exist")
        if op.get("key") is None:
            raise OpError(f"{path}: json-set needs key")
        try:
            state["current"] = apply_json_set(
                state["current"], op["key"], op.get("value"), op.get("type", "auto")
            )
        except OpError as e:
            raise OpError(f"{path}: {e}")
    elif kind == "toml-set":
        if not state["inmem"]:
            raise OpError(f"{path}: file does not exist")
        if op.get("key") is None:
            raise OpError(f"{path}: toml-set needs key")
        try:
            state["current"] = apply_toml_set(
                state["current"], op["key"], op.get("value"), op.get("type", "auto")
            )
        except OpError as e:
            raise OpError(f"{path}: {e}")
    elif kind == "env-set":
        if not state["inmem"]:
            raise OpError(f"{path}: file does not exist")
        if op.get("key") is None:
            raise OpError(f"{path}: env-set needs key")
        try:
            state["current"] = apply_env_set(
                state["current"], op["key"], op.get("value"), op.get("type", "auto")
            )
        except OpError as e:
            raise OpError(f"{path}: {e}")
    check_json(path, state["current"])
    if state.get("enc", "utf-8") == "latin-1":
        encode_text(state["current"], "latin-1")
    return found


def normalize_op(op):
    op = dict(op)
    p = op_path(op)
    if p is not None:
        op["file"] = p
    h = op_hash_prefix(op)
    if h:
        op["expect_hash"] = h
    return op


def _execute_events(actions):
    """Run delete/rename filesystem effects in recorded op order."""
    for ev in actions:
        if ev["type"] == "delete":
            p = ev["path"]
            if not os.path.lexists(p):
                continue
            if ev["backup"]:
                os.replace(p, p + ".pre-edit.bak")
            else:
                os.unlink(p)
        elif ev["type"] == "rename":
            src = ev["from"]
            dst = ev["to"]
            parent = os.path.dirname(dst)
            if parent:
                os.makedirs(parent, exist_ok=True)
            src_state = ev["src_state"]
            need_write = (not os.path.lexists(src)) or ev["snapshot_text"] != src_state.get(
                "original_text", ""
            )
            if need_write:
                write_atomic(
                    src,
                    ev["snapshot_text"],
                    backup=src_state.get("backup", True),
                    sync=src_state.get("sync", True),
                    enc=src_state.get("enc", "utf-8"),
                    orig_bytes=src_state.get("original_raw"),
                )
            os.replace(src, dst)


def core_file_op(op):
    op = normalize_op(op)
    kind = "json-set" if op.get("op") == "set" else op.get("op")
    op["op"] = kind
    path = op.get("file")
    if not path and kind == "rename":
        path = op.get("from")
        if path:
            op["path"] = path
            op["file"] = path
    if not path:
        raise OpError(f"{kind}: missing file/path")
    lock_paths = [path]
    if kind == "rename":
        dest_raw = op.get("to") or op.get("dest") or op.get("new_path") or op.get("destination")
        if dest_raw:
            lock_paths.append(str(dest_raw))
    with _PathLocks(lock_paths):
        return _core_file_op_locked(op, kind, path)


def _core_file_op_locked(op, kind, path):
    cache = {}
    state = state_for(path, cache)
    if kind in ("delete", "rename"):
        actions = []
        apply_op_to_state(state, op, cache=cache, actions=actions)
        _execute_events(actions)
        _serve_cache_drop(path)
        if kind == "delete":
            suffix = " (backup at " + path + ".pre-edit.bak)" if state.get("delete_backup") else ""
            return f"deleted {path}{suffix}"
        dest = op.get("to") or op.get("dest") or op.get("new_path") or op.get("destination")
        if dest:
            _serve_cache_drop(str(dest))
        return f"renamed {path} -> {dest}"
    # backup/sync defaults: absent means true (see apply_op_to_state)
    found = apply_op_to_state(state, op)
    write_atomic(path, state["current"], backup=state["backup"], sync=state["sync"], enc=state.get("enc", "utf-8"), orig_bytes=state.get("original_raw"))
    _serve_cache_drop(path)
    if kind == "write":
        return f"written {path} ({len(encode_text(state['current'], state.get('enc', 'utf-8')))} bytes)"
    if kind == "append":
        return f"appended {path}"
    if kind == "replace":
        return f"{found} replacement(s) in {path}"
    if kind == "regex":
        return f"{found} replacement(s) in {path}"
    return f"set {op.get('key')} in {path}"


def op_files(op):
    files = op.get("files")
    if files is None:
        f = op_path(op)
        if f is not None:
            files = [f]
        else:
            files = []
    if isinstance(files, str):
        files = [files]
    return list(files)


_SERVE_READ_CACHE = {}
_SERVE_FILE_CACHE = {}
_SERVE_FILE_MAX_BYTES = 48 * 1024 * 1024
_SERVE_FILE_MAX_TOTAL = 96 * 1024 * 1024
_SERVE_READ_LOCK = None


def _serve_read_lock():
    global _SERVE_READ_LOCK
    if _SERVE_READ_LOCK is None:
        import threading

        _SERVE_READ_LOCK = threading.Lock()
    return _SERVE_READ_LOCK


def _serve_cache_drop(path):
    ap = os.path.abspath(path)
    lock = _serve_read_lock()
    with lock:
        for k in [k for k in _SERVE_READ_CACHE if os.path.abspath(k[0]) == ap]:
            del _SERVE_READ_CACHE[k]
        _SERVE_FILE_CACHE.pop(ap, None)


_NO_NL_MARKER = "\\ No newline at end of file"


def _fmt_range(start, stop):
    beginning = start + 1
    length = stop - start
    if length == 1:
        return str(beginning)
    if length == 0:
        beginning -= 1
    return f"{beginning},{length}"


def _diff_content(prefix, content, full):
    if not full and len(content) > 200:
        content = content[:200] + f"...[+{len(content) - 200} chars]"
    return prefix + content


def unified_diff(path, old, new, full=False):
    if old == new:
        return ""
    import difflib

    # Every diff line is terminated with the file's dominant newline (LF for
    # new files) so CRLF diffs stay git-apply clean. Lines carry a trailing
    # -newline flag so a missing final newline yields git's marker line.
    nl = dominant_nl(old) if old else "\n"
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    old_has_nl = (not old) or old.endswith("\n")
    new_has_nl = (not new) or new.endswith("\n")
    n_old = len(old_lines)
    n_new = len(new_lines)

    # Trim the common line prefix/suffix before matching on large inputs.
    # Without this a one-line edit in a 200k-line file feeds every identical
    # line through SequenceMatcher (chain_b dominates; ~390ms). Three context
    # lines stay inside the matched window so grouped opcodes keep the same
    # hunks. Small inputs keep the untrimmed difflib path so their alignment
    # stays byte-identical on repeated lines.
    lo = 0
    suf = 0
    hi_o = n_old
    hi_n = n_new
    if n_old + n_new > 20000:
        ol = old_lines
        nw = new_lines
        lim = n_old if n_old < n_new else n_new
        pre = 0
        while pre < lim and ol[pre] == nw[pre]:
            pre += 1
        if pre == lim and lim and (
            (lim - 1 == n_old - 1 and not old_has_nl)
            != (lim - 1 == n_new - 1 and not new_has_nl)
        ):
            pre -= 1
        rem = lim - pre
        if rem and n_old and n_new and old_has_nl != new_has_nl:
            rem = 0
        while suf < rem and ol[n_old - 1 - suf] == nw[n_new - 1 - suf]:
            suf += 1
        lo = pre - 3 if pre > 3 else 0
        hi_o = n_old - suf + 3
        if hi_o > n_old:
            hi_o = n_old
        hi_n = n_new - suf + 3
        if hi_n > n_new:
            hi_n = n_new

    def _items(lines, start, stop, has_nl, n):
        items = [(line, True) for line in lines[start:stop]]
        if items and stop == n and not has_nl:
            items[-1] = (lines[n - 1], False)
        return items

    matcher = difflib.SequenceMatcher(
        None,
        _items(old_lines, lo, hi_o, old_has_nl, n_old),
        _items(new_lines, lo, hi_n, new_has_nl, n_new),
    )
    out = [f"--- {path}", f"+++ {path}"]
    lf_terminated = set()

    def _add(text, no_nl_content=False):
        if no_nl_content:
            # The patch-stream terminator after a no-newline final content
            # line must be a bare LF: a CRLF there would put a stray \r
            # into the content git reads and the hunk would not apply.
            lf_terminated.add(len(out))
        out.append(text)

    for group in matcher.get_grouped_opcodes(3):
        first, last = group[0], group[-1]
        out.append(
            f"@@ -{_fmt_range(first[1] + lo, last[2] + lo)} "
            f"+{_fmt_range(first[3] + lo, last[4] + lo)} @@"
        )
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for off, i in enumerate(range(i1, i2)):
                    i += lo
                    j = j1 + off + lo
                    at_eof_no_nl = (
                        i == n_old - 1
                        and j == n_new - 1
                        and not old_has_nl
                        and not new_has_nl
                    )
                    _add(_diff_content(" ", old_lines[i], full), no_nl_content=at_eof_no_nl)
                    if at_eof_no_nl:
                        out.append(_NO_NL_MARKER)
            if tag in ("replace", "delete"):
                for i in range(i1 + lo, i2 + lo):
                    at_eof_no_nl = i == n_old - 1 and not old_has_nl
                    _add(_diff_content("-", old_lines[i], full), no_nl_content=at_eof_no_nl)
                    if at_eof_no_nl:
                        out.append(_NO_NL_MARKER)
            if tag in ("replace", "insert"):
                for j in range(j1 + lo, j2 + lo):
                    at_eof_no_nl = j == n_new - 1 and not new_has_nl
                    _add(_diff_content("+", new_lines[j], full), no_nl_content=at_eof_no_nl)
                    if at_eof_no_nl:
                        out.append(_NO_NL_MARKER)
    if not out:
        return ""
    return "".join(
        line + ("\n" if idx in lf_terminated else nl) for idx, line in enumerate(out)
    )


def _join_diff(out, nl, lf_terminated):
    return "".join(
        line + ("\n" if idx in lf_terminated else nl) for idx, line in enumerate(out)
    )


def _deletion_diff(path, text, full=False):
    nl = dominant_nl(text) if text else "\n"
    lines = text.splitlines()
    if lines:
        out = [f"--- a/{path}", "+++ /dev/null", f"@@ -1,{len(lines)} +0,0 @@"]
    else:
        out = [f"--- a/{path}", "+++ /dev/null", "@@ -0,0 +0,0 @@"]
    for line in lines:
        out.append(_diff_content("-", line, full))
    lf_terminated = set()
    if lines and not text.endswith("\n"):
        lf_terminated.add(len(out) - 1)
        out.append(_NO_NL_MARKER)
    return _join_diff(out, nl, lf_terminated)


def _creation_diff(path, text, full=False):
    nl = dominant_nl(text) if text else "\n"
    lines = text.splitlines()
    if lines:
        out = ["--- /dev/null", f"+++ b/{path}", f"@@ -0,0 +1,{len(lines)} @@"]
    else:
        out = ["--- /dev/null", f"+++ b/{path}", "@@ -0,0 +0,0 @@"]
    for line in lines:
        out.append(_diff_content("+", line, full))
    lf_terminated = set()
    if lines and not text.endswith("\n"):
        lf_terminated.add(len(out) - 1)
        out.append(_NO_NL_MARKER)
    return _join_diff(out, nl, lf_terminated)


def op_batch(args):
    import json

    try:
        if getattr(args, "ops", None) == "-":
            raw_text = decode_strict(sys.stdin.buffer.read(), "batch payload")[0]
        elif getattr(args, "ops", None):
            raw_text = frag_text(args.ops)
        else:
            return fail("batch needs --ops FILE-or-dash")
        payload = json.loads(raw_text)
    except Exception as e:
        return fail(f"batch: cannot load payload: {e}")
    mode = "sequential"
    dry_run = bool(getattr(args, "dry_run", False))
    if isinstance(payload, dict):
        ops = payload.get("ops")
        mode = str(payload.get("mode") or "sequential")
        if payload.get("dry_run"):
            dry_run = True
        if payload.get("dry-run"):
            dry_run = True
    elif isinstance(payload, list):
        ops = payload
        mode = str(getattr(args, "mode", None) or "sequential")
    else:
        return fail("batch: payload must be an object {mode,dry_run,ops} or a list of ops")
    full_diff = bool(getattr(args, "full", False)) or (
        isinstance(payload, dict) and bool(payload.get("full"))
    )
    if not isinstance(ops, list):
        return fail("batch: ops must be a list")
    diff_enabled = not getattr(args, "no_diff", False) and not (
        isinstance(payload, dict) and payload.get("diff") is False
    )
    lock_paths = []
    if not dry_run:
        for op in ops:
            if not isinstance(op, dict):
                continue
            kind = op.get("op") or op.get("kind")
            p = op_path(op)
            if p is None and kind == "rename":
                p = op.get("from")
            if p is None:
                p = getattr(args, "file", None)
            if p is not None:
                lock_paths.append(p)
            if kind == "rename":
                d = op.get("to") or op.get("dest") or op.get("new_path") or op.get("destination")
                if d:
                    lock_paths.append(str(d))
    with _PathLocks(lock_paths):
        return _batch_apply(ops, args, mode, dry_run, full_diff, diff_enabled)


def _batch_apply(ops, args, mode, dry_run, full_diff, diff_enabled):
    import json

    # validate EVERY op in memory first; write nothing on any failure
    cache = {}
    order = []
    seen_abs = set()
    actions = []
    for i, op in enumerate(ops):
        label = f"op {i} (index {i})"
        if not isinstance(op, dict):
            return fail(f"batch {label} failed: op must be an object; nothing written")
        op = dict(op)
        if op.get("op") == "set":
            op["op"] = "json-set"
        path = op_path(op)
        if path is None and (op.get("op") or op.get("kind")) == "rename":
            path = op.get("from")
        if path is None:
            path = getattr(args, "file", None)
        if path is None:
            return fail(f"batch {label} failed: missing path/file; nothing written")
        if getattr(args, "no_backup", False):  # CLI overrides per-op backup (SPEC v6.2)
            op["backup"] = False
        if getattr(args, "no_fsync", False):  # CLI overrides per-op sync (SPEC v6.2)
            op["sync"] = False
        if getattr(args, "hash_prefix", None) and not op_hash_prefix(op):
            op["hash"] = args.hash_prefix
        try:
            state = state_for(path, cache)
            _ap = os.path.abspath(path)
            if _ap not in seen_abs:
                seen_abs.add(_ap)
                order.append(state)
            apply_op_to_state(state, op, cache=cache, actions=actions)
            if (op.get("op") or op.get("kind")) == "rename":
                dest_raw = op.get("to") or op.get("dest") or op.get("new_path") or op.get("destination")
                if dest_raw:
                    dstate = cache.get(os.path.abspath(str(dest_raw)))
                    if dstate is not None and dstate not in order:
                        order.append(dstate)
        except OpError as e:
            return fail(f"batch {label} failed: {e}; nothing written")
        except (KeyError, ValueError, TypeError, OSError, json.JSONDecodeError) as e:
            return fail(f"batch {label} failed: {type(e).__name__}: {e}; nothing written")
    diffs = []
    if actions:
        # NOTES: parallel mode with any delete/rename executes sequentially
        # in op order (see execution below) so moves never race writes.
        if diff_enabled:
            for ev in actions:
                if ev["type"] == "delete":
                    st = ev["state"]
                    if st.get("renamed_from"):
                        content = ev["snapshot_text"]
                    elif st["existed"]:
                        content = st["original_text"]
                    else:
                        continue
                    diffs.append(_deletion_diff(ev["path"], content, full=full_diff))
                else:
                    sst = ev["src_state"]
                    dst_state = ev["dst_state"]
                    if sst.get("renamed_from"):
                        diffs.append(_deletion_diff(ev["from"], ev["snapshot_text"], full=full_diff))
                    elif sst["existed"]:
                        diffs.append(_deletion_diff(ev["from"], sst["original_text"], full=full_diff))
                    diffs.append(_creation_diff(ev["to"], dst_state["current"], full=full_diff))
        involved = {
            id(s)
            for s in order
            if s.get("deleted")
            or s.get("renamed_away")
            or s.get("renamed_from")
            or s.get("tombstone")
            or s.get("revived")
        }
        for state in order:
            if id(state) in involved or not state["inmem"]:
                continue
            if state["current"] != state["original_text"] or not state["existed"]:
                if diff_enabled:
                    diffs.append(
                        unified_diff(state["path"], state["original_text"], state["current"], full=full_diff)
                    )
        if not dry_run:
            try:
                _execute_events(actions)
                for st in order:
                    if st.get("deleted") or st.get("renamed_away"):
                        continue
                    if not st["inmem"]:
                        continue
                    if st.get("renamed_from") and st["current"] == st.get("rename_snapshot"):
                        continue
                    if st["current"] != st["original_text"] or not st["existed"]:
                        # A destination created by rename in this batch did
                        # not exist before it: no backup, like a new file.
                        dest_backup = st["backup"] and not (
                            st.get("renamed_from") and not st.get("revived")
                        )
                        write_atomic(
                            st["path"],
                            st["current"],
                            backup=dest_backup,
                            sync=st["sync"],
                            enc=st.get("enc", "utf-8"),
                            orig_bytes=st.get("original_raw"),
                        )
            except (OSError, OpError) as e:
                return fail(f"batch: write failed: {e}")
        _write_stdout("".join(diffs))
        return 0
    changed = []
    for state in order:
        if not state["inmem"]:
            continue
        if state["current"] != state["original_text"] or not state["existed"]:
            changed.append(state)
            if diff_enabled:
                diffs.append(unified_diff(state["path"], state["original_text"], state["current"], full=full_diff))
    if not dry_run and changed:
        def _write_one(st):
            write_atomic(st["path"], st["current"], backup=st["backup"], sync=st["sync"], enc=st.get("enc", "utf-8"), orig_bytes=st.get("original_raw"))
            return st["path"]

        try:
            if mode == "parallel" and len(changed) > 1:
                from concurrent.futures import ThreadPoolExecutor

                with ThreadPoolExecutor(max_workers=min(8, len(changed))) as ex:
                    list(ex.map(_write_one, changed))
            else:
                for st in changed:
                    _write_one(st)
        except (OSError, OpError) as e:
            return fail(f"batch: write failed: {e}")
    _write_stdout("".join(diffs))
    return 0


def _source_text(args):
    if getattr(args, "text", None) is not None:
        return args.text
    if getattr(args, "text_pos", None) is not None:
        return args.text_pos
    if getattr(args, "from_file", None):
        return frag_text(args.from_file)
    return None


def _standalone_write_op(args, kind, text):
    op = {
        "op": kind,
        "path": args.file,
        "text": text,
        "hash": getattr(args, "hash_prefix", None),
        "backup": not getattr(args, "no_backup", False),
        "sync": not getattr(args, "no_fsync", False),
    }
    cache = {}
    state = state_for(args.file, cache)
    found = apply_op_to_state(state, op)
    return state, found


def op_write(args):
    text = _source_text(args)
    if text is None:
        return fail("write needs --from FILE or --text TEXT")
    try:
        with _PathLocks([args.file]):
            state, _ = _standalone_write_op(args, "write", text)
            write_atomic(args.file, state["current"], backup=state["backup"], sync=state["sync"], enc=state.get("enc", "utf-8"), orig_bytes=state.get("original_raw"))
    except OpError as e:
        return fail(f"{e}; file untouched")
    _bom_note = "no BOM" if state.get("enc", "utf-8") == "utf-8" else "with BOM"
    print(f"{args.file}: written ({len(encode_text(state['current'], state.get('enc', 'utf-8')))} bytes, {_bom_note})")
    return 0


def op_append(args):
    text = _source_text(args)
    if text is None:
        return fail("append needs --from FILE or --text TEXT")
    try:
        with _PathLocks([args.file]):
            state, _ = _standalone_write_op(args, "append", text)
            write_atomic(args.file, state["current"], backup=state["backup"], sync=state["sync"], enc=state.get("enc", "utf-8"), orig_bytes=state.get("original_raw"))
    except OpError as e:
        return fail(f"{e}; file untouched")
    print(f"{args.file}: appended {len(text.encode(ENC))} bytes")
    return 0


def op_replace(args):
    old = getattr(args, "old", None)
    new = getattr(args, "new", None)
    extra = getattr(args, "old_new", None) or []
    if old is None and len(extra) >= 1:
        old = extra[0]
    if new is None and len(extra) >= 2:
        new = extra[1]
    if old is None and getattr(args, "old_file", None):
        old = frag_text(args.old_file)
    if new is None and getattr(args, "new_file", None):
        new = frag_text(args.new_file)
    if old is None or new is None:
        return fail("replace needs OLD NEW (or --old/--new)")
    op = {
        "op": "replace",
        "path": args.file,
        "old": old,
        "new": new,
        "count": getattr(args, "count", "1"),
        "hash": getattr(args, "hash_prefix", None),
        "backup": not getattr(args, "no_backup", False),
        "sync": not getattr(args, "no_fsync", False),
    }
    dry = getattr(args, "dry_run", False)
    try:
        with _PathLocks([] if dry else [args.file]):
            cache = {}
            state = state_for(args.file, cache)
            found = apply_op_to_state(state, op)
            if dry:
                print(f"{args.file}: dry-run OK, {found} replacement(s) would apply")
                return 0
            write_atomic(args.file, state["current"], backup=state["backup"], sync=state["sync"], enc=state.get("enc", "utf-8"), orig_bytes=state.get("original_raw"))
    except OpError as e:
        return fail(f"{e}; file untouched")
    print(f"{args.file}: {found} replacement(s) applied")
    return 0


def op_regex(args):
    pattern = getattr(args, "pattern", None)
    repl = getattr(args, "repl", None)
    extra = getattr(args, "pattern_repl", None) or []
    if pattern is None and len(extra) >= 1:
        pattern = extra[0]
    if repl is None and len(extra) >= 2:
        repl = extra[1]
    if pattern is None or repl is None:
        return fail("regex needs PATTERN REPL")
    op = {
        "op": "regex",
        "path": args.file,
        "pattern": pattern,
        "new": repl,
        "count": getattr(args, "count", "1"),
        "hash": getattr(args, "hash_prefix", None),
        "backup": not getattr(args, "no_backup", False),
        "sync": not getattr(args, "no_fsync", False),
    }
    dry = getattr(args, "dry_run", False)
    try:
        with _PathLocks([] if dry else [args.file]):
            cache = {}
            state = state_for(args.file, cache)
            found = apply_op_to_state(state, op)
            if dry:
                _write_stdout(unified_diff(args.file, state["original_text"], state["current"]))
                return 0
            write_atomic(args.file, state["current"], backup=state["backup"], sync=state["sync"], enc=state.get("enc", "utf-8"), orig_bytes=state.get("original_raw"))
    except OpError as e:
        return fail(f"{e}; file untouched")
    print(f"{args.file}: {found} replacement(s) applied")
    return 0


def op_json_set(args):
    op = {
        "op": "json-set",
        "path": args.file,
        "key": args.key,
        "value": args.value,
        "type": getattr(args, "type_name", None) or getattr(args, "type", "auto"),
        "hash": getattr(args, "hash_prefix", None),
        "backup": not getattr(args, "no_backup", False),
        "sync": not getattr(args, "no_fsync", False),
    }
    dry = getattr(args, "dry_run", False)
    try:
        with _PathLocks([] if dry else [args.file]):
            cache = {}
            state = state_for(args.file, cache)
            apply_op_to_state(state, op)
            if dry:
                print(f"{args.file}: dry-run OK, would set {args.key}")
                return 0
            write_atomic(args.file, state["current"], backup=state["backup"], sync=state["sync"], enc=state.get("enc", "utf-8"), orig_bytes=state.get("original_raw"))
    except OpError as e:
        return fail(f"{e}; file untouched")
    print(f"{args.file}: set {args.key}")
    return 0


def _op_typed_set(args, kind):
    op = {
        "op": kind,
        "path": args.file,
        "key": args.key,
        "value": args.value,
        "type": getattr(args, "type_name", None) or getattr(args, "type", "auto"),
        "hash": getattr(args, "hash_prefix", None),
        "backup": not getattr(args, "no_backup", False),
        "sync": not getattr(args, "no_fsync", False),
    }
    dry = getattr(args, "dry_run", False)
    try:
        with _PathLocks([] if dry else [args.file]):
            cache = {}
            state = state_for(args.file, cache)
            apply_op_to_state(state, op)
            if dry:
                print(f"{args.file}: dry-run OK, would set {args.key}")
                return 0
            write_atomic(args.file, state["current"], backup=state["backup"], sync=state["sync"], enc=state.get("enc", "utf-8"), orig_bytes=state.get("original_raw"))
    except OpError as e:
        return fail(f"{e}; file untouched")
    print(f"{args.file}: set {args.key}")
    return 0


def op_toml_set(args):
    return _op_typed_set(args, "toml-set")


def op_env_set(args):
    return _op_typed_set(args, "env-set")


def op_delete(args):
    op = {
        "op": "delete",
        "path": args.file,
        "backup": not getattr(args, "no_backup", False),
        "hash": getattr(args, "hash_prefix", None),
    }
    try:
        out = core_file_op(op)
    except OpError as e:
        return fail(f"{e}; file untouched")
    print(out)
    return 0


def op_rename(args):
    src = getattr(args, "from_path", None) or getattr(args, "file", None)
    op = {
        "op": "rename",
        "path": src,
        "to": args.to_path,
        "hash": getattr(args, "hash_prefix", None),
    }
    try:
        out = core_file_op(op)
    except OpError as e:
        return fail(f"{e}; file untouched")
    print(out)
    return 0


def op_strip_bom(args):
    for path in args.files:
        with _PathLocks([path]):
            with open(path, "rb") as fh:
                raw = fh.read()
            if has_bom(raw):
                text, _enc = decode_strict(raw, path)
                write_atomic(path, text, backup=False, enc="utf-8")
                print(f"{path}: BOM stripped")
            else:
                print(f"{path}: no BOM")
    return 0


