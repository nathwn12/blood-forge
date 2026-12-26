use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use serde_json::{Value};

use crate::common::*;

// ---------------- check / read / hash cores ----------------
pub(crate) fn core_check(files: &[String]) -> (String, i64) {
    let mut lines: Vec<String> = Vec::new();
    let mut bad: i64 = 0;
    for path in files {
        let raw = match std::fs::read(path) {
            Ok(r) => r,
            Err(e) => {
                lines.push(format!("{path}: ERROR {e}"));
                bad += 1;
                continue;
            }
        };
        let bom = has_any_bom(&raw);
        let decoded = decode_strict(&raw, path);
        let nl = match &decoded {
            Ok((text, _)) => {
                if text.contains("\r\n") { "CRLF" } else { "LF" }
            }
            Err(_) => {
                if raw.windows(2).any(|w| w == b"\r\n") { "CRLF" } else { "LF" }
            }
        };
        let mut js = "-".to_string();
        if is_json_path(path) {
            if let Ok((text, enc)) = &decoded {
                if *enc != Enc::Latin1 {
                match serde_json::from_str::<Value>(text) {
                    Ok(_) => js = "ok".to_string(),
                    Err(_) => {
                        js = "INVALID".to_string();
                        bad += 1;
                    }
                }
                }
            }
        }
        if bom {
            bad += 1;
        }
        let sha = sha256_hex(&raw);
        lines.push(format!(
            "{path}: bytes={} bom={} nl={} json={} sha256={}",
            raw.len(),
            bom,
            nl,
            js,
            &sha[..12]
        ));
    }
    (lines.join("\n"), bad)
}

pub(crate) fn elide_line(line: &str) -> String {
    let count = line.chars().count();
    if count <= 200 {
        line.to_string()
    } else {
        let head: String = line.chars().take(200).collect();
        format!("{head}...[+{} chars]", count - 200)
    }
}

pub(crate) fn core_read(path: &str, head: Option<i64>, tail: Option<i64>, lines: Option<&str>, full: bool) -> Res<String> {
    match streaming_read(path, head, tail, lines, full) {
        StreamRead::Done(r) => r,
        StreamRead::Fallback => {
            let raw = read_raw(path)?;
            read_from_raw(&raw, path, head, tail, lines, full)
        }
    }
}

pub(crate) enum StreamRead {
    Done(Res<String>),
    Fallback,
}

#[derive(Clone, Copy, PartialEq)]
pub(crate) enum WindowSpec {
    Forward { start: i64, end: Option<i64> },
    Tail { n: i64 },
    Whole,
}

// Mirrors read_from_raw window precedence: lines > head > tail > whole.
pub(crate) fn parse_window(lines: Option<&str>, head: Option<i64>, tail: Option<i64>) -> Res<WindowSpec> {
    if let Some(spec) = lines {
        let (a, b) = match spec.split_once('-') {
            Some((x, y)) => (x, y),
            None => (spec, ""),
        };
        let start: i64 = if a.trim().is_empty() {
            1
        } else {
            a.trim()
                .parse()
                .map_err(|_| format!("invalid lines range {spec:?}"))?
        };
        let end: Option<i64> = if b.trim().is_empty() {
            None
        } else {
            Some(
                b.trim()
                    .parse()
                    .map_err(|_| format!("invalid lines range {spec:?}"))?,
            )
        };
        return Ok(WindowSpec::Forward {
            start: start.max(1),
            end,
        });
    }
    if let Some(h) = head {
        return Ok(WindowSpec::Forward {
            start: 1,
            end: Some(h),
        });
    }
    if let Some(t) = tail {
        return Ok(WindowSpec::Tail { n: t });
    }
    Ok(WindowSpec::Whole)
}

pub(crate) fn format_read_lines(lines: &[String], full: bool) -> String {
    let mut out = if full {
        lines.join("\n")
    } else {
        lines
            .iter()
            .map(|l| elide_line(l))
            .collect::<Vec<String>>()
            .join("\n")
    };
    if !lines.is_empty() {
        out.push('\n');
    }
    out
}

pub(crate) fn decode_line(raw: &[u8], strip_bom: bool) -> Result<String, ()> {
    let bytes = raw.strip_suffix(b"\n").unwrap_or(raw);
    let bytes = bytes.strip_suffix(b"\r").unwrap_or(bytes);
    let bytes = if strip_bom {
        bytes.strip_prefix(BOM).unwrap_or(bytes)
    } else {
        bytes
    };
    match std::str::from_utf8(bytes) {
        Ok(s) => Ok(s.to_string()),
        Err(_) => Err(()),
    }
}

// Collect decoded (unelided) lines in [start, end]; stop after end.
// Err(()) on any decode failure so the caller can fall back whole-file.
pub(crate) fn collect_window_forward<R: BufRead>(
    reader: &mut R,
    start: i64,
    end: Option<i64>,
    strip_bom_first: bool,
) -> Result<Vec<String>, ()> {
    let mut out: Vec<String> = Vec::new();
    let mut buf: Vec<u8> = Vec::with_capacity(4096);
    let mut lineno: i64 = 0;
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) => break,
            Ok(_) => {}
            Err(_) => return Err(()),
        }
        lineno += 1;
        let in_window = lineno >= start && end.map_or(true, |e| lineno <= e);
        if in_window {
            let text = decode_line(&buf, strip_bom_first && lineno == 1)?;
            out.push(text);
        } else {
            // Validate-only for skipped lines: allocation-free, but any
            // invalid line up to the window end still falls back whole-file.
            let bytes = buf.strip_suffix(b"\n").unwrap_or(&buf);
            let bytes = bytes.strip_suffix(b"\r").unwrap_or(bytes);
            let bytes = if strip_bom_first && lineno == 1 {
                bytes.strip_prefix(BOM).unwrap_or(bytes)
            } else {
                bytes
            };
            if std::str::from_utf8(bytes).is_err() {
                return Err(());
            }
        }
        if let Some(e) = end {
            if lineno >= e {
                break;
            }
        }
    }
    Ok(out)
}

pub(crate) fn collect_all_lines<R: BufRead>(reader: &mut R, strip_bom_first: bool) -> Result<Vec<String>, ()> {
    let mut out: Vec<String> = Vec::new();
    let mut buf: Vec<u8> = Vec::with_capacity(4096);
    let mut lineno: i64 = 0;
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) => break,
            Ok(_) => {}
            Err(_) => return Err(()),
        }
        lineno += 1;
        out.push(decode_line(&buf, strip_bom_first && lineno == 1)?);
    }
    Ok(out)
}

pub(crate) fn find_newline_from(bytes: &[u8], from: usize) -> Option<usize> {
    let mut i = from;
    while i + 8 <= bytes.len() {
        let w = u64::from_le_bytes(bytes[i..i + 8].try_into().unwrap());
        let x = w ^ 0x0a0a_0a0a_0a0a_0a0au64;
        let hit = x.wrapping_sub(0x0101_0101_0101_0101) & !x & 0x8080_8080_8080_8080;
        if hit != 0 {
            return Some(i + (hit.trailing_zeros() / 8) as usize);
        }
        i += 8;
    }
    bytes[i..].iter().position(|&b| b == b'\n').map(|p| i + p)
}

// Byte offset just past the count-th newline at/after `from` (len if fewer).
pub(crate) fn byte_offset_after_nlines(bytes: &[u8], from: usize, count: usize) -> usize {
    if count == 0 {
        return from;
    }
    let mut pos = from;
    for _ in 0..count {
        match find_newline_from(bytes, pos) {
            Some(p) => pos = p + 1,
            None => return bytes.len(),
        }
    }
    pos
}

pub(crate) fn count_lines_bytes(bytes: &[u8]) -> usize {
    if bytes.is_empty() {
        return 0;
    }
    let mut n = 0usize;
    let mut i = 0usize;
    while i + 8 <= bytes.len() {
        let w = u64::from_le_bytes(bytes[i..i + 8].try_into().unwrap());
        let x = w ^ 0x0a0a_0a0a_0a0a_0a0au64;
        let hit = x.wrapping_sub(0x0101_0101_0101_0101) & !x & 0x8080_8080_8080_8080;
        n += hit.count_ones() as usize;
        i += 8;
    }
    while i < bytes.len() {
        if bytes[i] == b'\n' {
            n += 1;
        }
        i += 1;
    }
    if bytes[bytes.len() - 1] != b'\n' {
        n += 1;
    }
    n
}

// Start offset of the last n lines within `bytes` (slice-relative).
pub(crate) fn tail_start_offset_slice(bytes: &[u8], n: i64) -> usize {
    if n <= 0 || bytes.is_empty() {
        return 0;
    }
    let want = n as usize;
    let mut end = bytes.len();
    if bytes[end - 1] == b'\n' {
        end -= 1;
    }
    let mut count = 0usize;
    let mut i = end;
    while i > 0 {
        i -= 1;
        if bytes[i] == b'\n' {
            count += 1;
            if count == want {
                return i + 1;
            }
        }
    }
    0
}

pub(crate) fn streaming_read(
    path: &str,
    head: Option<i64>,
    tail: Option<i64>,
    lines: Option<&str>,
    full: bool,
) -> StreamRead {
    let mut file = match std::fs::File::open(path) {
        Ok(f) => f,
        Err(_) => return StreamRead::Fallback,
    };
    // 8KB header guard: UTF-16 tiers and invalid UTF-8 fall back to the
    // whole-file path; NUL in the guard is the binary refusal (same
    // precedence as decode_target: binary before range-parse errors).
    let mut guard = [0u8; 8192];
    let mut n = 0usize;
    while n < guard.len() {
        match file.read(&mut guard[n..]) {
            Ok(0) => break,
            Ok(k) => n += k,
            Err(_) => return StreamRead::Fallback,
        }
    }
    let guard = &guard[..n];
    if guard.starts_with(&[0xFF, 0xFE]) || guard.starts_with(&[0xFE, 0xFF]) {
        return StreamRead::Fallback;
    }
    if guard.contains(&0) {
        return StreamRead::Done(Err(binary_err(path)));
    }
    let strip_bom = guard.starts_with(BOM);
    if std::str::from_utf8(if strip_bom { &guard[BOM.len()..] } else { guard }).is_err() {
        return StreamRead::Fallback;
    }
    let spec = match parse_window(lines, head, tail) {
        Ok(s) => s,
        Err(e) => return StreamRead::Done(Err(e)),
    };
    match spec {
        WindowSpec::Whole => StreamRead::Fallback,
        WindowSpec::Forward { start, end } => {
            if let Some(e) = end {
                if e < start {
                    return StreamRead::Done(Ok(String::new()));
                }
            }
            if file.seek(SeekFrom::Start(0)).is_err() {
                return StreamRead::Fallback;
            }
            let mut reader = BufReader::with_capacity(65536, &file);
            match collect_window_forward(&mut reader, start, end, strip_bom) {
                Ok(ls) => StreamRead::Done(Ok(format_read_lines(&ls, full))),
                Err(()) => StreamRead::Fallback,
            }
        }
        WindowSpec::Tail { n: t } => {
            if t <= 0 {
                return StreamRead::Done(Ok(String::new()));
            }
            let len = match file.metadata() {
                Ok(md) => md.len(),
                Err(_) => return StreamRead::Fallback,
            };
            if len == 0 {
                return StreamRead::Done(Ok(String::new()));
            }
            // Backward 64KB segment scan for the newline ending the
            // (total - t)-th line; a trailing final newline does not
            // start a new line.
            let start_off = match tail_start_offset_file(&mut file, len, t) {
                Ok(v) => v,
                Err(_) => return StreamRead::Fallback,
            };
            if file.seek(SeekFrom::Start(start_off)).is_err() {
                return StreamRead::Fallback;
            }
            let mut reader = BufReader::with_capacity(65536, &file);
            match collect_all_lines(&mut reader, strip_bom && start_off == 0) {
                Ok(mut all) => {
                    let keep = (t as usize).min(all.len());
                    let from = all.len() - keep;
                    let tail_lines: Vec<String> = all.drain(from..).collect();
                    StreamRead::Done(Ok(format_read_lines(&tail_lines, full)))
                }
                Err(()) => StreamRead::Fallback,
            }
        }
    }
}

pub(crate) fn tail_start_offset_file(file: &mut std::fs::File, len: u64, t: i64) -> std::io::Result<u64> {
    if len == 0 || t <= 0 {
        return Ok(0);
    }
    let want = t as u64;
    file.seek(SeekFrom::Start(len - 1))?;
    let mut last = [0u8; 1];
    file.read_exact(&mut last)?;
    let mut end = len;
    if last[0] == b'\n' {
        end -= 1;
    }
    let mut count: u64 = 0;
    let mut pos = end;
    let mut buf = vec![0u8; 65536];
    while pos > 0 {
        let chunk_start = pos.saturating_sub(65536);
        let chunk_len = (pos - chunk_start) as usize;
        file.seek(SeekFrom::Start(chunk_start))?;
        file.read_exact(&mut buf[..chunk_len])?;
        let mut i = chunk_len;
        while i > 0 {
            i -= 1;
            if buf[i] == b'\n' {
                count += 1;
                if count == want {
                    return Ok(chunk_start + i as u64 + 1);
                }
            }
        }
        pos = chunk_start;
    }
    Ok(0)
}

// Windowed extraction from already-read bytes (serve cache-miss path:
// the caller still needs whole-file sha256, but decoding stays
// proportional to the window on the UTF-8 tier).
pub(crate) fn read_from_raw_windowed(
    raw: &[u8],
    path: &str,
    head: Option<i64>,
    tail: Option<i64>,
    lines: Option<&str>,
    full: bool,
) -> Res<String> {
    if sniff_enc(raw) != Enc::Utf8 {
        return read_from_raw(raw, path, head, tail, lines, full);
    }
    if raw[..raw.len().min(8192)].contains(&0) {
        return Err(binary_err(path));
    }
    let spec = parse_window(lines, head, tail)?;
    let bom = if raw.starts_with(BOM) { BOM.len() } else { 0 };
    match spec {
        WindowSpec::Whole => read_from_raw(raw, path, head, tail, lines, full),
        WindowSpec::Forward { start, end } => {
            if let Some(e) = end {
                if e < start {
                    return Ok(String::new());
                }
            }
            let sb = byte_offset_after_nlines(raw, bom, (start - 1).max(0) as usize);
            let eb = match end {
                Some(e) => byte_offset_after_nlines(raw, sb, (e - (start - 1).max(0)).max(0) as usize),
                None => raw.len(),
            };
            match std::str::from_utf8(&raw[sb..eb]) {
                Ok(t) => {
                    let ls: Vec<String> = t.lines().map(|s| s.to_string()).collect();
                    Ok(format_read_lines(&ls, full))
                }
                Err(_) => read_from_raw(raw, path, head, tail, lines, full),
            }
        }
        WindowSpec::Tail { n: t } => {
            if t <= 0 {
                return Ok(String::new());
            }
            let sb = bom + tail_start_offset_slice(&raw[bom..], t);
            match std::str::from_utf8(&raw[sb..]) {
                Ok(text) => {
                    let all: Vec<String> = text.lines().map(|s| s.to_string()).collect();
                    let keep = (t as usize).min(all.len());
                    Ok(format_read_lines(&all[all.len() - keep..], full))
                }
                Err(_) => read_from_raw(raw, path, head, tail, lines, full),
            }
        }
    }
}

pub(crate) fn read_from_raw(raw: &[u8], path: &str, head: Option<i64>, tail: Option<i64>, lines: Option<&str>, full: bool) -> Res<String> {
    let (text, _) = decode_target(raw, path)?;
    let ls: Vec<&str> = text.lines().collect();
    let slice: Vec<&str> = if let Some(spec) = lines {
        let (a, b) = match spec.split_once('-') {
            Some((x, y)) => (x, y),
            None => (spec, ""),
        };
        let start: i64 = if a.trim().is_empty() {
            1
        } else {
            a.trim()
                .parse()
                .map_err(|_| format!("invalid lines range {spec:?}"))?
        };
        let end: i64 = if b.trim().is_empty() {
            ls.len() as i64
        } else {
            b.trim()
                .parse()
                .map_err(|_| format!("invalid lines range {spec:?}"))?
        };
        let s = (start.max(1) - 1).min(ls.len() as i64).max(0) as usize;
        let e = end.clamp(0, ls.len() as i64) as usize;
        if s >= e {
            Vec::new()
        } else {
            ls[s..e].to_vec()
        }
    } else if let Some(h) = head {
        let n = h.max(0).min(ls.len() as i64) as usize;
        ls[..n].to_vec()
    } else if let Some(t) = tail {
        if t <= 0 {
            Vec::new()
        } else {
            let n = (t as usize).min(ls.len());
            ls[ls.len() - n..].to_vec()
        }
    } else {
        ls.clone()
    };
    let shown: Vec<String> = if full {
        slice.iter().map(|l| l.to_string()).collect()
    } else {
        slice.iter().map(|l| elide_line(l)).collect()
    };
    let mut out = shown.join("\n");
    if !slice.is_empty() {
        out.push('\n');
    }
    Ok(out)
}

pub(crate) fn core_hash(files: &[String]) -> Res<String> {
    let mut lines: Vec<String> = Vec::new();
    for path in files {
        let raw = read_raw(path)?;
        lines.push(format!("{}  {}", sha256_hex(&raw), path));
    }
    Ok(lines.join("\n"))
}

pub(crate) fn cmd_read(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &["head", "tail", "lines"], &["full"], 1, 1) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("read needs FILE");
    }
    let head = match parse_i64_flag(&parsed, "head") {
        Ok(v) => v,
        Err(c) => return c,
    };
    let tail = match parse_i64_flag(&parsed, "tail") {
        Ok(v) => v,
        Err(c) => return c,
    };
    match core_read(&parsed.pos[0], head, tail, parsed.get("lines"), parsed.has("full")) {
        Ok(out) => {
            print!("{out}");
            let _ = std::io::stdout().flush();
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_hash(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &[], &[], 0, usize::MAX) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("hash needs FILE...");
    }
    match core_hash(&parsed.pos) {
        Ok(out) => {
            println!("{out}");
            0
        }
        Err(e) => cli_fail(&e),
    }
}

pub(crate) fn cmd_check(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &[], &[], 0, usize::MAX) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.is_empty() {
        return cli_fail("check needs FILE...");
    }
    let (text, bad) = core_check(&parsed.pos);
    println!("{text}");
    if bad > 0 { 1 } else { 0 }
}

