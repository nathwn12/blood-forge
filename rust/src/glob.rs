use std::collections::{BTreeSet, HashMap};
use std::path::{Path, PathBuf};

use crate::common::*;

// ---------------- glob + directory grep expansion (v6) ----------------
pub(crate) fn norm_forward(p: &str) -> String {
    let s = p.replace('\\', "/");
    let mut rooted = false;
    let mut unc = false;
    let mut drive: Option<String> = None;
    let mut rest: &str = &s;
    if let Some(r) = rest.strip_prefix("//") {
        rooted = true;
        unc = true;
        rest = r;
    } else if rest.starts_with('/') {
        rooted = true;
        rest = &rest[1..];
    } else if rest.len() >= 2 && rest.as_bytes()[1] == b':' && rest.as_bytes()[0].is_ascii_alphabetic() {
        drive = Some(rest[..2].to_string());
        rest = &rest[2..];
        if let Some(r) = rest.strip_prefix('/') {
            rooted = true;
            rest = r;
        }
    }
    let mut segs: Vec<String> = Vec::new();
    for seg in rest.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                if !segs.is_empty() && segs.last().map(|l| l.as_str()) != Some("..") {
                    segs.pop();
                } else if !rooted || drive.is_some() {
                    segs.push("..".to_string());
                }
            }
            _ => segs.push(seg.to_string()),
        }
    }
    let mut out = String::new();
    if unc {
        out.push_str("//");
    } else if rooted {
        out.push('/');
    }
    if let Some(d) = drive {
        out.push_str(&d);
        if rooted && !unc {
            out.push('/');
        }
    }
    out.push_str(&segs.join("/"));
    if out.is_empty() {
        out.push('.');
    }
    out
}

pub(crate) fn basename_is_git(p: &str) -> bool {
    let n = norm_forward(p);
    match n.rsplit('/').next() {
        Some(last) => last.eq_ignore_ascii_case(".git"),
        None => false,
    }
}

// Recursive file walk: yields (full path as constructed, root-relative path
// with forward slashes). `.git` directories are always skipped; symlinked
// directories are not descended, symlinked files are listed.
pub(crate) fn walk_files_rel(base: &str) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = Vec::new();
    if basename_is_git(base) {
        return out;
    }
    let base_path = PathBuf::from(base);
    fn rec(dir: &Path, base: &Path, out: &mut Vec<(String, String)>) {
        let entries = match std::fs::read_dir(dir) {
            Ok(e) => e,
            Err(_) => return,
        };
        for entry in entries.flatten() {
            let ft = match entry.file_type() {
                Ok(t) => t,
                Err(_) => continue,
            };
            if ft.is_dir() {
                let name = entry.file_name().to_string_lossy().into_owned();
                if name.eq_ignore_ascii_case(".git") {
                    continue;
                }
                rec(&entry.path(), base, out);
            } else {
                let path = entry.path();
                let is_file = if ft.is_symlink() {
                    std::fs::metadata(&path).map(|m| m.is_file()).unwrap_or(false)
                } else {
                    ft.is_file()
                };
                if is_file {
                    if let Ok(rel) = path.strip_prefix(base) {
                        let rel_s = rel.to_string_lossy().replace('\\', "/");
                        out.push((path.to_string_lossy().into_owned(), rel_s));
                    }
                }
            }
        }
    }
    rec(&base_path, &base_path, &mut out);
    out
}

pub(crate) fn walk_files_rel_only(base: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    if basename_is_git(base) {
        return out;
    }
    fn rec(dir: &Path, prefix: &str, out: &mut Vec<String>) {
        let entries = match std::fs::read_dir(dir) {
            Ok(e) => e,
            Err(_) => return,
        };
        for entry in entries.flatten() {
            let ft = match entry.file_type() {
                Ok(t) => t,
                Err(_) => continue,
            };
            let name_os = entry.file_name();
            if ft.is_dir() {
                let name = name_os.to_string_lossy();
                if name.eq_ignore_ascii_case(".git") {
                    continue;
                }
                let child = if prefix.is_empty() {
                    name.into_owned()
                } else {
                    format!("{prefix}/{name}")
                };
                rec(&entry.path(), &child, out);
            } else {
                let is_file = if ft.is_symlink() {
                    std::fs::metadata(entry.path()).map(|m| m.is_file()).unwrap_or(false)
                } else {
                    ft.is_file()
                };
                if is_file {
                    let name = name_os.to_string_lossy();
                    if prefix.is_empty() {
                        out.push(name.into_owned());
                    } else {
                        let mut s = String::with_capacity(prefix.len() + 1 + name.len());
                        s.push_str(prefix);
                        s.push('/');
                        s.push_str(&name);
                        out.push(s);
                    }
                }
            }
        }
    }
    rec(Path::new(base), "", &mut out);
    out
}

#[derive(Clone)]
pub(crate) enum FnTok {
    Star,
    Any,
    Ch(char),
    Cls(bool, Vec<(char, char)>),
}

// Case-insensitive fnmatch over a whole string (`*` spans `/`, as in Python
// fnmatchcase): `*`, `?`, `[...]` with `[!...]` negation.
pub(crate) fn fnmatch_compile(pattern: &str) -> Vec<FnTok> {
    let p: Vec<char> = pattern.to_lowercase().chars().collect();
    let mut toks: Vec<FnTok> = Vec::new();
    let mut i = 0usize;
    while i < p.len() {
        match p[i] {
            '*' => {
                while i < p.len() && p[i] == '*' {
                    i += 1;
                }
                toks.push(FnTok::Star);
            }
            '?' => {
                toks.push(FnTok::Any);
                i += 1;
            }
            '[' => {
                let mut j = i + 1;
                let mut neg = false;
                if j < p.len() && p[j] == '!' {
                    neg = true;
                    j += 1;
                }
                let content_start = j;
                if j < p.len() && p[j] == ']' {
                    j += 1;
                }
                while j < p.len() && p[j] != ']' {
                    j += 1;
                }
                if j >= p.len() {
                    toks.push(FnTok::Ch('['));
                    i += 1;
                } else {
                    let content: Vec<char> = p[content_start..j].to_vec();
                    let mut ranges: Vec<(char, char)> = Vec::new();
                    let mut k = 0usize;
                    while k < content.len() {
                        if k + 2 < content.len() && content[k + 1] == '-' {
                            ranges.push((content[k], content[k + 2]));
                            k += 3;
                        } else {
                            ranges.push((content[k], content[k]));
                            k += 1;
                        }
                    }
                    toks.push(FnTok::Cls(neg, ranges));
                    i = j + 1;
                }
            }
            c => {
                toks.push(FnTok::Ch(c));
                i += 1;
            }
        }
    }
    toks
}

pub(crate) fn fnmatch_match(toks: &[FnTok], t: &[char]) -> bool {
    fn rec(
        toks: &[FnTok],
        t: &[char],
        ti: usize,
        si: usize,
        memo: &mut HashMap<(usize, usize), bool>,
    ) -> bool {
        if let Some(&v) = memo.get(&(ti, si)) {
            return v;
        }
        let res = if ti >= toks.len() {
            si >= t.len()
        } else {
            match &toks[ti] {
                FnTok::Star => rec(toks, t, ti + 1, si, memo) || (si < t.len() && rec(toks, t, ti, si + 1, memo)),
                FnTok::Any => si < t.len() && rec(toks, t, ti + 1, si + 1, memo),
                FnTok::Ch(c) => si < t.len() && t[si] == *c && rec(toks, t, ti + 1, si + 1, memo),
                FnTok::Cls(neg, ranges) => {
                    si < t.len()
                        && (ranges.iter().any(|(lo, hi)| *lo <= t[si] && t[si] <= *hi) != *neg)
                        && rec(toks, t, ti + 1, si + 1, memo)
                }
            }
        };
        memo.insert((ti, si), res);
        res
    }
    rec(&toks, &t, 0, 0, &mut HashMap::new())
}

pub(crate) fn fnmatch_ci(pattern: &str, text: &str) -> bool {
    let toks = fnmatch_compile(pattern);
    let t: Vec<char> = text.to_lowercase().chars().collect();
    fnmatch_match(&toks, &t)
}

pub(crate) fn fnmatch_match_str(toks: &[FnTok], text: &str) -> bool {
    let t: Vec<char> = text.to_lowercase().chars().collect();
    fnmatch_match(toks, &t)
}

pub(crate) fn glob_compile_segs(segs: &[String]) -> Vec<Option<Vec<FnTok>>> {
    segs.iter().map(|s| if s == "**" { None } else { Some(fnmatch_compile(s)) }).collect()
}

pub(crate) fn glob_tsegs(rel: &str) -> Vec<Vec<char>> {
    rel.split('/').map(|s| s.chars().flat_map(|c| c.to_lowercase()).collect()).collect()
}

pub(crate) fn glob_segs_match_c(psegs: &[Option<Vec<FnTok>>], tsegs: &[Vec<char>]) -> bool {
    fn rec(
        psegs: &[Option<Vec<FnTok>>],
        tsegs: &[Vec<char>],
        i: usize,
        j: usize,
        memo: &mut HashMap<(usize, usize), bool>,
    ) -> bool {
        if let Some(&v) = memo.get(&(i, j)) {
            return v;
        }
        let res = if i >= psegs.len() {
            j >= tsegs.len()
        } else if psegs[i].is_none() {
            (j..=tsegs.len()).any(|k| rec(psegs, tsegs, i + 1, k, memo))
        } else if j >= tsegs.len() {
            false
        } else if !fnmatch_match(psegs[i].as_ref().unwrap(), &tsegs[j]) {
            false
        } else {
            rec(psegs, tsegs, i + 1, j + 1, memo)
        };
        memo.insert((i, j), res);
        res
    }
    rec(psegs, tsegs, 0, 0, &mut HashMap::new())
}

pub(crate) fn fnmatch_match_ascii(toks: &[FnTok], text: &str) -> Option<bool> {
    if !text.is_ascii() {
        return None;
    }
    for t in toks {
        match t {
            FnTok::Star | FnTok::Any => {}
            FnTok::Ch(c) => {
                if !c.is_ascii() {
                    return None;
                }
            }
            FnTok::Cls(_, ranges) => {
                for &(lo, hi) in ranges {
                    if !lo.is_ascii() || !hi.is_ascii() {
                        return None;
                    }
                }
            }
        }
    }
    let t = text.as_bytes();
    let nt = toks.len();
    let mut ti = 0usize;
    let mut si = 0usize;
    let mut star: Option<(usize, usize)> = None;
    while si < t.len() {
        if ti < nt {
            match &toks[ti] {
                FnTok::Star => {
                    star = Some((ti, si));
                    ti += 1;
                    continue;
                }
                FnTok::Any => {
                    ti += 1;
                    si += 1;
                    continue;
                }
                FnTok::Ch(c) => {
                    if t[si].to_ascii_lowercase() == *c as u8 {
                        ti += 1;
                        si += 1;
                        continue;
                    }
                }
                FnTok::Cls(neg, ranges) => {
                    let b = t[si].to_ascii_lowercase() as char;
                    let hit = ranges.iter().any(|(lo, hi)| *lo <= b && b <= *hi);
                    if hit != *neg {
                        ti += 1;
                        si += 1;
                        continue;
                    }
                }
            }
        }
        match star {
            Some((st, ss)) => {
                si = ss + 1;
                star = Some((st, ss + 1));
                ti = st + 1;
            }
            None => return Some(false),
        }
    }
    while ti < nt && matches!(toks[ti], FnTok::Star) {
        ti += 1;
    }
    Some(ti == nt)
}

pub(crate) fn seg_match_fast(p: &Option<Vec<FnTok>>, seg: &str) -> bool {
    match p {
        Some(toks) => match fnmatch_match_ascii(toks, seg) {
            Some(v) => v,
            None => fnmatch_match_str(toks, seg),
        },
        None => false,
    }
}

pub(crate) fn glob_segs_match_fast(psegs: &[Option<Vec<FnTok>>], rel: &str) -> bool {
    let count = rel.bytes().filter(|&b| b == b'/').count() + 1;
    let mut arr: [&str; 16] = [""; 16];
    let heap: Vec<&str>;
    let tsegs: &[&str] = if count <= 16 {
        for (k, s) in rel.split('/').enumerate() {
            arr[k] = s;
        }
        &arr[..count]
    } else {
        heap = rel.split('/').collect();
        &heap
    };
    let np = psegs.len() + 1;
    let nt = tsegs.len() + 1;
    fn rec(
        psegs: &[Option<Vec<FnTok>>],
        tsegs: &[&str],
        i: usize,
        j: usize,
        memo: &mut [u8],
        nt: usize,
    ) -> bool {
        let key = i * nt + j;
        let m = memo[key];
        if m != 0 {
            return m == 2;
        }
        let res = if i >= psegs.len() {
            j >= tsegs.len()
        } else if psegs[i].is_none() {
            (j..=tsegs.len()).any(|k| rec(psegs, tsegs, i + 1, k, memo, nt))
        } else if j >= tsegs.len() {
            false
        } else if !seg_match_fast(&psegs[i], tsegs[j]) {
            false
        } else {
            rec(psegs, tsegs, i + 1, j + 1, memo, nt)
        };
        memo[key] = if res { 2 } else { 1 };
        res
    }
    if np * nt <= 256 {
        let mut memo = [0u8; 256];
        rec(psegs, tsegs, 0, 0, &mut memo[..np * nt], nt)
    } else {
        let mut memo = vec![0u8; np * nt];
        rec(psegs, tsegs, 0, 0, &mut memo, nt)
    }
}

pub(crate) fn core_glob(patterns: &[String], root: &str) -> Vec<String> {
    let mut results: BTreeSet<String> = BTreeSet::new();
    for raw in patterns {
        let pat = raw.replace('\\', "/");
        if pat.is_empty() {
            continue;
        }
        let is_abs = pat.starts_with('/')
            || (pat.len() >= 2 && pat.as_bytes()[0].is_ascii_alphabetic() && pat.as_bytes()[1] == b':');
        if is_abs {
            let segs: Vec<&str> = pat.split('/').collect();
            let gi = segs
                .iter()
                .position(|s| s.contains('*') || s.contains('?') || s.contains('['));
            let (prefix, suffix_segs): (Vec<&str>, Vec<&str>) = match gi {
                Some(idx) => (segs[..idx].to_vec(), segs[idx..].to_vec()),
                None => {
                    if segs.is_empty() {
                        continue;
                    }
                    (segs[..segs.len() - 1].to_vec(), segs[segs.len() - 1..].to_vec())
                }
            };
            let slow_src: Vec<String> = suffix_segs
                .iter()
                .filter(|s| !s.is_empty())
                .map(|s| s.to_string())
                .collect();
            if slow_src.is_empty() {
                continue;
            }
            let slow = glob_compile_segs(&slow_src);
            let nonempty: Vec<&str> = prefix.iter().filter(|s| !s.is_empty()).copied().collect();
            let mut base = if pat.starts_with("//") {
                format!("//{}", nonempty.join("/"))
            } else if pat.starts_with('/') {
                format!("/{}", nonempty.join("/"))
            } else {
                let mut b = nonempty.join("/");
                if b.ends_with(':') {
                    b.push('/');
                }
                b
            };
            if base.is_empty() {
                base = "/".to_string();
            }
            for (full, rel) in walk_files_rel(&base) {
                if glob_segs_match_fast(&slow, &rel) {
                    results.insert(full.replace('\\', "/"));
                }
            }
        } else {
            let mut p: &str = &pat;
            while let Some(rest) = p.strip_prefix("./") {
                p = rest;
            }
            let mut segs: Vec<String> = p
                .split('/')
                .filter(|s| !s.is_empty() && *s != ".")
                .map(|s| s.to_string())
                .collect();
            if segs.is_empty() {
                continue;
            }
            let mut ups = 0usize;
            while !segs.is_empty() && segs[0] == ".." {
                ups += 1;
                segs.remove(0);
            }
            if segs.is_empty() {
                continue;
            }
            let root_s: &str = if root.is_empty() { "." } else { root };
            let (base, prefix_out): (String, String) = if ups > 0 {
                let mut joined = root_s.replace('\\', "/");
                for _ in 0..ups {
                    joined.push_str("/..");
                }
                (norm_forward(&joined), "../".repeat(ups))
            } else {
                (root_s.to_string(), String::new())
            };
            let slow = glob_compile_segs(&segs);
            for rel in walk_files_rel_only(&base) {
                if glob_segs_match_fast(&slow, &rel) {
                    results.insert(format!("{prefix_out}{rel}"));
                }
            }
        }
    }
    results.into_iter().collect()
}

pub(crate) fn expand_grep_paths(paths: &[String], glob_pat: Option<&str>) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for sp in paths {
        if Path::new(sp).is_dir() {
            if basename_is_git(sp) {
                continue;
            }
            let mut collected = walk_files_rel(sp);
            collected.sort_by(|a, b| a.1.cmp(&b.1));
            let g_toks = glob_pat.map(|g| fnmatch_compile(g));
            for (full, rel) in collected {
                if let Some(gt) = &g_toks {
                    let fname = rel.rsplit('/').next().unwrap_or(&rel);
                    if !fnmatch_match_str(gt, fname) && !fnmatch_match_str(gt, &rel) {
                        continue;
                    }
                }
                out.push(full);
            }
        } else {
            out.push(sp.clone());
        }
    }
    out
}

pub(crate) fn cmd_glob(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &["root"], &[], 0, usize::MAX) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    let root = parsed.get("root").unwrap_or(".");
    let results = core_glob(&parsed.pos, root);
    if results.is_empty() {
        return 1;
    }
    println!("{}", results.join("\n"));
    0
}

