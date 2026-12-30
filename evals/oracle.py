#!/usr/bin/env python3
"""Independent SPEC oracle for the forgers engines (ticket T4 differential).

Every expectation here is computed from SPEC.md rules with plain Python
(hashlib/json/string ops only).  No engine is ever called to derive an
expected value.  The differential runner (run_differential.py) evolves a
model tree with these functions and compares real engine trees against it.

Scope notes (deliberate oracle boundaries, recorded so a divergence here is
visible instead of silently absorbed):
- JSON values are restricted to int/bool/str (plus null parsing) in the
  differential generator; float rendering is implemented but unused there.
- String values are ASCII in generated cases, where every engine renders
  JSON escapes identically.
- Read/grep line elision (>200 chars) is implemented per SPEC v2, but the
  differential generator keeps lines short; elision is covered by the
  shared suite fixtures.
- json-set: existing key path -> surgical value-span replace (SPEC v3/v4,
  comments and trailing commas tolerated JSONC-style); missing path ->
  object rebuilt and rendered indent-2 with a trailing newline (probed
  identically on all four engines, wave2 T4).
- check json field: '-' for Latin-1/binary tiers, decode errors, and
  files not named *.json/*.jsonc (engines gate on the suffix: probed
  pretty.json.pre-edit.bak -> json=- on all four engines, wave2 T4);
  otherwise strict-parse ok/INVALID.
"""
import fnmatch
import hashlib
import json
import re

INT_RE = re.compile(r'^-?\d+$')
FLOAT_RE = re.compile(r'^-?(\d+\.\d+([eE][-+]?\d+)?|\d+[eE][-+]?\d+)$')


class OracleRefuse(Exception):
    """Operation must refuse (nonzero rc, target byte-identical)."""


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def typed_value(raw, type_spec='auto'):
    """SPEC Commands 2: auto true/false->bool, integer->int, float->float,
    null->null, else string.  Explicit types validate; bogus type refuses."""
    if type_spec == 'auto':
        if raw == 'true':
            return True
        if raw == 'false':
            return False
        if raw == 'null':
            return None
        if INT_RE.match(raw):
            return int(raw)
        if FLOAT_RE.match(raw):
            return float(raw)
        return raw
    if type_spec == 'str':
        return raw
    if type_spec == 'int':
        if not INT_RE.match(raw):
            raise OracleRefuse('value is not an int: %r' % raw)
        return int(raw)
    if type_spec == 'bool':
        if raw not in ('true', 'false'):
            raise OracleRefuse('value is not a bool: %r' % raw)
        return raw == 'true'
    if type_spec == 'float':
        if not FLOAT_RE.match(raw):
            raise OracleRefuse('value is not a float: %r' % raw)
        return float(raw)
    raise OracleRefuse('unknown --type: %r' % type_spec)


def render_json_value(v):
    if v is True:
        return 'true'
    if v is False:
        return 'false'
    if v is None:
        return 'null'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    return json.dumps(v, ensure_ascii=False)


def render_toml_value(v):
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    return render_json_value(v)


def render_env_value(v):
    if isinstance(v, str):
        return v
    return render_json_value(v)


# --------------------------------------------------------------- decoding
def sniff_decode(data):
    """SPEC v2 sniff order.  Returns (text, enc) where enc is one of
    'utf-8', 'utf-16le', 'utf-16be', 'latin-1'.  Text is LF-normalized.
    Binary (NUL in first 8KB, non-UTF-16) and undecodable UTF-16 refuse.
    Latin-1 is the fallback only when strict UTF-8 fails and no NUL."""
    if data[:2] == b'\xff\xfe':
        try:
            text = data[2:].decode('utf-16-le')
        except UnicodeDecodeError:
            raise OracleRefuse('cannot decode as utf-16 text')
        if '\x00' in text:
            raise OracleRefuse('binary file (U+0000 in utf-16 text)')
        return text.replace('\r\n', '\n'), 'utf-16le'
    if data[:2] == b'\xfe\xff':
        try:
            text = data[2:].decode('utf-16-be')
        except UnicodeDecodeError:
            raise OracleRefuse('cannot decode as utf-16 text')
        if '\x00' in text:
            raise OracleRefuse('binary file (U+0000 in utf-16 text)')
        return text.replace('\r\n', '\n'), 'utf-16be'
    if b'\x00' in data[:8192]:
        raise OracleRefuse('binary file (refusing to decode as text)')
    body = data[3:] if data[:3] == b'\xef\xbb\xbf' else data
    try:
        return body.decode('utf-8').replace('\r\n', '\n'), 'utf-8'
    except UnicodeDecodeError:
        return body.decode('latin-1').replace('\r\n', '\n'), 'latin-1'


def encode_like(text, enc, nl):
    """Re-encode LF text in the file style: newline conversion, BOM rules
    (UTF-16 BOM preserved, UTF-8 written without BOM, Latin-1 strict)."""
    out = text.replace('\n', '\r\n') if nl == 'CRLF' else text
    if enc == 'utf-16le':
        return b'\xff\xfe' + out.encode('utf-16-le')
    if enc == 'utf-16be':
        return b'\xfe\xff' + out.encode('utf-16-be')
    if enc == 'latin-1':
        try:
            return out.encode('latin-1')
        except UnicodeEncodeError:
            raise OracleRefuse('character above U+00FF cannot encode as latin-1')
    return out.encode('utf-8')


def newline_style(data):
    return 'CRLF' if b'\r\n' in data else 'LF'


def has_bom(data):
    return data[:3] == b'\xef\xbb\xbf' or data[:2] in (b'\xff\xfe', b'\xfe\xff')


def lines_of(text):
    if text == '':
        return []
    parts = text.split('\n')
    if parts[-1] == '':
        parts.pop()
    return parts


def elide(line):
    if len(line) > 200:
        return line[:200] + '...[+%d chars]' % (len(line) - 200)
    return line


# ------------------------------------------------------------ text ops
def count_check(found, spec):
    """SPEC: --count accepts N (exact), >=N, or any.  Default exact 1."""
    if spec is None:
        spec = '1'
    if spec == 'any':
        return found >= 0
    if spec.startswith('>='):
        return found >= int(spec[2:])
    if spec.startswith('>'):
        return found > int(spec[1:])
    return found == int(spec)


def apply_replace(text, old, new, count_spec='1'):
    found = text.count(old)
    if not count_check(found, count_spec):
        raise OracleRefuse('count guard failed (expected %s, found %d)' % (count_spec, found))
    return text.replace(old, new), found


def apply_regex(text, pattern, repl, count_spec='1'):
    """re-tooled re.subn over a literal replacement (generator restricts
    REPL to plain text, so no engine-specific group syntax is involved)."""
    found = len(re.findall(pattern, text))
    if not count_check(found, count_spec):
        raise OracleRefuse('count guard failed (expected %s, found %d)' % (count_spec, found))
    return re.sub(pattern, lambda _m: repl, text), found


def apply_append(text, extra):
    return text + extra


def apply_insert_after(text, anchor, new_line):
    """Differential 'insert' op: SPEC has no insert command; the generator
    expresses insertion as a literal replace of anchor+NL.  LF files only."""
    old = anchor + '\n'
    if text.count(old) != 1:
        raise OracleRefuse('insert anchor not unique')
    return text.replace(old, anchor + '\n' + new_line + '\n'), 1


# ------------------------------------------------------------ JSON set
def _skip_ws_comments(s, i):
    n = len(s)
    while i < n:
        if s[i] in ' \t\r\n':
            i += 1
        elif s.startswith('//', i):
            j = s.find('\n', i)
            i = n if j < 0 else j + 1
        elif s.startswith('/*', i):
            j = s.find('*/', i + 2)
            if j < 0:
                raise OracleRefuse('unterminated comment')
            i = j + 2
        else:
            break
    return i


def _scan_string(s, i):
    # s[i] == '"'; returns index just past the closing quote.
    i += 1
    while i < len(s):
        if s[i] == '\\':
            i += 2
            continue
        if s[i] == '"':
            return i + 1
        i += 1
    raise OracleRefuse('unterminated string')


def _scan_value(s, i):
    """Returns (start, end) span of the JSON value at/after i."""
    i = _skip_ws_comments(s, i)
    start = i
    if i >= len(s):
        raise OracleRefuse('unexpected EOF in JSON')
    c = s[i]
    if c == '"':
        return start, _scan_string(s, i)
    if c in '{[':
        depth = 0
        while i < len(s):
            ch = s[i]
            if ch == '"':
                i = _scan_string(s, i)
                continue
            if ch in '{[':
                depth += 1
            elif ch in '}]':
                depth -= 1
                if depth == 0:
                    return start, i + 1
            i += 1
        raise OracleRefuse('unterminated JSON value')
    j = i
    while j < len(s) and s[j] not in ',}] \t\r\n':
        j += 1
    return start, j


def _find_key_span(s, i, segments):
    """Locate the value span for segments inside the object at s[i]=='{'."""
    i = _skip_ws_comments(s, i)
    if i >= len(s) or s[i] != '{':
        raise OracleRefuse('top level is not a JSON object')
    i += 1
    while True:
        i = _skip_ws_comments(s, i)
        if i < len(s) and s[i] == '}':
            raise OracleRefuse('key path not found (surgical)')
        kstart = i
        kend = _scan_string(s, i)
        key = json.loads(s[kstart:kend])
        i = _skip_ws_comments(s, kend)
        if i >= len(s) or s[i] != ':':
            raise OracleRefuse('expected : in JSON object')
        i += 1
        vstart, vend = _scan_value(s, i)
        if key == segments[0]:
            if len(segments) == 1:
                return vstart, vend
            if s[vstart] != '{':
                raise OracleRefuse('key path crosses a non-object')
            return _find_key_span(s, vstart, segments[1:])
        i = _skip_ws_comments(s, vend)
        if i < len(s) and s[i] == ',':
            i += 1
            continue
        if i < len(s) and s[i] == '}':
            raise OracleRefuse('key path not found (surgical)')
        raise OracleRefuse('malformed JSON object')


def _path_exists(obj, segments):
    cur = obj
    for seg in segments:
        if not isinstance(cur, dict) or seg not in cur:
            return False
        cur = cur[seg]
    return True


def _strict_parse_json(text):
    try:
        return json.loads(text)
    except Exception as exc:
        raise OracleRefuse('invalid JSON (%s)' % exc)


def apply_json_set(text, key_path, raw_value, type_spec='auto'):
    """SPEC v3/v4: existing path -> surgical span replace (JSONC tolerant);
    missing path -> refuse in a JSONC file, else rebuild indent-2 + NL.
    Top level must be an object; unparseable JSON refuses."""
    value = typed_value(raw_value, type_spec)
    segments = key_path.split('.')
    stripped = text.lstrip()
    if not stripped.startswith('{'):
        raise OracleRefuse('top level is not a JSON object')
    try:
        vstart, vend = _find_key_span(text, 0, segments)
        rendered = render_json_value(value)
        return text[:vstart] + rendered + text[vend:]
    except OracleRefuse:
        pass
    # Missing path: strict parse decides.  JSONC-only files refuse creation.
    obj = _strict_parse_json(text)
    if _path_exists(obj, segments):
        raise OracleRefuse('internal: path exists but span not found')
    cur = obj
    for seg in segments[:-1]:
        if seg not in cur:
            cur[seg] = {}
        elif not isinstance(cur[seg], dict):
            raise OracleRefuse('key path crosses a non-object')
        cur = cur[seg]
    cur[segments[-1]] = value
    return json.dumps(obj, indent=2, ensure_ascii=False) + '\n'


# ------------------------------------------------------------ TOML set
def _toml_sections(lines):
    """[(start_idx, name)] header positions; root section is name ''."""
    out = [(-1, '')]
    for idx, line in enumerate(lines):
        m = re.match(r'^\s*\[([^\]]+)\]\s*(#.*)?$', line)
        if m:
            out.append((idx, m.group(1).strip()))
    return out


def _toml_value_span(rest):
    """rest = text after '='.  Returns (leading_ws, value_token, trailing).
    Trailing comment/space remainder is preserved verbatim (SPEC v4)."""
    lead_len = len(rest) - len(rest.lstrip(' \t'))
    lead = rest[:lead_len]
    body = rest[lead_len:]
    if body.startswith('"'):
        i = 1
        while i < len(body):
            if body[i] == '\\':
                i += 2
                continue
            if body[i] == '"':
                i += 1
                break
            i += 1
        token, trailing = body[:i], body[i:]
    else:
        j = body.find(' #')
        if j < 0:
            j = len(body)
        token = body[:j].rstrip(' \t')
        trailing = body[len(token):]
    return lead, token, trailing


def apply_toml_set(text, key_path, raw_value, type_spec='auto'):
    """SPEC 2b/v4: surgical span replace in-section (spacing/comments kept);
    missing key created in its section; missing section appended at EOF.
    TOML null refuses rc2.  Lines without structure are preserved text."""
    value = typed_value(raw_value, type_spec)
    if value is None:
        raise OracleRefuse('TOML null refuses rc2')
    if '.' in key_path:
        section, key = key_path.rsplit('.', 1)
    else:
        section, key = '', key_path
    rendered = render_toml_value(value)
    trailing_nl = text.endswith('\n') or text == ''
    lines = lines_of(text)
    sections = _toml_sections(lines)
    sec_range = {}
    for pos, (start, name) in enumerate(sections):
        end = sections[pos + 1][0] if pos + 1 < len(sections) else len(lines)
        sec_range[name] = (start + 1, end)
    if section in sec_range:
        lo, hi = sec_range[section]
        for idx in range(lo, hi):
            m = re.match(r'^(\s*)' + re.escape(key) + r'(\s*)=(.*)$', lines[idx])
            if m:
                lead, _tok, trailing = _toml_value_span(m.group(3))
                lines[idx] = m.group(1) + key + m.group(2) + '=' + lead + rendered + trailing
                out = '\n'.join(lines)
                return out + '\n' if trailing_nl and lines else out
        lines.insert(hi, '%s = %s' % (key, rendered))
        out = '\n'.join(lines)
        return out + '\n' if trailing_nl and lines else out
    if lines and not trailing_nl:
        text = text + '\n'
        lines = lines_of(text)
    lines.append('[%s]' % section)
    lines.append('%s = %s' % (key, rendered))
    return '\n'.join(lines) + '\n'


# --------------------------------------------------------------- env set
def apply_env_set(text, key, value, type_spec='auto'):
    """SPEC 2b/v4: span replace preserving 'export ' prefix and trailing
    comment; missing keys append at EOF; newline values refuse rc2."""
    if '\n' in value or '\r' in value:
        raise OracleRefuse('env value containing newline refuses rc2')
    typed = typed_value(value, type_spec)
    rendered = render_env_value(typed)
    trailing_nl = text.endswith('\n') or text == ''
    lines = lines_of(text)
    pat = re.compile(r'^(\s*(?:export\s+)?' + re.escape(key) + r'\s*=)(\s*)(.*)$')
    for idx, line in enumerate(lines):
        m = pat.match(line)
        if m:
            rest = m.group(3)
            j = rest.find(' #')
            if j < 0:
                valpart, trailing = rest.rstrip(' \t'), rest[len(rest.rstrip(' \t')):]
            else:
                valpart = rest[:j].rstrip(' \t')
                trailing = rest[len(valpart):]
            lines[idx] = m.group(1) + m.group(2) + rendered + trailing
            out = '\n'.join(lines)
            return out + '\n' if trailing_nl and lines else out
    lines.append('%s=%s' % (key, rendered))
    out = '\n'.join(lines)
    return out + '\n' if trailing_nl else out


# ------------------------------------------------------------ read-only
def apply_read_window(text, head=None, tail=None, lines_spec=None):
    lines = lines_of(text)
    if head is not None:
        sel = lines[:head]
    elif tail is not None:
        sel = lines[len(lines) - tail:] if tail > 0 else []
    elif lines_spec is not None:
        a, b = lines_spec
        sel = lines[max(0, a - 1):b]
    else:
        sel = lines
    if not sel:
        return ''
    return '\n'.join(elide(x) for x in sel) + '\n'


def grep_matches(text, pattern, ignore_case=False, max_matches=200):
    flags = re.IGNORECASE if ignore_case else 0
    out = []
    for idx, line in enumerate(lines_of(text), 1):
        if re.search(pattern, line, flags):
            out.append((idx, elide(line)))
            if max_matches and len(out) >= max_matches:
                break
    return out


def check_field(data, path=None):
    """SPEC check line fields (without path).  Exit is composed by caller:
    rc1 when bom=true or json=INVALID.  The json field is only computed
    for *.json/*.jsonc names (suffix gate probed on all four engines)."""
    tier_json = '-'
    name = (path or '').lower()
    try:
        text, enc = sniff_decode(data)
        if enc != 'latin-1' and name.endswith('.json'):
            try:
                json.loads(text)
                tier_json = 'ok'
            except Exception:
                tier_json = 'INVALID'
    except OracleRefuse:
        text = None
    return {
        'bytes': len(data),
        'bom': 'true' if has_bom(data) else 'false',
        'nl': newline_style(data),
        'json': tier_json,
        'sha256': sha256_hex(data)[:12],
    }


def glob_match(relpath, pattern):
    """SPEC v6 segment match: '**' spans segments (incl. zero); '*', '?',
    '[...]' apply within one segment; case-insensitive; a pattern without
    '/' therefore matches top-level names only.  No match -> rc1 (SPEC)."""
    pparts = pattern.split('/')
    rparts = relpath.split('/')

    def rec(pi, ri):
        if pi == len(pparts):
            return ri == len(rparts)
        if pparts[pi] == '**':
            return any(rec(pi + 1, k) for k in range(ri, len(rparts) + 1))
        if ri >= len(rparts):
            return False
        if not fnmatch.fnmatchcase(rparts[ri].lower(), pparts[pi].lower()):
            return False
        return rec(pi + 1, ri + 1)

    return rec(0, 0)