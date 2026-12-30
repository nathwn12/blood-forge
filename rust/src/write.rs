use std::collections::{HashMap};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{mpsc};
use std::time::Duration;
use serde_json::{Map, Value};

use crate::common::*;
use crate::regex::*;

pub(crate) static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);

#[cfg(windows)]
#[repr(C)]
pub(crate) struct ByHandleFileInformation {
    pub(crate) dw_file_attributes: u32,
    pub(crate) ft_creation_time: [u32; 2],
    pub(crate) ft_last_access_time: [u32; 2],
    pub(crate) ft_last_write_time: [u32; 2],
    pub(crate) dw_volume_serial_number: u32,
    pub(crate) n_file_size_high: u32,
    pub(crate) n_file_size_low: u32,
    pub(crate) n_number_of_links: u32,
    pub(crate) n_file_index_high: u32,
    pub(crate) n_file_index_low: u32,
}

#[cfg(windows)]
extern "system" {
    fn GetFileInformationByHandle(
        file: *const std::ffi::c_void,
        info: *mut ByHandleFileInformation,
    ) -> i32;
}

#[cfg(windows)]
pub(crate) fn multi_link_count(p: &Path) -> Option<u32> {
    use std::os::windows::io::AsRawHandle;
    let f = std::fs::File::open(p).ok()?;
    let mut info = ByHandleFileInformation {
        dw_file_attributes: 0,
        ft_creation_time: [0; 2],
        ft_last_access_time: [0; 2],
        ft_last_write_time: [0; 2],
        dw_volume_serial_number: 0,
        n_file_size_high: 0,
        n_file_size_low: 0,
        n_number_of_links: 0,
        n_file_index_high: 0,
        n_file_index_low: 0,
    };
    let ok = unsafe {
        GetFileInformationByHandle(
            f.as_raw_handle() as *const std::ffi::c_void,
            &mut info as *mut ByHandleFileInformation,
        )
    };
    if ok == 0 {
        return None;
    }
    if info.dw_file_attributes & 0x10 != 0 {
        return None;
    }
    Some(info.n_number_of_links)
}

#[cfg(not(windows))]
pub(crate) fn multi_link_count(p: &Path) -> Option<u32> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let md = std::fs::metadata(p).ok()?;
        if !md.is_file() {
            return None;
        }
        return Some(md.nlink() as u32);
    }
    #[cfg(not(unix))]
    {
        let _ = p;
    }
    #[allow(unreachable_code)]
    None
}

pub(crate) fn is_multi_link(p: &Path) -> bool {
    multi_link_count(p).map_or(false, |n| n > 1)
}

pub(crate) fn write_atomic(path: &str, text: &str, backup: bool, sync: bool, orig: Option<&[u8]>, enc: Enc) -> Res<()> {
    let data_owned = encode_text(text, enc).map_err(|e| format!("{path}: {e}"))?;
    let data = data_owned.as_slice();
    let p = Path::new(path);
    // Follow symlinks: writes land on the resolved target (temp+rename in
    // the target directory, backup beside the target). A dangling symlink
    // is a clean error before anything is touched.
    let effective_buf: PathBuf = match std::fs::symlink_metadata(p) {
        Ok(md) if md.file_type().is_symlink() =>
            std::fs::canonicalize(p).map_err(|e| format!("{path}: cannot resolve symlink target: {e}"))?,
        _ => p.to_path_buf(),
    };
    let effective: &Path = &effective_buf;
    let parent: PathBuf = effective
        .parent()
        .filter(|x| !x.as_os_str().is_empty())
        .map(|x| x.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));
    if parent != Path::new(".") && !parent.exists() {
        std::fs::create_dir_all(&parent).map_err(|e| format!("{path}: {e}"))?;
    }
    if backup {
        let bak = format!("{}.pre-edit.bak", effective.display());
        match orig {
            Some(bytes) => {
                std::fs::write(&bak, bytes).map_err(|e| format!("{bak}: {e}"))?;
            }
            None if effective.exists() => {
                let bytes = std::fs::read(effective).map_err(|e| format!("{path}: {e}"))?;
                std::fs::write(&bak, &bytes).map_err(|e| format!("{bak}: {e}"))?;
            }
            None => {}
        }
    }
    if is_multi_link(effective) {
        let mut fh = std::fs::OpenOptions::new()
            .write(true)
            .open(effective)
            .map_err(|e| format!("{path}: {e}"))?;
        if let Err(e) = fh.set_len(0) {
            return Err(format!("{path}: {e}"));
        }
        let r = fh
            .write_all(data)
            .and_then(|_| if sync { fh.sync_all() } else { Ok(()) })
            .and_then(|_| fh.flush());
        drop(fh);
        match r {
            Ok(()) => return Ok(()),
            Err(e) => return Err(format!("{path}: {e}")),
        }
    }
    let mut tmp: PathBuf = PathBuf::new();
    let mut fh: Option<std::fs::File> = None;
    for _ in 0..100 {
        let n = TMP_COUNTER.fetch_add(1, Ordering::SeqCst);
        tmp = parent.join(format!(
            ".edit-{}-{}.tmp",
            std::process::id(),
            n.wrapping_mul(0x9e3779b97f4a7c15)
        ));
        match std::fs::OpenOptions::new().write(true).create_new(true).open(&tmp) {
            Ok(f) => {
                fh = Some(f);
                break;
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(format!("{}: {e}", tmp.display())),
        }
    }
    let mut fh = match fh {
        Some(f) => f,
        None => return Err(format!("{path}: cannot create temp file")),
    };
    let write_res = fh
        .write_all(data)
        .and_then(|_| if sync { fh.sync_all() } else { Ok(()) })
        .and_then(|_| fh.flush());
    drop(fh);
    if let Err(e) = write_res {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("{}: {e}", tmp.display()));
    }
    if let Err(e) = std::fs::rename(&tmp, effective) {
        let _ = std::fs::remove_file(&tmp);
        return Err(format!("{path}: {e}"));
    }
    Ok(())
}

pub(crate) fn apply_replace(
    text: &str,
    old: &str,
    new: &str,
    spec: &CountSpec,
    spec_str: &str,
    nl: &str,
) -> Res<(String, usize)> {
    if old.is_empty() {
        return Err("empty old string".to_string());
    }
    let old_n = to_file_nl(old, nl);
    let new_n = to_file_nl(new, nl);
    if old_n.is_empty() {
        return Err("empty old string".to_string());
    }
    let old_s: &str = &old_n;
    let mut result = String::with_capacity(text.len());
    let mut found = 0usize;
    let mut last = 0usize;
    for (idx, _) in text.match_indices(old_s) {
        found += 1;
        result.push_str(&text[last..idx]);
        result.push_str(&new_n);
        last = idx + old_s.len();
    }
    if !count_ok(found, spec) {
        return Err(format!("expected {spec_str}, found {found}"));
    }
    result.push_str(&text[last..]);
    Ok((result, found))
}

pub(crate) fn parse_int_value(s: &str) -> Res<Value> {
    let t = s.trim();
    if let Ok(i) = t.parse::<i64>() {
        return Ok(Value::from(i));
    }
    if let Ok(u) = t.parse::<u64>() {
        return Ok(Value::from(u));
    }
    Err(format!("invalid int literal: {s:?}"))
}

pub(crate) fn parse_value(raw: &Value, type_name: &str) -> Res<Value> {
    let type_name = if type_name.is_empty() { "auto" } else { type_name };
    if !matches!(type_name, "auto" | "str" | "int" | "bool" | "float") {
        return Err(format!("invalid --type {type_name:?} (expected auto|str|int|bool|float)"));
    }
    let s = match raw.as_str() {
        Some(v) => v,
        None => return Ok(raw.clone()),
    };
    match type_name {
        "str" => Ok(Value::String(s.to_string())),
        "bool" => {
            let low = s.to_lowercase();
            Ok(Value::Bool(matches!(low.as_str(), "true" | "1" | "on" | "yes")))
        }
        "int" => parse_int_value(s),
        "float" => {
            let f: f64 = s
                .trim()
                .parse()
                .map_err(|_| format!("invalid float literal: {s:?}"))?;
            match Value::from(f) {
                Value::Null => Err(format!("invalid float literal: {s:?}")),
                v => Ok(v),
            }
        }
        "auto" => {
            let low = s.to_lowercase();
            if low == "true" || low == "false" {
                return Ok(Value::Bool(low == "true"));
            }
            if let Ok(v) = parse_int_value(s) {
                return Ok(v);
            }
            if let Ok(f) = s.trim().parse::<f64>() {
                if f.is_finite() {
                    if let v @ Value::Number(_) = Value::from(f) {
                        return Ok(v);
                    }
                }
            }
            if low == "null" {
                return Ok(Value::Null);
            }
            Ok(Value::String(s.to_string()))
        }
        _ => Err(format!("invalid --type {type_name:?} (expected auto|str|int|bool|float)")),
    }
}

pub(crate) fn value_to_key_string(v: &Value) -> Res<String> {
    match v {
        Value::String(s) => Ok(s.clone()),
        Value::Number(n) => Ok(n.to_string()),
        Value::Bool(b) => Ok(b.to_string()),
        _ => Err("key must be a string".to_string()),
    }
}

pub(crate) fn json_skip_ws(b: &[u8], mut i: usize) -> usize {
    while i < b.len() && matches!(b[i], b' ' | b'\t' | b'\n' | b'\r') {
        i += 1;
    }
    i
}

pub(crate) fn json_scan_string(b: &[u8], start: usize) -> Option<usize> {
    if b.get(start) != Some(&b'"') {
        return None;
    }
    let mut i = start + 1;
    while i < b.len() {
        match b[i] {
            b'\\' => i += 2,
            b'"' => return Some(i + 1),
            _ => i += 1,
        }
    }
    None
}

pub(crate) fn json_value_span(b: &[u8], start: usize) -> Option<(usize, usize)> {
    let s = json_skip_ws(b, start);
    let c = *b.get(s)?;
    match c {
        b'"' => Some((s, json_scan_string(b, s)?)),
        b'{' | b'[' => {
            let close = if c == b'{' { b'}' } else { b']' };
            let mut depth = 0usize;
            let mut i = s;
            while i < b.len() {
                match b[i] {
                    b'"' => {
                        i = json_scan_string(b, i)?;
                    }
                    ch if ch == c => {
                        depth += 1;
                        i += 1;
                    }
                    ch if ch == close => {
                        if depth == 0 {
                            return None;
                        }
                        depth -= 1;
                        i += 1;
                        if depth == 0 {
                            return Some((s, i));
                        }
                    }
                    _ => i += 1,
                }
            }
            None
        }
        _ => {
            let mut i = s;
            while i < b.len() && !matches!(b[i], b',' | b'}' | b']' | b' ' | b'\t' | b'\n' | b'\r') {
                i += 1;
            }
            if i == s {
                None
            } else {
                Some((s, i))
            }
        }
    }
}

pub(crate) fn json_member_value_span(b: &[u8], obj_start: usize, want: &str) -> Option<(usize, usize)> {
    let mut i = json_skip_ws(b, obj_start);
    if b.get(i) != Some(&b'{') {
        return None;
    }
    i += 1;
    i = json_skip_ws(b, i);
    if b.get(i) == Some(&b'}') {
        return None;
    }
    let mut found: Option<(usize, usize)> = None;
    loop {
        i = json_skip_ws(b, i);
        let key_start = i;
        let key_end = json_scan_string(b, i)?;
        let key_slice = std::str::from_utf8(b.get(key_start..key_end)?).ok()?;
        let decoded: String = serde_json::from_str(key_slice).ok()?;
        i = json_skip_ws(b, key_end);
        if b.get(i) != Some(&b':') {
            return None;
        }
        i += 1;
        let (vs, ve) = json_value_span(b, i)?;
        if decoded == want {
            found = Some((vs, ve));
        }
        i = json_skip_ws(b, ve);
        match b.get(i) {
            Some(b',') => {
                i += 1;
            }
            Some(b'}') => break,
            _ => return None,
        }
    }
    found
}

pub(crate) fn json_find_path_span(text: &str, keys: &[String]) -> Option<(usize, usize)> {
    let b = text.as_bytes();
    let mut pos = json_skip_ws(b, 0);
    for (idx, key) in keys.iter().enumerate() {
        let (vs, ve) = json_member_value_span(b, pos, key)?;
        if idx + 1 == keys.len() {
            return Some((vs, ve));
        }
        pos = vs;
    }
    None
}

pub(crate) fn json_path_exists(v: &Value, keys: &[String]) -> bool {
    let mut cur = v;
    for k in keys {
        match cur {
            Value::Object(m) => match m.get(k) {
                Some(nxt) => cur = nxt,
                None => return false,
            },
            _ => return false,
        }
    }
    true
}

// JSONC masking: blank comments (outside strings) and trailing commas to
// spaces, preserving byte length/offsets and newlines inside block comments,
// so the strict scanner/parser run on the masked text map onto the original.
pub(crate) fn jsonc_mask(text: &str) -> String {
    let mut b: Vec<u8> = text.as_bytes().to_vec();
    let mut i = 0usize;
    while i < b.len() {
        match b[i] {
            b'"' => {
                i += 1;
                while i < b.len() {
                    if b[i] == b'\\' {
                        i += 2;
                    } else if b[i] == b'"' {
                        i += 1;
                        break;
                    } else {
                        i += 1;
                    }
                }
            }
            b'/' if b.get(i + 1) == Some(&b'/') => {
                while i < b.len() && b[i] != b'\n' && b[i] != b'\r' {
                    b[i] = b' ';
                    i += 1;
                }
            }
            b'/' if b.get(i + 1) == Some(&b'*') => {
                b[i] = b' ';
                if let Some(s) = b.get_mut(i + 1) {
                    *s = b' ';
                }
                i += 2;
                while i < b.len() {
                    if b[i] == b'*' && b.get(i + 1) == Some(&b'/') {
                        b[i] = b' ';
                        if let Some(s) = b.get_mut(i + 1) {
                            *s = b' ';
                        }
                        i += 2;
                        break;
                    }
                    if b[i] != b'\n' && b[i] != b'\r' {
                        b[i] = b' ';
                    }
                    i += 1;
                }
            }
            _ => i += 1,
        }
    }
    let mut i = 0usize;
    while i < b.len() {
        if b[i] == b'"' {
            i += 1;
            while i < b.len() {
                if b[i] == b'\\' {
                    i += 2;
                } else if b[i] == b'"' {
                    i += 1;
                    break;
                } else {
                    i += 1;
                }
            }
            continue;
        }
        if b[i] == b',' {
            let mut j = i + 1;
            while j < b.len() && matches!(b[j], b' ' | b'\t' | b'\n' | b'\r') {
                j += 1;
            }
            if j < b.len() && matches!(b[j], b'}' | b']') {
                b[i] = b' ';
            }
        }
        i += 1;
    }
    String::from_utf8(b).unwrap_or_else(|_| text.to_string())
}

pub(crate) fn apply_jsonc_set(
    text: &str,
    keys: &[String],
    leaf: &Value,
    key: &str,
    strict_err: String,
) -> Res<String> {
    let masked = jsonc_mask(text);
    if masked == text {
        return Err(strict_err);
    }
    let parsed = serde_json::from_str::<Value>(&masked).map_err(|_| strict_err)?;
    if !matches!(parsed, Value::Object(_)) {
        return Err("top level is not a JSON object".to_string());
    }
    if json_path_exists(&parsed, keys) {
        if let Some((s, e)) = json_find_path_span(&masked, keys) {
            if s <= e && e <= text.len() && text.is_char_boundary(s) && text.is_char_boundary(e) {
                if let Ok(new_json) = serde_json::to_string(leaf) {
                    let mut out = String::with_capacity(text.len() - (e - s) + new_json.len());
                    out.push_str(&text[..s]);
                    out.push_str(&new_json);
                    out.push_str(&text[e..]);
                    return Ok(out);
                }
            }
        }
        return Err(format!("cannot surgically set {key} in JSONC file"));
    }
    Err(format!(
        "cannot create {key} in JSONC file (comments would be lost)"
    ))
}

pub(crate) fn apply_json_set(text: &str, key: &str, value: &Value, type_name: &str) -> Res<String> {
    let strict = serde_json::from_str::<Value>(text);
    let keys: Vec<String> = key.split('.').map(|x| x.to_string()).collect();
    let leaf = parse_value(value, type_name)?;
    let parsed = match strict {
        Ok(v) => v,
        Err(e) => {
            return apply_jsonc_set(text, &keys, &leaf, key, e.to_string());
        }
    };
    if !matches!(parsed, Value::Object(_)) {
        return Err("top level is not a JSON object".to_string());
    }
    if json_path_exists(&parsed, &keys) {
        if let Some((s, e)) = json_find_path_span(text, &keys) {
            if s <= e && e <= text.len() && text.is_char_boundary(s) && text.is_char_boundary(e) {
                if let Ok(new_json) = serde_json::to_string(&leaf) {
                    let mut out = String::with_capacity(text.len() - (e - s) + new_json.len());
                    out.push_str(&text[..s]);
                    out.push_str(&new_json);
                    out.push_str(&text[e..]);
                    return Ok(out);
                }
            }
        }
    }
    let mut map = match parsed {
        Value::Object(m) => m,
        _ => return Err("top level is not a JSON object".to_string()),
    };
    fn set_in(m: &mut Map<String, Value>, keys: &[String], leaf: Value) {
        if keys.is_empty() {
            return;
        }
        if keys.len() <= 1 {
            m.insert(keys[0].clone(), leaf);
            return;
        }
        let entry = m
            .entry(keys[0].clone())
            .or_insert_with(|| Value::Object(Map::new()));
        if !matches!(entry, Value::Object(_)) {
            *entry = Value::Object(Map::new());
        }
        if let Value::Object(nxt) = entry {
            set_in(nxt, &keys[1..], leaf);
        }
    }
    set_in(&mut map, &keys, leaf);
    let mut out = serde_json::to_string_pretty(&Value::Object(map))
        .map_err(|e| e.to_string())?;
    out.push('\n');
    Ok(to_file_nl(&out, dominant_nl(text)).into_owned())
}

pub(crate) fn toml_basic_quote(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 || (c as u32) == 0x7f => {
                out.push_str(&format!("\\u{:04X}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

pub(crate) fn toml_serialize(v: &Value) -> Res<String> {
    match v {
        Value::Null => Err("toml-set: null values are not supported".to_string()),
        Value::Bool(b) => Ok(b.to_string()),
        Value::Number(n) => Ok(n.to_string()),
        Value::String(s) => Ok(toml_basic_quote(s)),
        Value::Array(a) => {
            let mut parts: Vec<String> = Vec::new();
            for el in a {
                parts.push(toml_serialize(el)?);
            }
            Ok(format!("[{}]", parts.join(", ")))
        }
        Value::Object(m) => {
            let mut parts: Vec<String> = Vec::new();
            for (k, val) in m {
                parts.push(format!(
                    "{} = {}",
                    toml_render_segment(k),
                    toml_serialize(val)?
                ));
            }
            Ok(format!("{{{}}}", parts.join(", ")))
        }
    }
}

pub(crate) fn toml_render_segment(s: &str) -> String {
    if !s.is_empty()
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
    {
        s.to_string()
    } else {
        toml_basic_quote(s)
    }
}

pub(crate) fn toml_scan_basic(b: &[u8], start: usize) -> Option<usize> {
    if b.get(start) != Some(&b'"') {
        return None;
    }
    let mut i = start + 1;
    while i < b.len() {
        match b[i] {
            b'\\' => i += 2,
            b'"' => return Some(i + 1),
            _ => i += 1,
        }
    }
    None
}

pub(crate) fn toml_scan_literal(b: &[u8], start: usize) -> Option<usize> {
    if b.get(start) != Some(&b'\'') {
        return None;
    }
    let mut i = start + 1;
    while i < b.len() {
        if b[i] == b'\'' {
            return Some(i + 1);
        }
        i += 1;
    }
    None
}

pub(crate) fn toml_decode_basic(token: &str) -> Option<String> {
    let inner = token.get(1..token.len().saturating_sub(1))?;
    let mut out = String::new();
    let mut chars = inner.chars();
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match chars.next()? {
            'n' => out.push('\n'),
            't' => out.push('\t'),
            'r' => out.push('\r'),
            'b' => out.push('\u{8}'),
            'f' => out.push('\u{c}'),
            '"' => out.push('"'),
            '\\' => out.push('\\'),
            'u' => {
                let hex: String = chars.by_ref().take(4).collect();
                if hex.len() != 4 {
                    return None;
                }
                out.push(char::from_u32(u32::from_str_radix(&hex, 16).ok()?)?);
            }
            'U' => {
                let hex: String = chars.by_ref().take(8).collect();
                if hex.len() != 8 {
                    return None;
                }
                out.push(char::from_u32(u32::from_str_radix(&hex, 16).ok()?)?);
            }
            other => out.push(other),
        }
    }
    Some(out)
}

pub(crate) fn toml_parse_key_segments(s: &str) -> Option<Vec<String>> {
    let b = s.as_bytes();
    let mut segs: Vec<String> = Vec::new();
    let mut i = 0usize;
    while i < b.len() && matches!(b[i], b' ' | b'\t') {
        i += 1;
    }
    if i >= b.len() {
        return Some(segs);
    }
    loop {
        while i < b.len() && matches!(b[i], b' ' | b'\t') {
            i += 1;
        }
        if i >= b.len() {
            return None;
        }
        if b[i] == b'"' {
            let end = toml_scan_basic(b, i)?;
            segs.push(toml_decode_basic(s.get(i..end)?)?);
            i = end;
        } else if b[i] == b'\'' {
            let end = toml_scan_literal(b, i)?;
            segs.push(s.get(i + 1..end - 1)?.to_string());
            i = end;
        } else {
            let start = i;
            while i < b.len() && !matches!(b[i], b'.' | b' ' | b'\t' | b'\r' | b'\n') {
                i += 1;
            }
            if i == start {
                return None;
            }
            segs.push(s.get(start..i)?.to_string());
        }
        while i < b.len() && matches!(b[i], b' ' | b'\t') {
            i += 1;
        }
        if i >= b.len() {
            break;
        }
        if b[i] == b'.' {
            i += 1;
            continue;
        }
        return None;
    }
    Some(segs)
}

pub(crate) fn split_preserve_lines(text: &str) -> Vec<(String, String)> {
    let b = text.as_bytes();
    let mut out: Vec<(String, String)> = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < b.len() {
        if b[i] == b'\n' {
            let mut content_end = i;
            if content_end > start && b[content_end - 1] == b'\r' {
                content_end -= 1;
            }
            let content = text.get(start..content_end).unwrap_or("").to_string();
            let ending = text.get(content_end..=i).unwrap_or("\n").to_string();
            out.push((content, ending));
            i += 1;
            start = i;
        } else {
            i += 1;
        }
    }
    if start < b.len() {
        out.push((text.get(start..).unwrap_or("").to_string(), String::new()));
    }
    out
}

pub(crate) fn join_preserve_lines(lines: &[(String, String)]) -> String {
    let mut out = String::new();
    for (c, e) in lines {
        out.push_str(c);
        out.push_str(e);
    }
    out
}

pub(crate) fn toml_header(content: &str) -> Option<(Vec<String>, bool)> {
    let t = content.trim_start();
    let b = t.as_bytes();
    if b.get(0) != Some(&b'[') {
        return None;
    }
    let array = b.get(1) == Some(&b'[');
    let start = if array { 2 } else { 1 };
    let mut i = start;
    let mut close: Option<usize> = None;
    while i < b.len() {
        match b[i] {
            b'"' => {
                i = toml_scan_basic(b, i)?;
            }
            b'\'' => {
                i = toml_scan_literal(b, i)?;
            }
            b']' => {
                if array {
                    if b.get(i + 1) == Some(&b']') {
                        close = Some(i);
                        break;
                    } else {
                        i += 1;
                    }
                } else {
                    close = Some(i);
                    break;
                }
            }
            _ => i += 1,
        }
    }
    let close = close?;
    let after = t.get(close + if array { 2 } else { 1 }..)?;
    let after_trim = after.trim_start();
    if !after_trim.is_empty() && !after_trim.starts_with('#') {
        return None;
    }
    let inner = t.get(start..close)?.trim();
    let segs = toml_parse_key_segments(inner)?;
    Some((segs, array))
}

pub(crate) fn toml_key_line(content: &str) -> Option<(Vec<String>, usize, usize, bool)> {
    let b = content.as_bytes();
    let mut i = 0usize;
    let mut eq: Option<usize> = None;
    while i < b.len() {
        match b[i] {
            b'"' => {
                i = toml_scan_basic(b, i)?;
            }
            b'\'' => {
                i = toml_scan_literal(b, i)?;
            }
            b'#' => return None,
            b'=' => {
                eq = Some(i);
                break;
            }
            _ => i += 1,
        }
    }
    let eq = eq?;
    let key_part = content.get(..eq)?.trim();
    if key_part.is_empty() {
        return None;
    }
    let segs = toml_parse_key_segments(key_part)?;
    if segs.is_empty() {
        return None;
    }
    let mut vs = eq + 1;
    while vs < b.len() && matches!(b[vs], b' ' | b'\t') {
        vs += 1;
    }
    let mut depth: i64 = 0;
    let mut j = vs;
    let mut comment: Option<usize> = None;
    while j < b.len() {
        match b[j] {
            b'"' => {
                j = toml_scan_basic(b, j).unwrap_or(b.len());
            }
            b'\'' => {
                j = toml_scan_literal(b, j).unwrap_or(b.len());
            }
            b'[' | b'{' => {
                depth += 1;
                j += 1;
            }
            b']' | b'}' => {
                depth -= 1;
                j += 1;
            }
            b'#' => {
                comment = Some(j);
                break;
            }
            _ => j += 1,
        }
    }
    let multiline = depth > 0;
    let mut ve = comment.unwrap_or(b.len());
    while ve > vs && matches!(b[ve - 1], b' ' | b'\t') {
        ve -= 1;
    }
    Some((segs, vs, ve, multiline))
}

pub(crate) fn toml_next_header(lines: &[(String, String)], from: usize) -> Option<usize> {
    (from..lines.len()).find(|&k| toml_header(&lines[k].0).is_some())
}

pub(crate) fn apply_toml_set(text: &str, key: &str, value: &Value, type_name: &str) -> Res<String> {
    let segs_all =
        toml_parse_key_segments(key).ok_or_else(|| format!("invalid toml key {key:?}"))?;
    if segs_all.is_empty() {
        return Err(format!("invalid toml key {key:?}"));
    }
    let leaf = parse_value(value, type_name)?;
    if matches!(leaf, Value::Null) {
        return Err("toml-set: null values are not supported".to_string());
    }
    let serialized = toml_serialize(&leaf)?;
    let nl: &str = if text.is_empty() {
        "\n"
    } else {
        dominant_nl(text)
    };
    let mut lines = split_preserve_lines(text);
    let n = segs_all.len();
    let mut split: i64 = if n == 1 {
        0
    } else {
        (n - 1) as i64
    };
    while split >= 0 {
        let sp = split as usize;
        if n > 1 && sp == 0 {
            break;
        }
        let section_segs: Vec<String> = segs_all[..sp].to_vec();
        let leaf_segs: Vec<String> = segs_all[sp..].to_vec();
        let (span_start, span_end): (usize, usize) = if section_segs.is_empty() {
            let end = toml_next_header(&lines, 0).unwrap_or(lines.len());
            (0, end)
        } else {
            let mut found: Option<usize> = None;
            for k in 0..lines.len() {
                if let Some((hsegs, harray)) = toml_header(&lines[k].0) {
                    if hsegs == section_segs {
                        if harray {
                            return Err(
                                "toml-set: [[array]] sections are not supported".to_string()
                            );
                        }
                        found = Some(k);
                        break;
                    }
                }
            }
            match found {
                Some(h) => {
                    let end = toml_next_header(&lines, h + 1).unwrap_or(lines.len());
                    (h + 1, end)
                }
                None => {
                    split -= 1;
                    continue;
                }
            }
        };
        for k in span_start..span_end {
            if let Some((ksegs, vs, ve, multiline)) = toml_key_line(&lines[k].0) {
                if ksegs == leaf_segs {
                    if multiline {
                        return Err(
                            "toml-set: multi-line values are not supported".to_string()
                        );
                    }
                    let content = &lines[k].0;
                    if vs > content.len() || ve > content.len() || vs > ve {
                        return Err("toml-set: cannot parse value span".to_string());
                    }
                    let mut new_content =
                        String::with_capacity(content.len() + serialized.len());
                    new_content.push_str(content.get(..vs).unwrap_or(""));
                    new_content.push_str(&serialized);
                    new_content.push_str(content.get(ve..).unwrap_or(""));
                    lines[k].0 = new_content;
                    return Ok(join_preserve_lines(&lines));
                }
            }
        }
        let mut insert_pos = span_end;
        while insert_pos > span_start && lines[insert_pos - 1].0.trim().is_empty() {
            insert_pos -= 1;
        }
        if insert_pos == lines.len()
            && insert_pos > 0
            && lines[insert_pos - 1].1.is_empty()
        {
            lines[insert_pos - 1].1 = nl.to_string();
        }
        let key_rendered: Vec<String> =
            leaf_segs.iter().map(|s| toml_render_segment(s)).collect();
        let new_line = format!("{} = {}", key_rendered.join("."), serialized);
        lines.insert(insert_pos, (new_line, nl.to_string()));
        return Ok(join_preserve_lines(&lines));
    }
    let section_segs_last: Vec<String> = segs_all[..n - 1].to_vec();
    if !lines.is_empty() && lines[lines.len() - 1].1.is_empty() {
        let last = lines.len() - 1;
        lines[last].1 = nl.to_string();
    }
    let sec_rendered: Vec<String> = section_segs_last
        .iter()
        .map(|s| toml_render_segment(s))
        .collect();
    lines.push((format!("[{}]", sec_rendered.join(".")), nl.to_string()));
    let last_seg = segs_all[n - 1].clone();
    lines.push((
        format!("{} = {}", toml_render_segment(&last_seg), serialized),
        nl.to_string(),
    ));
    Ok(join_preserve_lines(&lines))
}

pub(crate) fn env_serialize_value(v: &Value) -> Res<String> {
    let s: String = match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        Value::Bool(b) => b.to_string(),
        Value::Null => return Err("env-set: null values are not supported".to_string()),
        _ => return Err("env-set: value must be a scalar".to_string()),
    };
    if s.contains('\n') || s.contains('\r') {
        return Err("env-set: newline in value is not supported".to_string());
    }
    let needs_quote = s
        .chars()
        .any(|c| matches!(c, ' ' | '\t' | '#' | '"' | '\''));
    if !needs_quote {
        return Ok(s);
    }
    let escaped = s.replace('\\', "\\\\").replace('"', "\\\"");
    Ok(format!("\"{escaped}\""))
}

pub(crate) fn env_match_eq(content: &str, key: &str) -> Option<usize> {
    let b = content.as_bytes();
    let try_at = |from: usize| -> Option<usize> {
        if content.get(from..)?.starts_with(key) {
            let mut m = from + key.len();
            while m < b.len() && matches!(b[m], b' ' | b'\t') {
                m += 1;
            }
            if b.get(m) == Some(&b'=') {
                return Some(m);
            }
        }
        None
    };
    let mut i = 0usize;
    while i < b.len() && matches!(b[i], b' ' | b'\t') {
        i += 1;
    }
    if let Some(eq) = try_at(i) {
        return Some(eq);
    }
    if content.get(i..).map_or(false, |t| t.starts_with("export")) {
        let j = i + 6;
        if j < b.len() && matches!(b[j], b' ' | b'\t') {
            let mut k = j;
            while k < b.len() && matches!(b[k], b' ' | b'\t') {
                k += 1;
            }
            if let Some(eq) = try_at(k) {
                return Some(eq);
            }
        }
    }
    None
}

pub(crate) fn env_value_end(content: &str, start: usize) -> usize {
    let b = content.as_bytes();
    if b.get(start) == Some(&b'"') {
        let mut i = start + 1;
        while i < b.len() {
            match b[i] {
                b'\\' => i += 2,
                b'"' => return i + 1,
                _ => i += 1,
            }
        }
        return b.len();
    }
    if b.get(start) == Some(&b'\'') {
        let mut i = start + 1;
        while i < b.len() {
            if b[i] == b'\'' {
                return i + 1;
            }
            i += 1;
        }
        return b.len();
    }
    let mut i = start;
    while i < b.len() {
        if b[i] == b'#' && i > 0 && matches!(b[i - 1], b' ' | b'\t') {
            let mut end = i;
            while end > 0 && matches!(b[end - 1], b' ' | b'\t') {
                end -= 1;
            }
            return end;
        }
        i += 1;
    }
    b.len()
}

pub(crate) fn apply_env_set(text: &str, key: &str, value: &Value) -> Res<String> {
    if key.is_empty()
        || key
            .chars()
            .any(|c| c.is_whitespace() || matches!(c, '=' | '#' | '"' | '\''))
    {
        return Err(format!("env-set: invalid key {key:?}"));
    }
    let serialized = env_serialize_value(value)?;
    let nl: &str = if text.is_empty() {
        "\n"
    } else {
        dominant_nl(text)
    };
    let mut lines = split_preserve_lines(text);
    for line in lines.iter_mut() {
        if let Some(eq) = env_match_eq(&line.0, key) {
            let b = line.0.as_bytes();
            let mut vstart = eq + 1;
            while vstart < b.len() && matches!(b[vstart], b' ' | b'\t') {
                vstart += 1;
            }
            let vend = env_value_end(&line.0, vstart);
            let mut new_content = String::with_capacity(line.0.len() + serialized.len());
            new_content.push_str(line.0.get(..vstart).unwrap_or(""));
            new_content.push_str(&serialized);
            new_content.push_str(line.0.get(vend..).unwrap_or(""));
            line.0 = new_content;
            return Ok(join_preserve_lines(&lines));
        }
    }
    if !lines.is_empty() && lines[lines.len() - 1].1.is_empty() {
        let last = lines.len() - 1;
        lines[last].1 = nl.to_string();
    }
    lines.push((format!("{key}={serialized}"), nl.to_string()));
    Ok(join_preserve_lines(&lines))
}

pub(crate) fn python_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(true),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

pub(crate) fn op_bool(op: &Value, key: &str, default: bool) -> bool {
    match op.get(key) {
        Some(v) => python_truthy(v),
        None => default,
    }
}

pub(crate) fn op_str_field(op: &Value, keys: &[&str]) -> Option<String> {
    for k in keys {
        if let Some(v) = op.get(*k) {
            match v {
                Value::String(s) => return Some(s.clone()),
                Value::Number(n) => return Some(n.to_string()),
                Value::Bool(b) => return Some(b.to_string()),
                Value::Null => return None,
                _ => return None,
            }
        }
    }
    None
}

pub(crate) fn op_count_spec_str(op: &Value) -> String {
    match op.get("count") {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        _ => "1".to_string(),
    }
}

pub(crate) fn op_expect_hash(op: &Value) -> Option<String> {
    for k in ["hash", "expect_hash", "expectHash"] {
        if let Some(v) = op.get(k) {
            match v {
                Value::String(s) if !s.is_empty() => return Some(s.clone()),
                Value::Number(n) => return Some(n.to_string()),
                _ => {}
            }
        }
    }
    None
}

pub(crate) fn op_files(op: &Value) -> Res<Vec<String>> {
    if let Some(arr) = op.get("files").and_then(|v| v.as_array()) {
        let mut out: Vec<String> = Vec::new();
        for v in arr {
            match v {
                Value::String(s) => out.push(s.clone()),
                Value::Number(n) => out.push(n.to_string()),
                _ => return Err("files must be strings".to_string()),
            }
        }
        return Ok(out);
    }
    if let Some(f) = op_str_field(op, &["file", "path"]) {
        return Ok(vec![f]);
    }
    Err("missing files".to_string())
}

pub(crate) fn op_i64_field(op: &Value, key: &str) -> Option<i64> {
    match op.get(key) {
        Some(Value::Number(n)) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
        Some(Value::String(s)) => s.trim().parse::<i64>().ok(),
        _ => None,
    }
}

pub(crate) fn op_lines_param(op: &Value) -> Option<String> {
    match op.get("lines") {
        Some(Value::String(s)) => Some(s.clone()),
        Some(Value::Array(a)) if a.len() >= 2 => {
            let x = a[0].as_i64().unwrap_or(1);
            let y = a[1].as_i64().unwrap_or(0);
            Some(format!("{x}-{y}"))
        }
        _ => None,
    }
}

pub(crate) fn op_text(op: &Value) -> Res<String> {
    match op.get("text") {
        None | Some(Value::Null) => {}
        Some(Value::String(s)) => return Ok(s.clone()),
        Some(_) => return Err("text must be a string".to_string()),
    }
    for key in ["from", "from_file"] {
        if let Some(v) = op.get(key) {
            if python_truthy(v) {
                if let Some(from) = op_str_field(op, &[key]) {
                    return Ok(read_source_text(&from)?);
                }
            }
        }
    }
    Err("missing text".to_string())
}

#[derive(Clone)]
pub(crate) struct FileState {
    pub(crate) path: String,
    pub(crate) orig_raw: Option<Vec<u8>>,
    pub(crate) orig_text: Option<String>,
    pub(crate) cur: Option<String>,
    pub(crate) enc: Enc,
    pub(crate) backup: bool,
    pub(crate) sync: bool,
    pub(crate) deleted: bool,
    pub(crate) created_via_rename: bool,
    pub(crate) baseline_text: Option<String>,
    pub(crate) disk_source: bool,
    pub(crate) rename_nl: Option<&'static str>,
    pub(crate) moved_to: Option<String>,
}

pub(crate) fn load_state(path: &str) -> Res<FileState> {
    match std::fs::read(path) {
        Ok(raw) => {
            let (text, enc) = decode_target(&raw, path)?;
            Ok(FileState {
                path: path.to_string(),
                orig_raw: Some(raw),
                orig_text: Some(text.clone()),
                cur: Some(text),
                enc,
                backup: true,
                sync: true,
                deleted: false,
                created_via_rename: false,
                baseline_text: None,
                disk_source: true,
                rename_nl: None,
                moved_to: None,
            })
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(FileState {
            path: path.to_string(),
            orig_raw: None,
            orig_text: None,
            cur: None,
            enc: Enc::Utf8,
            backup: true,
            sync: true,
            deleted: false,
            created_via_rename: false,
            baseline_text: None,
            disk_source: false,
            rename_nl: None,
            moved_to: None,
        }),
        Err(e) => Err(format!("{path}: {e}")),
    }
}

pub(crate) fn apply_in_memory(st: &mut FileState, op: &Value) -> Res<String> {
    let kind = op_str_field(op, &["op"]).unwrap_or_default();
    if op.get("backup").is_some() {
        st.backup = op_bool(op, "backup", true);
    }
    if op.get("sync").is_some() {
        st.sync = op_bool(op, "sync", true);
    }
    if st.deleted {
        return Err(format!("{}: file deleted", st.path));
    }
    if let Some(exp) = op_expect_hash(op) {
        if let Some(raw) = &st.orig_raw {
            guard_hash(&st.path, raw, st.cur.as_deref(), st.enc, &exp)?;
        }
    }
    match kind.as_str() {
        "write" => {
            let text = op_text(op)?;
            check_json(&st.path, &text)?;
            let n = text.len();
            validate_encodable(&text, st.enc, &st.path)?;
            st.cur = Some(text);
            Ok(format!("written {} ({} bytes)", st.path, n))
        }
        "toml-set" | "env-set" => {
            if st.cur.is_none() {
                return Err(format!("{}: file does not exist", st.path));
            }
            let key_v = op.get("key").cloned().unwrap_or(Value::Null);
            let key = value_to_key_string(&key_v)
                .map_err(|e| format!("{}: {e}", st.path))?;
            let value = op.get("value").cloned().unwrap_or(Value::Null);
            let cur_owned = st.cur.clone().unwrap_or_default();
            let result = if kind == "toml-set" {
                let type_name =
                    op_str_field(op, &["type"]).unwrap_or_else(|| "auto".to_string());
                apply_toml_set(&cur_owned, &key, &value, &type_name)
            } else {
                apply_env_set(&cur_owned, &key, &value)
            }
            .map_err(|e| format!("{}: {e}", st.path))?;
            validate_encodable(&result, st.enc, &st.path)?;
            st.cur = Some(result);
            Ok(format!("set {key} in {}", st.path))
        }
        "append" | "replace" | "regex" | "json-set" | "set" => {
            if st.cur.is_none() {
                return Err(format!("{}: file not found", st.path));
            }
            let nl = dominant_nl(st.cur.as_deref().unwrap_or(""));
            let cur: &str = st.cur.as_deref().unwrap_or("");
            match kind.as_str() {
                "append" => {
                    let frag = op_text(op)?;
                    let frag_n = to_file_nl(&frag, nl);
                    let new = format!("{cur}{frag_n}");
                    check_json(&st.path, &new)?;
                    let r = format!("appended {}", st.path);
                    validate_encodable(&new, st.enc, &st.path)?;
                    st.cur = Some(new);
                    Ok(r)
                }
                "replace" => {
                    let old = op_str_field(op, &["old"])
                        .ok_or_else(|| "missing old".to_string())?;
                    let new = op_str_field(op, &["new"])
                        .ok_or_else(|| "missing new".to_string())?;
                    let spec_str = op_count_spec_str(op);
                    let spec = parse_count(&spec_str)
                        .map_err(|e| format!("{}: count guard failed ({e})", st.path))?;
                    let (result, found) = apply_replace(cur, &old, &new, &spec, &spec_str, nl)
                        .map_err(|e| format!("{}: count guard failed ({e})", st.path))?;
                    check_json(&st.path, &result)?;
                    validate_encodable(&result, st.enc, &st.path)?;
                    st.cur = Some(result);
                    Ok(format!("{found} replacement(s) in {}", st.path))
                }
                "regex" => {
                    let pattern = op_str_field(op, &["pattern", "old"])
                        .ok_or_else(|| "missing pattern".to_string())?;
                    let new = op_str_field(op, &["new", "repl", "replacement"])
                        .ok_or_else(|| "missing new".to_string())?;
                    let spec_str = op_count_spec_str(op);
                    let spec = parse_count(&spec_str)
                        .map_err(|e| format!("{}: count guard failed ({e})", st.path))?;
                    let (result, found) = apply_regex(cur, &pattern, &new, &spec, &spec_str, nl)
                        .map_err(|e| format!("{}: {e}", st.path))?;
                    check_json(&st.path, &result)?;
                    validate_encodable(&result, st.enc, &st.path)?;
                    st.cur = Some(result);
                    Ok(format!("{found} replacement(s) in {}", st.path))
                }
                _ => {
                    let key_v = op.get("key").cloned().unwrap_or(Value::Null);
                    let key = value_to_key_string(&key_v)
                        .map_err(|e| format!("{}: {e}", st.path))?;
                    let value = op.get("value").cloned().unwrap_or(Value::Null);
                    let type_name = op_str_field(op, &["type"]).unwrap_or_else(|| "auto".to_string());
                    let result = apply_json_set(cur, &key, &value, &type_name)
                        .map_err(|e| format!("{}: {e}", st.path))?;
                    check_json_tolerant(&st.path, &result)?;
                    validate_encodable(&result, st.enc, &st.path)?;
                    st.cur = Some(result);
                    Ok(format!("set {key} in {}", st.path))
                }
            }
        }
        _ => Err(format!("unknown file op '{kind}'")),
    }
}

pub(crate) fn truncate_chars(s: &str, n: usize) -> String {
    if s.chars().count() > n {
        let head: String = s.chars().take(n).collect();
        format!("{head}\n...[truncated]")
    } else {
        s.to_string()
    }
}

#[cfg(windows)]
pub(crate) fn terminate_pid(pid: u32) {
    extern "system" {
        fn OpenProcess(access: u32, inherit: i32, pid: u32) -> *mut std::ffi::c_void;
        fn TerminateProcess(handle: *mut std::ffi::c_void, code: u32) -> i32;
        fn CloseHandle(handle: *mut std::ffi::c_void) -> i32;
    }
    unsafe {
        let h = OpenProcess(0x0001, 0, pid);
        if !h.is_null() {
            TerminateProcess(h, 1);
            CloseHandle(h);
        }
    }
}

pub(crate) fn core_run(op: &Value) -> Res<String> {
    let timeout_secs: u64 = match op.get("timeout") {
        Some(Value::Number(n)) => n.as_f64().map(|f| f.max(0.0) as u64).unwrap_or(120),
        Some(Value::String(s)) => s.trim().parse::<u64>().unwrap_or(120),
        _ => 120,
    };
    let mut argv: Vec<String> = Vec::new();
    if let Some(arr) = op.get("argv").and_then(|v| v.as_array()) {
        for v in arr {
            match v {
                Value::String(s) => argv.push(s.clone()),
                Value::Number(n) => argv.push(n.to_string()),
                Value::Bool(b) => argv.push(b.to_string()),
                _ => return Err("argv entries must be strings".to_string()),
            }
        }
    }
    if argv.is_empty() {
        match op.get("cmd") {
            Some(Value::String(cmd)) => {
                #[cfg(windows)]
                {
                    argv = vec![
                        "powershell".to_string(),
                        "-NoProfile".to_string(),
                        "-Command".to_string(),
                        cmd.clone(),
                    ];
                }
                #[cfg(not(windows))]
                {
                    argv = vec!["sh".to_string(), "-c".to_string(), cmd.clone()];
                }
            }
            _ => return Err("run needs argv or cmd".to_string()),
        }
    }
    let input: Option<String> = if op.get("input").is_some() {
        Some(match op.get("input") {
            Some(Value::String(s)) => s.clone(),
            Some(Value::Null) | None => String::new(),
            Some(other) => other.to_string(),
        })
    } else {
        None
    };
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .stdin(if input.is_some() { Stdio::piped() } else { Stdio::null() });
    if let Some(cwd) = op_str_field(op, &["cwd"]) {
        cmd.current_dir(cwd);
    }
    let mut child = cmd.spawn().map_err(|e| format!("run {}: {e}", argv[0]))?;
    let mut stdin_handle = None;
    if let Some(text) = input.clone() {
        if let Some(mut si) = child.stdin.take() {
            stdin_handle = Some(std::thread::spawn(move || {
                let _ = si.write_all(text.as_bytes());
                let _ = si.flush();
            }));
        }
    }
    let (tx_out, rx_out) = mpsc::channel::<Vec<u8>>();
    if let Some(mut so) = child.stdout.take() {
        std::thread::spawn(move || {
            let mut buf: Vec<u8> = Vec::new();
            let _ = so.read_to_end(&mut buf);
            let _ = tx_out.send(buf);
        });
    }
    let (tx_err, rx_err) = mpsc::channel::<Vec<u8>>();
    if let Some(mut se) = child.stderr.take() {
        std::thread::spawn(move || {
            let mut buf: Vec<u8> = Vec::new();
            let _ = se.read_to_end(&mut buf);
            let _ = tx_err.send(buf);
        });
    }
    let status: Option<std::process::ExitStatus>;
    #[cfg(windows)]
    {
        let pid = child.id();
        let (tx_status, rx_status) = mpsc::channel::<std::io::Result<std::process::ExitStatus>>();
        std::thread::spawn(move || {
            let _ = tx_status.send(child.wait());
        });
        status = match rx_status.recv_timeout(Duration::from_secs(timeout_secs)) {
            Ok(Ok(s)) => Some(s),
            Ok(Err(e)) => return Err(format!("run: {e}")),
            Err(mpsc::RecvTimeoutError::Timeout) => {
                terminate_pid(pid);
                None
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => None,
        };
    }
    #[cfg(not(windows))]
    {
        let deadline = Instant::now() + Duration::from_secs(timeout_secs);
        status = loop {
            match child.try_wait() {
                Ok(Some(s)) => break Some(s),
                Ok(None) => {
                    if Instant::now() >= deadline {
                        let _ = child.kill();
                        let _ = child.wait();
                        break None;
                    }
                    std::thread::sleep(Duration::from_millis(5));
                }
                Err(e) => return Err(format!("run: {e}")),
            }
        };
    }
    if let Some(h) = stdin_handle {
        let _ = h.join();
    }
    let out_bytes = rx_out.recv().unwrap_or_default();
    let err_bytes = rx_err.recv().unwrap_or_default();
    let stdout_s = String::from_utf8_lossy(&out_bytes).into_owned();
    let stderr_s = String::from_utf8_lossy(&err_bytes).into_owned();
    let mut combined = stdout_s;
    if !stderr_s.is_empty() {
        if !combined.is_empty() {
            combined.push_str("[stderr]\n");
            combined.push_str(&stderr_s);
        } else {
            combined = stderr_s;
        }
    }
    let combined = truncate_chars(&combined, 8000);
    match status {
        None => Err(format!(
            "timeout after {timeout_secs}s: {}",
            combined.trim()
        )),
        Some(s) => {
            if !s.success() {
                let code = s.code().unwrap_or(-1);
                Err(format!("exit {code}: {}", combined.trim()))
            } else if combined.trim().is_empty() {
                Ok("exit 0 (no output)".to_string())
            } else {
                Ok(combined)
            }
        }
    }
}

#[derive(Clone, Debug)]
pub(crate) enum PhysAction {
    Delete { path: String, backup: bool },
    Rename { from: String, to: String },
}

pub(crate) fn do_delete_physical(path: &str, backup: bool) -> Res<()> {
    if backup {
        let bak = format!("{path}.pre-edit.bak");
        if std::fs::symlink_metadata(&bak).is_ok() {
            let _ = std::fs::remove_file(&bak);
        }
        std::fs::rename(path, &bak).map_err(|e| format!("{path}: {e}"))?;
    } else {
        std::fs::remove_file(path).map_err(|e| format!("{path}: {e}"))?;
    }
    Ok(())
}

pub(crate) fn do_rename_physical(from: &str, to: &str) -> Res<()> {
    let to_path = Path::new(to);
    if let Some(parent) = to_path.parent() {
        if !parent.as_os_str().is_empty() && !parent.exists() {
            std::fs::create_dir_all(parent).map_err(|e| format!("{to}: {e}"))?;
        }
    }
    std::fs::rename(from, to).map_err(|e| format!("rename {from} -> {to}: {e}"))?;
    Ok(())
}

pub(crate) fn batch_state_index(
    states: &mut Vec<FileState>,
    index_of: &mut HashMap<String, usize>,
    path: &str,
) -> Res<usize> {
    if let Some(&x) = index_of.get(path) {
        return Ok(x);
    }
    let st = load_state(path)?;
    states.push(st);
    let x = states.len() - 1;
    index_of.insert(path.to_string(), x);
    Ok(x)
}

pub(crate) fn guard_hash_state(st: &FileState, exp: &str) -> Res<()> {
    if let Some(raw) = &st.orig_raw {
        guard_hash(&st.path, raw, st.cur.as_deref(), st.enc, exp)
    } else if let Some(cur) = &st.cur {
        let bytes = encode_text(cur, st.enc).map_err(|e| format!("{}: {e}", st.path))?;
        guard_hash(&st.path, &bytes, Some(cur), st.enc, exp)
    } else {
        Ok(())
    }
}

pub(crate) fn batch_delete_op(
    states: &mut Vec<FileState>,
    index_of: &mut HashMap<String, usize>,
    actions: &mut Vec<PhysAction>,
    op: &Value,
) -> Res<()> {
    let path =
        op_str_field(op, &["path", "file"]).ok_or_else(|| "missing path".to_string())?;
    let idx = batch_state_index(states, index_of, &path)?;
    let backup = op_bool(op, "backup", true);
    {
        let st = &states[idx];
        if st.deleted {
            return Err(format!("{path}: file already deleted"));
        }
        if let Some(exp) = op_expect_hash(op) {
            guard_hash_state(st, &exp)?;
        }
        let exists = st.orig_raw.is_some()
            || st.cur.is_some()
            || std::fs::symlink_metadata(&path).is_ok();
        if !exists {
            return Err(format!("{path}: file not found"));
        }
    }
    let st = &mut states[idx];
    st.deleted = true;
    st.cur = None;
    actions.push(PhysAction::Delete {
        path: path.clone(),
        backup,
    });
    Ok(())
}

pub(crate) fn batch_rename_op(
    states: &mut Vec<FileState>,
    index_of: &mut HashMap<String, usize>,
    actions: &mut Vec<PhysAction>,
    op: &Value,
) -> Res<()> {
    let from =
        op_str_field(op, &["path", "file"]).ok_or_else(|| "missing path".to_string())?;
    let to = op_str_field(op, &["to", "dest", "destination"])
        .ok_or_else(|| "missing to".to_string())?;
    if to.is_empty() {
        return Err("missing to".to_string());
    }
    let from_idx = batch_state_index(states, index_of, &from)?;
    if index_of.contains_key(&to) {
        return Err(format!("rename destination {to} already exists"));
    }
    if std::fs::symlink_metadata(&to).is_ok() {
        return Err(format!("rename destination {to} already exists"));
    }
    let src = states[from_idx].clone();
    if src.deleted {
        return Err(format!("{from}: file already deleted"));
    }
    let link_exists = std::fs::symlink_metadata(&from).is_ok();
    let exists = src.orig_raw.is_some() || src.cur.is_some() || link_exists;
    if !exists {
        return Err(format!("{from}: file not found"));
    }
    if let Some(exp) = op_expect_hash(op) {
        guard_hash_state(&src, &exp)?;
    }
    let baseline_text: Option<String> = if src.created_via_rename {
        src.baseline_text.clone()
    } else {
        src.orig_text.clone()
    };
    let rename_nl: &'static str = if let Some(orig) = &src.orig_text {
        if orig.is_empty() {
            "\n"
        } else {
            dominant_nl(orig)
        }
    } else if src.created_via_rename {
        src.rename_nl.unwrap_or("\n")
    } else {
        "\n"
    };
    let disk_source = src.disk_source || (src.cur.is_none() && link_exists);
    let dest = FileState {
        path: to.clone(),
        orig_raw: None,
        orig_text: None,
        cur: src.cur.clone(),
        enc: src.enc,
        backup: src.backup,
        sync: src.sync,
        deleted: false,
        created_via_rename: true,
        baseline_text,
        disk_source,
        rename_nl: Some(rename_nl),
        moved_to: None,
    };
    {
        let st = &mut states[from_idx];
        st.deleted = true;
        st.moved_to = Some(to.clone());
        st.cur = None;
    }
    states.push(dest);
    let dest_idx = states.len() - 1;
    index_of.insert(to.clone(), dest_idx);
    if disk_source {
        actions.push(PhysAction::Rename {
            from: from.clone(),
            to: to.clone(),
        });
    }
    Ok(())
}

pub(crate) fn run_batch(payload: &Value, cli_mode: Option<&str>, cli_dry: bool, cli_no_diff: bool, cli_full: bool, cli_no_backup: bool, cli_no_fsync: bool) -> Res<String> {
    let (ops_arr, mode, dry_run): (Vec<Value>, String, bool) = match payload {
        Value::Array(a) => (
            a.clone(),
            cli_mode.unwrap_or("sequential").to_string(),
            cli_dry,
        ),
        Value::Object(_) => {
            let ops = payload
                .get("ops")
                .and_then(|v| v.as_array())
                .cloned()
                .ok_or("batch payload missing ops array".to_string())?;
            let mode = cli_mode
                .map(|s| s.to_string())
                .or_else(|| op_str_field(payload, &["mode"]))
                .unwrap_or_else(|| "sequential".to_string());
            let dry = cli_dry
                || op_bool(payload, "dry_run", false)
                || op_bool(payload, "dryRun", false);
            (ops, mode, dry)
        }
        _ => {
            return Err(
                "batch payload must be an object {mode,dry_run,ops} or a bare ops array"
                    .to_string(),
            )
        }
    };
    if mode != "sequential" && mode != "parallel" {
        return Err(format!("batch: unknown mode {mode:?}"));
    }
    // Lock every path the batch can touch (rename sources and destinations
    // included) in sorted lock-key order before any read or validation.
    let mut touched: Vec<String> = Vec::new();
    for op in ops_arr.iter() {
        let kind = op_str_field(op, &["op"]).unwrap_or_default();
        if let Some(p) = op_str_field(op, &["path", "file"]) {
            touched.push(p);
        }
        if kind == "rename" {
            if let Some(t) = op_str_field(op, &["to", "dest", "destination"]) {
                touched.push(t);
            }
        }
    }
    let _locks = acquire_locks(touched.iter().map(|s| s.as_str()))?;
    let mut states: Vec<FileState> = Vec::new();
    let mut index_of: HashMap<String, usize> = HashMap::new();
    let mut actions: Vec<PhysAction> = Vec::new();
    for (i, op) in ops_arr.iter().enumerate() {
        let kind = op_str_field(op, &["op"]).unwrap_or_default();
        if kind == "delete" {
            batch_delete_op(&mut states, &mut index_of, &mut actions, op)
                .map_err(|e| format!("op{i} ({kind}) failed: {e}; nothing written"))?;
            continue;
        }
        if kind == "rename" {
            batch_rename_op(&mut states, &mut index_of, &mut actions, op)
                .map_err(|e| format!("op{i} ({kind}) failed: {e}; nothing written"))?;
            continue;
        }
        let path = op_str_field(op, &["path", "file"]);
        let path = match path {
            Some(p) => p,
            None => {
                return Err(format!(
                    "op{i} ({kind}) failed: missing path; nothing written"
                ))
            }
        };
        let idx = match index_of.get(&path) {
            Some(&x) => x,
            None => {
                let st = load_state(&path).map_err(|e| {
                    format!("op{i} ({kind}) failed: {e}; nothing written")
                })?;
                states.push(st);
                let x = states.len() - 1;
                index_of.insert(path.clone(), x);
                x
            }
        };
        apply_in_memory(&mut states[idx], op)
            .map_err(|e| format!("op{i} ({kind}) failed: {e}; nothing written"))?;
    }
    let want_diff = !cli_no_diff
        && match payload {
            Value::Object(_) => op_bool(payload, "diff", true),
            _ => true,
        };
    let full_diff = cli_full
        || match payload {
            Value::Object(_) => op_bool(payload, "full", false),
            _ => false,
        };
    let mut diffs = String::new();
    if want_diff {
        for st in states.iter() {
            if st.deleted {
                if st.orig_raw.is_some() {
                    diffs.push_str(&delete_diff(
                        &st.path,
                        st.orig_text.as_deref().unwrap_or(""),
                        full_diff,
                    ));
                }
            } else if st.created_via_rename {
                diffs.push_str(&creation_diff(
                    &st.path,
                    st.cur.as_deref().unwrap_or(""),
                    full_diff,
                    st.rename_nl.unwrap_or("\n"),
                ));
            } else {
                diffs.push_str(&unified_diff(
                    &st.path,
                    st.orig_text.as_deref().unwrap_or(""),
                    st.cur.as_deref().unwrap_or(""),
                    full_diff,
                ));
            }
        }
    }
    if dry_run {
        return Ok(diffs);
    }
    for act in &actions {
        match act {
            PhysAction::Delete { path, backup } => {
                if std::fs::symlink_metadata(path).is_ok() {
                    do_delete_physical(path, *backup && !cli_no_backup)?;
                }
            }
            PhysAction::Rename { from, to } => {
                do_rename_physical(from, to)?;
            }
        }
    }
    let to_write: Vec<&FileState> = states
        .iter()
        .filter(|st| {
            if st.deleted || st.cur.is_none() {
                return false;
            }
            let baseline: Option<&str> = if st.created_via_rename {
                st.baseline_text.as_deref()
            } else {
                st.orig_text.as_deref()
            };
            baseline != st.cur.as_deref()
        })
        .collect();
    let use_parallel = mode == "parallel" && actions.is_empty() && to_write.len() > 1;
    if use_parallel {
        let results: Vec<Res<()>> = std::thread::scope(|scope| {
            let handles: Vec<_> = to_write
                .iter()
                .map(|st| {
                    scope.spawn(move || {
                        let bk = if st.created_via_rename { false } else { st.backup && !cli_no_backup };
                        write_atomic(&st.path, st.cur.as_deref().unwrap_or(""), bk, st.sync && !cli_no_fsync, st.orig_raw.as_deref(), st.enc)
                    })
                })
                .collect();
            handles
                .into_iter()
                .map(|h| h.join().unwrap_or_else(|_| Err("write thread panicked".to_string())))
                .collect()
        });
        for r in results {
            r?;
        }
    } else {
        for st in &to_write {
            let bk = if st.created_via_rename { false } else { st.backup && !cli_no_backup };
            write_atomic(&st.path, st.cur.as_deref().unwrap_or(""), bk, st.sync && !cli_no_fsync, st.orig_raw.as_deref(), st.enc)?;
        }
    }
    Ok(diffs)
}

pub(crate) fn cmd_replace(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["count", "hash", "expect-hash", "old", "new", "old-file", "new-file"],
        &["dry-run", "no-backup", "no-fsync"],
        3,
        3,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("replace needs FILE OLD NEW");
    }
    let file = parsed.pos[0].clone();
    let old: String = if let Some(v) = parsed.get("old") {
        v.to_string()
    } else if let Some(f) = parsed.get("old-file") {
        match read_source_text(f) {
            Ok(t) => t,
            Err(e) => return cli_fail(&e),
        }
    } else if parsed.pos.len() > 1 {
        parsed.pos[1].clone()
    } else {
        return cli_fail("replace needs OLD");
    };
    let new: String = if let Some(v) = parsed.get("new") {
        v.to_string()
    } else if let Some(f) = parsed.get("new-file") {
        match read_source_text(f) {
            Ok(t) => t,
            Err(e) => return cli_fail(&e),
        }
    } else if parsed.pos.len() > 2 {
        parsed.pos[2].clone()
    } else {
        return cli_fail("replace needs NEW");
    };
    let _lock = match TargetLock::acquire(&file) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    let (text, raw, enc) = match read_text(&file) {
        Ok(v) => v,
        Err(e) => return cli_fail(&e),
    };
    if let Err(code) = hash_guard_cli(&file, &raw, Some(&text), enc, &parsed) {
        return code;
    }
    let nl = dominant_nl(&text);
    let spec_str = parsed.get("count").unwrap_or("1").to_string();
    let spec = match parse_count(&spec_str) {
        Ok(s) => s,
        Err(e) => return cli_fail(&format!("{file}: count guard failed ({e}); file untouched")),
    };
    let (result, found) = match apply_replace(&text, &old, &new, &spec, &spec_str, nl) {
        Ok(v) => v,
        Err(e) => return cli_fail(&format!("{file}: count guard failed ({e}); file untouched")),
    };
    if let Err(e) = check_json(&file, &result) {
        return cli_fail(&format!("JSON parse error, file untouched: {e}"));
    }
    if enc == Enc::Latin1 && result.chars().any(|c| (c as u32) > 0xFF) {
        return cli_fail(&format!("{file}: cannot encode as latin-1 text; file untouched"));
    }
    if parsed.has("dry-run") {
        println!("{file}: dry-run OK, {found} replacement(s) would apply");
        return 0;
    }
    match write_atomic(&file, &result, !parsed.has("no-backup"), !parsed.has("no-fsync"), Some(&raw), enc) {
        Ok(()) => {
            println!("{file}: {found} replacement(s) applied");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_set(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["type", "hash", "expect-hash"],
        &["dry-run", "no-backup", "no-fsync"],
        3,
        3,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.len() < 3 {
        return cli_fail("set needs FILE KEY VALUE");
    }
    let file = parsed.pos[0].clone();
    let key = parsed.pos[1].clone();
    let value = parsed.pos[2].clone();
    let _lock = match TargetLock::acquire(&file) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    let (text, raw, enc) = match read_text(&file) {
        Ok(v) => v,
        Err(e) => return cli_fail(&e),
    };
    if let Err(code) = hash_guard_cli(&file, &raw, Some(&text), enc, &parsed) {
        return code;
    }
    let type_name = parsed.get("type").unwrap_or("auto");
    let out = match apply_json_set(&text, &key, &Value::String(value), type_name) {
        Ok(o) => o,
        Err(e) => return cli_fail(&format!("{file}: {e}; file untouched")),
    };
    if let Err(e) = check_json_tolerant(&file, &out) {
        return cli_fail(&format!("JSON parse error, file untouched: {e}"));
    }
    if let Err(e) = encode_text(&out, enc) {
        return cli_fail(&format!("{file}: {e}; file untouched"));
    }
    if parsed.has("dry-run") {
        println!("{file}: dry-run OK, would set {key}");
        return 0;
    }
    match write_atomic(&file, &out, !parsed.has("no-backup"), !parsed.has("no-fsync"), Some(&raw), enc) {
        Ok(()) => {
            println!("{file}: set {key}");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_batch(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &["ops", "mode"], &["dry-run", "no-diff", "full", "no-backup", "no-fsync"], 1, 1) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    let source: String = match parsed.get("ops") {
        Some(v) => v.to_string(),
        None if !parsed.pos.is_empty() => parsed.pos[0].clone(),
        None => return cli_fail("batch needs --ops FILE-or-dash"),
    };
    let payload_text: String = if source == "-" {
        let mut buf: Vec<u8> = Vec::new();
        if let Err(e) = std::io::stdin().lock().read_to_end(&mut buf) {
            return cli_fail(&format!("batch: cannot read stdin: {e}"));
        }
        match decode_strict(&buf, "stdin") {
            Ok((t, _)) => t,
            Err(e) => return cli_fail(&e),
        }
    } else {
        match read_source_text(&source) {
            Ok(t) => t,
            Err(e) => return cli_fail(&e),
        }
    };
    let payload: Value = match serde_json::from_str(&payload_text) {
        Ok(v) => v,
        Err(e) => return cli_fail(&format!("batch: invalid JSON payload: {e}")),
    };
    match run_batch(&payload, parsed.get("mode"), parsed.has("dry-run"), parsed.has("no-diff"), parsed.has("full"), parsed.has("no-backup"), parsed.has("no-fsync")) {
        Ok(diffs) => {
            write_stdout_all(&diffs);
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn source_text_cli(parsed: &Parsed) -> Result<String, i32> {
    if let Some(t) = parsed.get("text") {
        return Ok(t.to_string());
    }
    if let Some(f) = parsed.get("from") {
        return match read_source_text(f) {
            Ok(t) => Ok(t),
            Err(e) => Err(cli_fail(&e)),
        };
    }
    Err(cli_fail("needs --from FILE or --text TEXT"))
}

pub(crate) fn cmd_write(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["from", "text", "hash", "expect-hash"],
        &["no-backup", "no-fsync"],
        1,
        1,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("write needs FILE");
    }
    let file = parsed.pos[0].clone();
    let text = match source_text_cli(&parsed) {
        Ok(t) => t,
        Err(c) => return c,
    };
    let _lock = match TargetLock::acquire(&file) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    let mut enc = Enc::Utf8;
    let mut orig_raw: Option<Vec<u8>> = None;
    if Path::new(&file).exists() {
        let (existing, raw, e) = match read_text(&file) {
            Ok(v) => v,
            Err(err) => return cli_fail(&err),
        };
        enc = e;
        orig_raw = Some(raw.clone());
        if let Err(code) = hash_guard_cli(&file, &raw, Some(&existing), enc, &parsed) {
            return code;
        }
    }
    if let Err(e) = check_json(&file, &text) {
        return cli_fail(&format!("JSON parse error, file untouched: {e}"));
    }
    match write_atomic(&file, &text, !parsed.has("no-backup"), !parsed.has("no-fsync"), orig_raw.as_deref(), enc) {
        Ok(()) => {
            println!("{file}: written ({} bytes, no BOM)", text.len());
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_append(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["from", "text", "hash", "expect-hash"],
        &["no-backup", "no-fsync"],
        1,
        1,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("append needs FILE");
    }
    let file = parsed.pos[0].clone();
    let _lock = match TargetLock::acquire(&file) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    let (text, raw, enc) = match read_text(&file) {
        Ok(v) => v,
        Err(e) => return cli_fail(&e),
    };
    if let Err(code) = hash_guard_cli(&file, &raw, Some(&text), enc, &parsed) {
        return code;
    }
    let frag = match source_text_cli(&parsed) {
        Ok(t) => t,
        Err(c) => return c,
    };
    let frag_n = to_file_nl(&frag, dominant_nl(&text));
    let new = format!("{text}{frag_n}");
    if let Err(e) = check_json(&file, &new) {
        return cli_fail(&format!("JSON parse error, file untouched: {e}"));
    }
    let n = frag_n.len();
    match write_atomic(&file, &new, !parsed.has("no-backup"), !parsed.has("no-fsync"), Some(&raw), enc) {
        Ok(()) => {
            println!("{file}: appended {n} bytes");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn read_text_or_empty(file: &str) -> Res<(String, Option<Vec<u8>>, Enc)> {
    if std::fs::symlink_metadata(file).is_ok() {
        let (t, r, e) = read_text(file)?;
        Ok((t, Some(r), e))
    } else {
        Ok((String::new(), None, Enc::Utf8))
    }
}

pub(crate) fn cmd_toml_set(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["type", "hash", "expect-hash"],
        &["dry-run", "no-backup", "no-fsync"],
        3,
        3,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.len() < 3 {
        return cli_fail("toml-set needs FILE KEY VALUE");
    }
    let file = parsed.pos[0].clone();
    let key = parsed.pos[1].clone();
    let value = parsed.pos[2].clone();
    let _lock = match TargetLock::acquire(&file) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    let (text, raw, enc) = match read_text(&file) {
        Ok(v) => v,
        Err(e) => return cli_fail(&e),
    };
    if let Err(code) = hash_guard_cli(&file, &raw, Some(&text), enc, &parsed) {
        return code;
    }
    let type_name = parsed.get("type").unwrap_or("auto");
    let out = match apply_toml_set(&text, &key, &Value::String(value), type_name) {
        Ok(o) => o,
        Err(e) => return cli_fail(&format!("{file}: {e}; file untouched")),
    };
    if let Err(e) = encode_text(&out, enc) {
        return cli_fail(&format!("{file}: {e}; file untouched"));
    }
    if parsed.has("dry-run") {
        println!("{file}: dry-run OK, would set {key}");
        return 0;
    }
    match write_atomic(
        &file,
        &out,
        !parsed.has("no-backup"),
        !parsed.has("no-fsync"),
        Some(&raw),
        enc,
    ) {
        Ok(()) => {
            println!("{file}: set {key}");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_env_set(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["type", "hash", "expect-hash"],
        &["dry-run", "no-backup", "no-fsync"],
        3,
        3,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.len() < 3 {
        return cli_fail("env-set needs FILE KEY VALUE");
    }
    let file = parsed.pos[0].clone();
    let key = parsed.pos[1].clone();
    let value = parsed.pos[2].clone();
    let _lock = match TargetLock::acquire(&file) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    if let Some(tn) = parsed.get("type") {
        if !tn.is_empty() && !matches!(tn, "auto" | "str" | "int" | "bool" | "float") {
            return cli_fail(&format!("invalid --type {tn:?} (expected auto|str|int|bool|float); file untouched"));
        }
    }
    let (text, raw, enc) = match read_text(&file) {
        Ok(v) => v,
        Err(e) => return cli_fail(&e),
    };
    if let Err(code) = hash_guard_cli(&file, &raw, Some(&text), enc, &parsed) {
        return code;
    }
    let out = match apply_env_set(&text, &key, &Value::String(value)) {
        Ok(o) => o,
        Err(e) => return cli_fail(&format!("{file}: {e}; file untouched")),
    };
    if let Err(e) = encode_text(&out, enc) {
        return cli_fail(&format!("{file}: {e}; file untouched"));
    }
    if parsed.has("dry-run") {
        println!("{file}: dry-run OK, would set {key}");
        return 0;
    }
    match write_atomic(
        &file,
        &out,
        !parsed.has("no-backup"),
        !parsed.has("no-fsync"),
        Some(&raw),
        enc,
    ) {
        Ok(()) => {
            println!("{file}: set {key}");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_delete(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["hash", "expect-hash"],
        &["no-backup", "no-fsync"],
        1,
        1,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("delete needs FILE");
    }
    let file = parsed.pos[0].clone();
    let _lock = match TargetLock::acquire(&file) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    if std::fs::symlink_metadata(&file).is_err() {
        return cli_fail(&format!("{file}: file not found"));
    }
    if parsed.get_any(&["hash", "expect-hash"]).is_some() {
        let raw = match read_raw(&file) {
            Ok(r) => r,
            Err(e) => return cli_fail(&e),
        };
        if let Err(code) = hash_guard_cli(&file, &raw, None, Enc::Utf8, &parsed) {
            return code;
        }
    }
    match do_delete_physical(&file, !parsed.has("no-backup")) {
        Ok(()) => {
            println!("{file}: deleted");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_rename(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &["hash", "expect-hash"], &["no-fsync"], 2, 2) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.len() < 2 {
        return cli_fail("rename needs FROM TO");
    }
    let from = parsed.pos[0].clone();
    let to = parsed.pos[1].clone();
    let _locks = match acquire_locks([from.as_str(), to.as_str()]) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    if std::fs::symlink_metadata(&from).is_err() {
        return cli_fail(&format!("{from}: file not found"));
    }
    if std::fs::symlink_metadata(&to).is_ok() {
        return cli_fail(&format!("rename destination {to} already exists; {from} untouched"));
    }
    if parsed.get_any(&["hash", "expect-hash"]).is_some() {
        let raw = match read_raw(&from) {
            Ok(r) => r,
            Err(e) => return cli_fail(&e),
        };
        if let Err(code) = hash_guard_cli(&from, &raw, None, Enc::Utf8, &parsed) {
            return code;
        }
    }
    match do_rename_physical(&from, &to) {
        Ok(()) => {
            println!("{from}: renamed to {to}");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_strip_bom(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &[], &[], usize::MAX, usize::MAX) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("strip-bom needs FILE...");
    }
    let _locks = match acquire_locks(parsed.pos.iter().map(|s| s.as_str())) {
        Ok(l) => l,
        Err(e) => return cli_fail(&e),
    };
    for path in &parsed.pos {
        let (text, raw, _) = match read_text(path) {
            Ok(v) => v,
            Err(e) => return cli_fail(&e),
        };
        if has_any_bom(&raw) {
            if let Err(e) = write_atomic(path, &text, false, true, None, Enc::Utf8) {
                return cli_fail(&e);
            }
            println!("{path}: BOM stripped");
        } else {
            println!("{path}: no BOM");
        }
    }
    0
}

