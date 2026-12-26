use std::borrow::Cow;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::io::Write;

use crate::common::*;
use crate::read::*;
use crate::write::*;
use crate::glob::*;

// ---------------- small regex engine for grep (no regex crate allowed) ----------------
// Boolean search semantics only (grep needs match / no-match, no captures).
#[derive(Clone, Debug, PartialEq)]
pub(crate) enum ClassKind {
    Digit,
    NotDigit,
    Space,
    NotSpace,
    Word,
    NotWord,
}

#[derive(Clone, Debug)]
pub(crate) enum Node {
    Char(char),
    Any,
    Class { neg: bool, ranges: Vec<(char, char)>, kinds: Vec<ClassKind> },
    Start,
    End,
    WordBoundary(bool),
    Group { inner: Box<Rx>, index: usize, name: Option<String> },
    LookAhead(Box<Rx>, bool),
    LookBehind(Box<Rx>, bool),
    Repeat { node: Box<Node>, min: u32, max: Option<u32>, lazy: bool, possessive: bool },
}

#[derive(Clone, Debug)]
pub(crate) struct Rx {
    pub(crate) alts: Vec<Vec<Node>>,
}

pub(crate) struct RxParser {
    pub(crate) chars: Vec<char>,
    pub(crate) pos: usize,
    pub(crate) ngroups: usize,
    pub(crate) names: HashMap<String, usize>,
}

impl RxParser {
    pub(crate) fn peek(&self) -> Option<char> {
        self.chars.get(self.pos).copied()
    }
    pub(crate) fn peek2(&self) -> Option<char> {
        self.chars.get(self.pos + 1).copied()
    }
    pub(crate) fn bump(&mut self) -> Option<char> {
        let c = self.peek();
        if c.is_some() {
            self.pos += 1;
        }
        c
    }
    pub(crate) fn eat(&mut self, c: char) -> bool {
        if self.peek() == Some(c) {
            self.pos += 1;
            true
        } else {
            false
        }
    }

    pub(crate) fn parse_alt(&mut self, in_group: bool) -> Res<Rx> {
        let mut alts: Vec<Vec<Node>> = Vec::new();
        loop {
            let mut seq: Vec<Node> = Vec::new();
            loop {
                match self.peek() {
                    None => {
                        if in_group {
                            return Err("invalid regex: missing closing )".to_string());
                        }
                        break;
                    }
                    Some('|') | Some(')') => break,
                    _ => {}
                }
                let atom = self.parse_atom()?;
                seq.push(self.parse_quantifier(atom)?);
            }
            alts.push(seq);
            if self.eat('|') {
                continue;
            }
            break;
        }
        Ok(Rx { alts })
    }

    pub(crate) fn parse_quantifier(&mut self, atom: Node) -> Res<Node> {
        let mut node = atom;
        loop {
            let (min, max): (u32, Option<u32>) = match self.peek() {
                Some('*') => {
                    self.bump();
                    (0, None)
                }
                Some('+') => {
                    self.bump();
                    (1, None)
                }
                Some('?') => {
                    self.bump();
                    (0, Some(1))
                }
                Some('{') => match self.try_brace_quantifier() {
                    Some(pair) => pair,
                    None => break,
                },
                _ => break,
            };
            // lazy '?' or possessive '+' suffix directly follows the quantifier;
            // record it (boolean grep ignores both, the capture matcher needs lazy)
            let (lazy, possessive) = match self.peek() {
                Some('?') => {
                    self.bump();
                    (true, false)
                }
                Some('+') => {
                    self.bump();
                    (false, true)
                }
                _ => (false, false),
            };
            node = Node::Repeat { node: Box::new(node), min, max, lazy, possessive };
        }
        Ok(node)
    }

    pub(crate) fn try_brace_quantifier(&mut self) -> Option<(u32, Option<u32>)> {
        // at '{'; parse {n} {n,} {n,m}; on any failure treat '{' as a literal (no quantifier)
        let save = self.pos;
        self.bump();
        let mut a = String::new();
        while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
            a.push(self.bump().unwrap());
        }
        if a.is_empty() {
            self.pos = save;
            return None;
        }
        if self.eat('}') {
            let n: u32 = a.parse().ok()?;
            return Some((n, Some(n)));
        }
        if !self.eat(',') {
            self.pos = save;
            return None;
        }
        let mut b = String::new();
        while matches!(self.peek(), Some(c) if c.is_ascii_digit()) {
            b.push(self.bump().unwrap());
        }
        if !self.eat('}') {
            self.pos = save;
            return None;
        }
        let n: u32 = a.parse().ok()?;
        if b.is_empty() {
            return Some((n, None));
        }
        let m: u32 = b.parse().ok()?;
        Some((n, Some(m)))
    }

    pub(crate) fn parse_atom(&mut self) -> Res<Node> {
        let c = self.bump().ok_or("invalid regex: unexpected end".to_string())?;
        match c {
            '(' => {
                let mut lookahead: Option<bool> = None;
                let mut lookbehind: Option<bool> = None;
                let mut is_capture = true;
                let mut cap_name: Option<String> = None;
                if self.peek() == Some('?') {
                    // (?...) extensions
                    let save = self.pos;
                    self.bump();
                    match self.peek() {
                        Some(':') => {
                            self.bump();
                            is_capture = false;
                        }
                        Some('=') => {
                            self.bump();
                            lookahead = Some(false);
                            is_capture = false;
                        }
                        Some('!') => {
                            self.bump();
                            lookahead = Some(true);
                            is_capture = false;
                        }
                        Some('<') => {
                            // (?<=...) (?<!...) lookbehind, or (?<name>...) named group
                            self.bump();
                            match self.peek() {
                                Some('=') | Some('!') => {
                                    let neg = self.peek() == Some('!');
                                    self.bump();
                                    lookbehind = Some(neg);
                                    is_capture = false;
                                }
                                _ => {
                                    let mut name = String::new();
                                    while let Some(ch) = self.bump() {
                                        if ch == '>' {
                                            break;
                                        }
                                        name.push(ch);
                                    }
                                    cap_name = Some(name);
                                }
                            }
                        }
                        Some('P') => {
                            self.bump();
                            if self.eat('<') {
                                let mut name = String::new();
                                while let Some(ch) = self.bump() {
                                    if ch == '>' {
                                        break;
                                    }
                                    name.push(ch);
                                }
                                cap_name = Some(name);
                            } else if self.peek() == Some('=') {
                                return Err("unsupported regex construct: backreference".to_string());
                            } else {
                                self.pos = save;
                            }
                        }
                        Some('>') => {
                            return Err("unsupported regex construct: atomic group".to_string());
                        }
                        Some('(') => {
                            return Err("unsupported regex construct: conditional group".to_string());
                        }
                        _ => {
                            // inline flags like (?i) or (?i:...) : skip to ':' or ')'
                            while matches!(self.peek(), Some(ch) if ch.is_ascii_alphabetic() || ch == '-') {
                                self.bump();
                            }
                            if self.eat(':') {
                                // scoped flags: contents parse as a non-capturing group;
                                // flag semantics ignored (case folding is global)
                                is_capture = false;
                            } else if self.eat(')') {
                                return Ok(Node::Group {
                                    inner: Box::new(Rx { alts: vec![Vec::new()] }),
                                    index: 0,
                                    name: None,
                                });
                            } else {
                                self.pos = save;
                            }
                        }
                    }
                }
                // capture numbering follows opening-paren order
                let index = if is_capture && lookahead.is_none() && lookbehind.is_none() {
                    self.ngroups += 1;
                    let idx = self.ngroups;
                    if let Some(nm) = &cap_name {
                        self.names.insert(nm.clone(), idx);
                    }
                    idx
                } else {
                    0
                };
                let inner = self.parse_alt(true)?;
                if !self.eat(')') {
                    return Err("invalid regex: missing closing )".to_string());
                }
                match lookbehind {
                    Some(neg) => Ok(Node::LookBehind(Box::new(inner), neg)),
                    None => match lookahead {
                        Some(neg) => Ok(Node::LookAhead(Box::new(inner), neg)),
                        None => Ok(Node::Group { inner: Box::new(inner), index, name: cap_name }),
                    },
                }
            }
            '[' => self.parse_class(),
            '.' => Ok(Node::Any),
            '^' => Ok(Node::Start),
            '$' => Ok(Node::End),
            '*' | '+' | '?' => Err("invalid regex: nothing to repeat".to_string()),
            '\\' => self.parse_escape(),
            other => Ok(Node::Char(other)),
        }
    }

    pub(crate) fn parse_escape(&mut self) -> Res<Node> {
        let c = self
            .bump()
            .ok_or("invalid regex: trailing backslash".to_string())?;
        let kind_node = |k: ClassKind| Node::Class { neg: false, ranges: Vec::new(), kinds: vec![k] };
        if matches!(c, '1'..='9') {
            return Err("unsupported regex construct: backreference".to_string());
        }
        if c == 'k' && matches!(self.peek(), Some('<') | Some('\'')) {
            return Err("unsupported regex construct: backreference".to_string());
        }
        Ok(match c {
            'd' => kind_node(ClassKind::Digit),
            'D' => kind_node(ClassKind::NotDigit),
            's' => kind_node(ClassKind::Space),
            'S' => kind_node(ClassKind::NotSpace),
            'w' => kind_node(ClassKind::Word),
            'W' => kind_node(ClassKind::NotWord),
            'b' => Node::WordBoundary(true),
            'B' => Node::WordBoundary(false),
            'A' => Node::Start,
            'z' | 'Z' => Node::End,
            'n' => Node::Char('\n'),
            'r' => Node::Char('\r'),
            't' => Node::Char('\t'),
            'f' => Node::Char('\u{c}'),
            'v' => Node::Char('\u{b}'),
            'a' => Node::Char('\u{7}'),
            'x' => {
                let mut hex = String::new();
                for _ in 0..2 {
                    if matches!(self.peek(), Some(ch) if ch.is_ascii_hexdigit()) {
                        hex.push(self.bump().unwrap());
                    }
                }
                match u32::from_str_radix(&hex, 16).ok().and_then(char::from_u32) {
                    Some(ch) => Node::Char(ch),
                    None => Node::Char('x'),
                }
            }
            other => {
                if other.is_ascii_alphabetic() {
                    return Err(format!("unsupported regex construct: \\{other}"));
                }
                Node::Char(other)
            }
        })
    }

    pub(crate) fn parse_class(&mut self) -> Res<Node> {
        let mut neg = false;
        if self.peek() == Some('^') {
            self.bump();
            neg = true;
        }
        let mut ranges: Vec<(char, char)> = Vec::new();
        let mut kinds: Vec<ClassKind> = Vec::new();
        let mut first = true;
        loop {
            let c = self.bump().ok_or("invalid regex: missing closing ]".to_string())?;
            if c == ']' && !first {
                break;
            }
            first = false;
            // one class element: either a \kind, an escaped char, or a plain char
            let lo: Option<char> = if c == '\\' {
                let e = self
                    .bump()
                    .ok_or("invalid regex: trailing backslash".to_string())?;
                match e {
                    'd' => { kinds.push(ClassKind::Digit); None }
                    'D' => { kinds.push(ClassKind::NotDigit); None }
                    's' => { kinds.push(ClassKind::Space); None }
                    'S' => { kinds.push(ClassKind::NotSpace); None }
                    'w' => { kinds.push(ClassKind::Word); None }
                    'W' => { kinds.push(ClassKind::NotWord); None }
                    'n' => Some('\n'),
                    'r' => Some('\r'),
                    't' => Some('\t'),
                    other => Some(other),
                }
            } else {
                Some(c)
            };
            if let Some(lo_c) = lo {
                if self.peek() == Some('-') && self.peek2().map_or(false, |n| n != ']') {
                    self.bump();
                    let hi_raw = self
                        .bump()
                        .ok_or("invalid regex: missing closing ]".to_string())?;
                    let hi: char = if hi_raw == '\\' {
                        match self.bump() {
                            Some('n') => '\n',
                            Some('r') => '\r',
                            Some('t') => '\t',
                            Some(other) => other,
                            None => return Err("invalid regex: trailing backslash".to_string()),
                        }
                    } else {
                        hi_raw
                    };
                    ranges.push((lo_c, hi));
                } else {
                    ranges.push((lo_c, lo_c));
                }
            }
        }
        Ok(Node::Class { neg, ranges, kinds })
    }
}

pub(crate) fn rx_parse_full(pattern: &str) -> Res<(Rx, usize, HashMap<String, usize>)> {
    let mut p = RxParser {
        chars: pattern.chars().collect(),
        pos: 0,
        ngroups: 0,
        names: HashMap::new(),
    };
    let rx = p.parse_alt(false)?;
    if p.pos != p.chars.len() {
        return Err("invalid regex: unexpected )".to_string());
    }
    Ok((rx, p.ngroups, p.names))
}

pub(crate) fn rx_parse(pattern: &str) -> Res<Rx> {
    Ok(rx_parse_full(pattern)?.0)
}

pub(crate) fn char_eq(a: char, b: char, icase: bool) -> bool {
    if a == b {
        return true;
    }
    if !icase {
        return false;
    }
    a.to_lowercase().eq(b.to_lowercase()) || a.to_uppercase().eq(b.to_uppercase())
}

pub(crate) fn kind_matches(c: char, kind: &ClassKind) -> bool {
    match kind {
        ClassKind::Digit => c.is_ascii_digit(),
        ClassKind::NotDigit => !c.is_ascii_digit(),
        ClassKind::Space => c.is_whitespace(),
        ClassKind::NotSpace => !c.is_whitespace(),
        ClassKind::Word => c.is_alphanumeric() || c == '_',
        ClassKind::NotWord => !(c.is_alphanumeric() || c == '_'),
    }
}

pub(crate) fn class_matches(c: char, neg: bool, ranges: &[(char, char)], kinds: &[ClassKind], icase: bool) -> bool {
    let mut hit = ranges.iter().any(|(lo, hi)| *lo <= c && c <= *hi)
        || kinds.iter().any(|k| kind_matches(c, k));
    if !hit && icase {
        for v in c.to_lowercase().chain(c.to_uppercase()) {
            if ranges.iter().any(|(lo, hi)| *lo <= v && v <= *hi) {
                hit = true;
                break;
            }
        }
    }
    if neg { !hit } else { hit }
}

pub(crate) fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

pub(crate) fn rx_ends(rx: &Rx, txt: &[char], pos: usize, icase: bool) -> BTreeSet<usize> {
    let mut out: BTreeSet<usize> = BTreeSet::new();
    for alt in &rx.alts {
        let mut cur: BTreeSet<usize> = BTreeSet::new();
        cur.insert(pos);
        for node in alt {
            let mut next: BTreeSet<usize> = BTreeSet::new();
            for p in &cur {
                next.extend(node_ends(node, txt, *p, icase));
            }
            cur = next;
            if cur.is_empty() {
                break;
            }
        }
        out.extend(cur);
    }
    out
}

pub(crate) fn node_ends(node: &Node, txt: &[char], pos: usize, icase: bool) -> BTreeSet<usize> {
    let mut out: BTreeSet<usize> = BTreeSet::new();
    match node {
        Node::Char(c) => {
            if pos < txt.len() && char_eq(txt[pos], *c, icase) {
                out.insert(pos + 1);
            }
        }
        Node::Any => {
            if pos < txt.len() && txt[pos] != '\n' {
                out.insert(pos + 1);
            }
        }
        Node::Class { neg, ranges, kinds } => {
            if pos < txt.len() && class_matches(txt[pos], *neg, ranges, kinds, icase) {
                out.insert(pos + 1);
            }
        }
        Node::Start => {
            if pos == 0 {
                out.insert(pos);
            }
        }
        Node::End => {
            if pos == txt.len() {
                out.insert(pos);
            }
        }
        Node::WordBoundary(want) => {
            let before = pos > 0 && is_word_char(txt[pos - 1]);
            let after = pos < txt.len() && is_word_char(txt[pos]);
            if (before != after) == *want {
                out.insert(pos);
            }
        }
        Node::Group { inner, .. } => {
            out.extend(rx_ends(inner, txt, pos, icase));
        }
        Node::LookAhead(inner, neg) => {
            let exists = !rx_ends(inner, txt, pos, icase).is_empty();
            if exists != *neg {
                out.insert(pos);
            }
        }
        Node::LookBehind(inner, neg) => {
            let mut found = false;
            for s in 0..=pos {
                if rx_ends(inner, txt, s, icase).contains(&pos) {
                    found = true;
                    break;
                }
            }
            if found != *neg {
                out.insert(pos);
            }
        }
        Node::Repeat { node: inner, min, max, .. } => {
            let mut frontier: BTreeSet<usize> = BTreeSet::new();
            frontier.insert(pos);
            let mut seen: HashSet<BTreeSet<usize>> = HashSet::new();
            let mut count: u32 = 0;
            let cap: u32 = 4096 + 4 * (txt.len() as u32 + 2);
            loop {
                if count >= *min {
                    out.extend(frontier.iter().copied());
                }
                if let Some(mx) = max {
                    if count >= *mx {
                        break;
                    }
                }
                if count >= cap {
                    break;
                }
                if !seen.insert(frontier.clone()) {
                    // zero-width cycle: same positions recur forever; if min is
                    // reachable by cycling, frontier positions are valid ends
                    if max.is_none() || count < *min {
                        out.extend(frontier.iter().copied());
                    }
                    break;
                }
                let mut next: BTreeSet<usize> = BTreeSet::new();
                for p in &frontier {
                    next.extend(node_ends(inner, txt, *p, icase));
                }
                if next.is_empty() {
                    break;
                }
                frontier = next;
                count += 1;
            }
        }
    }
    out
}

pub(crate) fn rx_search(rx: &Rx, line: &str, icase: bool) -> bool {
    let txt: Vec<char> = line.chars().collect();
    for start in 0..=txt.len() {
        if !rx_ends(rx, &txt, start, icase).is_empty() {
            return true;
        }
    }
    false
}

// ---------------- capture-aware matcher (regex replace, v6) ----------------
// Priority-ordered ends: alternation left-to-right, greedy/lazy repeats per
// their marker; a sequence fold preserves lexicographic backtracking order.
pub(crate) type Caps = std::rc::Rc<Vec<Option<(usize, usize)>>>;

pub(crate) fn dedup_states(states: Vec<(usize, Caps)>) -> Vec<(usize, Caps)> {
    let mut out: Vec<(usize, Caps)> = Vec::new();
    for st in states {
        if !out.iter().any(|(p, c)| *p == st.0 && *c == st.1) {
            out.push(st);
        }
    }
    out
}

pub(crate) fn rx_ends_cap(rx: &Rx, txt: &[char], pos: usize, caps: &Caps) -> Vec<(usize, Caps)> {
    let mut out: Vec<(usize, Caps)> = Vec::new();
    for alt in &rx.alts {
        let mut cur: Vec<(usize, Caps)> = vec![(pos, caps.clone())];
        for node in alt {
            let mut next: Vec<(usize, Caps)> = Vec::new();
            for (p, c) in &cur {
                next.extend(node_ends_cap(node, txt, *p, c));
            }
            cur = dedup_states(next);
            if cur.is_empty() {
                break;
            }
        }
        out.extend(cur);
    }
    dedup_states(out)
}

pub(crate) fn node_ends_cap(node: &Node, txt: &[char], pos: usize, caps: &Caps) -> Vec<(usize, Caps)> {
    match node {
        Node::Char(c) => {
            if pos < txt.len() && txt[pos] == *c {
                vec![(pos + 1, caps.clone())]
            } else {
                Vec::new()
            }
        }
        Node::Any => {
            if pos < txt.len() && txt[pos] != '\n' {
                vec![(pos + 1, caps.clone())]
            } else {
                Vec::new()
            }
        }
        Node::Class { neg, ranges, kinds } => {
            if pos < txt.len() && class_matches(txt[pos], *neg, ranges, kinds, false) {
                vec![(pos + 1, caps.clone())]
            } else {
                Vec::new()
            }
        }
        Node::Start => {
            if pos == 0 {
                vec![(pos, caps.clone())]
            } else {
                Vec::new()
            }
        }
        Node::End => {
            // Python `$` (no MULTILINE): end of text, or just before a final
            // newline at the end of the text.
            let at_end = pos == txt.len()
                || (pos + 1 == txt.len() && txt[pos] == '\n')
                || (pos + 2 == txt.len() && txt[pos] == '\r' && txt[pos + 1] == '\n');
            if at_end {
                vec![(pos, caps.clone())]
            } else {
                Vec::new()
            }
        }
        Node::WordBoundary(want) => {
            let before = pos > 0 && is_word_char(txt[pos - 1]);
            let after = pos < txt.len() && is_word_char(txt[pos]);
            if (before != after) == *want {
                vec![(pos, caps.clone())]
            } else {
                Vec::new()
            }
        }
        Node::Group { inner, index, .. } => {
            let mut out: Vec<(usize, Caps)> = Vec::new();
            for (end, mut c2) in rx_ends_cap(inner, txt, pos, caps) {
                if *index >= 1 && *index < c2.len() {
                    std::rc::Rc::make_mut(&mut c2)[*index] = Some((pos, end));
                }
                out.push((end, c2));
            }
            out
        }
        Node::LookAhead(inner, neg) => {
            let res = rx_ends_cap(inner, txt, pos, caps);
            if *neg {
                if res.is_empty() {
                    vec![(pos, caps.clone())]
                } else {
                    Vec::new()
                }
            } else if let Some((_, c2)) = res.into_iter().next() {
                vec![(pos, c2)]
            } else {
                Vec::new()
            }
        }
        Node::LookBehind(inner, neg) => {
            let mut found: Option<Caps> = None;
            for s in 0..=pos {
                for (e, c2) in rx_ends_cap(inner, txt, s, caps) {
                    if e == pos {
                        found = Some(c2);
                        break;
                    }
                }
                if found.is_some() {
                    break;
                }
            }
            match (*neg, found) {
                (false, Some(c2)) => vec![(pos, c2)],
                (true, None) => vec![(pos, caps.clone())],
                _ => Vec::new(),
            }
        }
        Node::Repeat { node: inner, min, max, lazy, possessive } => {
            if *possessive {
                return Vec::new(); // refused earlier in apply_regex
            }
            let limit: usize = match max {
                Some(mx) => *mx as usize,
                None => (txt.len() + *min as usize + 2).max(*min as usize),
            };
            // levels[k] = states after exactly k repetitions; a zero-width
            // repetition is kept for that level but never expanded further.
            let mut levels: Vec<Vec<(usize, Caps)>> = vec![vec![(pos, caps.clone())]];
            let mut dead: Vec<Vec<bool>> = vec![vec![false]];
            for k in 0..limit {
                let mut next: Vec<(usize, Caps)> = Vec::new();
                let mut next_dead: Vec<bool> = Vec::new();
                for (idx, (p, c)) in levels[k].iter().enumerate() {
                    if dead[k][idx] {
                        continue;
                    }
                    for (e, c2) in node_ends_cap(inner, txt, *p, c) {
                        if !next.iter().any(|(ep, cp)| *ep == e && *cp == c2) {
                            next.push((e, c2));
                            next_dead.push(e == *p);
                        }
                    }
                }
                if next.is_empty() {
                    break;
                }
                levels.push(next);
                dead.push(next_dead);
            }
            let min_u = *min as usize;
            let mut out: Vec<(usize, Caps)> = Vec::new();
            if *lazy {
                for lvl in levels.iter().skip(min_u) {
                    out.extend(lvl.iter().cloned());
                }
            } else {
                for lvl in levels.iter().skip(min_u).rev() {
                    out.extend(lvl.iter().cloned());
                }
            }
            out
        }
    }
}

pub(crate) fn rx_has_possessive(rx: &Rx) -> bool {
    fn node_has(node: &Node) -> bool {
        match node {
            Node::Repeat { node: inner, possessive, .. } => *possessive || node_has(inner),
            Node::Group { inner, .. } => rx_has_possessive(inner),
            Node::LookAhead(inner, _) | Node::LookBehind(inner, _) => rx_has_possessive(inner),
            _ => false,
        }
    }
    rx.alts.iter().flat_map(|a| a.iter()).any(node_has)
}

pub(crate) enum ReplTok {
    Lit(String),
    Group(usize),
    Name(String),
}

pub(crate) fn parse_repl_tokens(repl: &str, ngroups: usize, names: &HashMap<String, usize>) -> Res<Vec<ReplTok>> {
    let chars: Vec<char> = repl.chars().collect();
    let mut tokens: Vec<ReplTok> = Vec::new();
    let mut lit = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        let c = chars[i];
        if c != '\\' {
            lit.push(c);
            i += 1;
            continue;
        }
        if i + 1 >= chars.len() {
            return Err("unsupported regex construct: trailing backslash".to_string());
        }
        let nxt = chars[i + 1];
        if nxt == '\\' {
            lit.push('\\');
            i += 2;
            continue;
        }
        if ('1'..='9').contains(&nxt) {
            let g = nxt as usize - '0' as usize;
            if g > ngroups {
                return Err(format!("unsupported regex construct: \\{g}"));
            }
            if !lit.is_empty() {
                tokens.push(ReplTok::Lit(std::mem::take(&mut lit)));
            }
            tokens.push(ReplTok::Group(g));
            i += 2;
            continue;
        }
        if nxt == 'g' {
            if i + 2 < chars.len() && chars[i + 2] == '<' {
                let mut j = i + 3;
                while j < chars.len() && chars[j] != '>' {
                    j += 1;
                }
                if j >= chars.len() {
                    return Err("unsupported regex construct: \\g<".to_string());
                }
                let name: String = chars[i + 3..j].iter().collect();
                let is_num = !name.is_empty() && name.chars().all(|c| c.is_ascii_digit());
                if is_num {
                    let g: usize = name.parse().unwrap_or(usize::MAX);
                    if g > ngroups {
                        return Err(format!("unsupported regex construct: \\g<{name}>"));
                    }
                    if !lit.is_empty() {
                        tokens.push(ReplTok::Lit(std::mem::take(&mut lit)));
                    }
                    tokens.push(ReplTok::Group(g));
                } else if names.contains_key(&name) {
                    if !lit.is_empty() {
                        tokens.push(ReplTok::Lit(std::mem::take(&mut lit)));
                    }
                    tokens.push(ReplTok::Name(name));
                } else {
                    return Err(format!("unsupported regex construct: \\g<{name}>"));
                }
                i = j + 1;
                continue;
            }
            return Err("unsupported regex construct: \\g".to_string());
        }
        return Err(format!("unsupported regex construct: \\{nxt}"));
    }
    if !lit.is_empty() {
        tokens.push(ReplTok::Lit(lit));
    }
    Ok(tokens)
}

pub(crate) fn normalize_unsupported(e: String) -> String {
    if let Some(rest) = e.strip_prefix("unsupported regex construct:") {
        format!("unsupported regex construct:{rest}")
    } else if let Some(rest) = e.strip_prefix("invalid regex: ") {
        format!("unsupported regex construct: {rest}")
    } else {
        format!("unsupported regex construct: {e}")
    }
}

pub(crate) fn rx_prefix_literals(rx: &Rx) -> Option<Vec<String>> {
    let mut out = Vec::new();
    for alt in &rx.alts {
        let mut lit = String::new();
        let mut iter = alt.iter();
        let mut nodes: Vec<&Node> = Vec::new();
        for n in &mut iter {
            nodes.push(n);
        }
        let mut i = 0usize;
        while i < nodes.len() {
            match nodes[i] {
                Node::Start | Node::WordBoundary(_) | Node::LookAhead(..) | Node::LookBehind(..) => i += 1,
                _ => break,
            }
        }
        let mut ok = true;
        while i < nodes.len() {
            let n = nodes[i];
            if let Some(c) = node_single_char(n) {
                lit.push(c);
                i += 1;
                continue;
            }
            if let Node::Repeat { node, min, .. } = n {
                if *min >= 1 {
                    if let Some(c) = node_single_char(node) {
                        lit.push(c);
                        break;
                    }
                }
            }
            ok = false;
            break;
        }
        if !ok || lit.is_empty() {
            return None;
        }
        out.push(lit);
    }
    Some(out)
}

// Fast path for linear ASCII patterns: deterministic single-char steps plus
// greedy/lazy single-char repeats, compiled to a small backtracking bytecode
// VM over the UTF-8 bytes. Any construct outside that subset falls back to
// the generic capture matcher below, so semantics stay identical.
#[derive(Clone, Copy)]
pub(crate) enum FInst {
    Char(u8),
    Class(u128),
    Start,
    End,
    Save(usize),
    Jmp(usize),
    Split(usize, usize),
    Match,
}

pub(crate) fn class_ascii_mask(neg: bool, ranges: &[(char, char)], kinds: &[ClassKind]) -> Option<u128> {
    if neg {
        return None;
    }
    let mut mask: u128 = 0;
    for &(lo, hi) in ranges {
        if hi as u32 >= 128 || lo > hi {
            return None;
        }
        for c in lo as u32..=hi as u32 {
            mask |= 1u128 << c;
        }
    }
    for k in kinds {
        if matches!(k, ClassKind::Digit) {
            for c in b'0'..=b'9' {
                mask |= 1u128 << c;
            }
        } else {
            return None;
        }
    }
    Some(mask)
}

pub(crate) fn compile_linear_rx(rx: &Rx) -> Option<Vec<FInst>> {
    if rx.alts.len() != 1 {
        return None;
    }
    fn seq(nodes: &[Node], prog: &mut Vec<FInst>) -> Option<()> {
        for n in nodes {
            match n {
                Node::Char(c) => {
                    if *c as u32 >= 128 {
                        return None;
                    }
                    prog.push(FInst::Char(*c as u8));
                }
                Node::Class { neg, ranges, kinds } => {
                    prog.push(FInst::Class(class_ascii_mask(*neg, ranges, kinds)?));
                }
                Node::Start => prog.push(FInst::Start),
                Node::End => prog.push(FInst::End),
                Node::Group { inner, index, .. } => {
                    if inner.alts.len() != 1 {
                        return None;
                    }
                    if *index >= 1 {
                        prog.push(FInst::Save(2 * index));
                    }
                    seq(&inner.alts[0], prog)?;
                    if *index >= 1 {
                        prog.push(FInst::Save(2 * index + 1));
                    }
                }
                Node::Repeat { node, min, max, lazy, possessive } => {
                    if *possessive || *min > 4096 {
                        return None;
                    }
                    let single = match &**node {
                        Node::Char(c) => {
                            if *c as u32 >= 128 {
                                return None;
                            }
                            FInst::Char(*c as u8)
                        }
                        Node::Class { neg, ranges, kinds } => {
                            FInst::Class(class_ascii_mask(*neg, ranges, kinds)?)
                        }
                        _ => return None,
                    };
                    for _ in 0..*min {
                        prog.push(single);
                    }
                    match max {
                        Some(mx) if *mx == *min => {}
                        Some(mx) => {
                            let extra = (*mx as usize).saturating_sub(*min as usize);
                            if extra > 4096 {
                                return None;
                            }
                            let mut splits: Vec<usize> = Vec::with_capacity(extra);
                            for _ in 0..extra {
                                splits.push(prog.len());
                                prog.push(FInst::Split(0, 0));
                                prog.push(single);
                            }
                            let after = prog.len();
                            for sp in splits {
                                prog[sp] = if *lazy {
                                    FInst::Split(after, sp + 1)
                                } else {
                                    FInst::Split(sp + 1, after)
                                };
                            }
                        }
                        None => {
                            let l1 = prog.len();
                            prog.push(FInst::Split(0, 0));
                            prog.push(single);
                            prog.push(FInst::Jmp(l1));
                            let after = prog.len();
                            prog[l1] = if *lazy {
                                FInst::Split(after, l1 + 1)
                            } else {
                                FInst::Split(l1 + 1, after)
                            };
                        }
                    }
                }
                _ => return None,
            }
        }
        Some(())
    }
    let mut prog: Vec<FInst> = Vec::new();
    seq(&rx.alts[0], &mut prog)?;
    if prog.len() > 100000 {
        return None;
    }
    prog.push(FInst::Match);
    Some(prog)
}

pub(crate) fn fvm_backtrack(
    stack: &mut Vec<(usize, usize, usize)>,
    trail: &mut Vec<(usize, Option<usize>)>,
    slots: &mut [Option<usize>],
    pc: &mut usize,
    sp: &mut usize,
) -> bool {
    match stack.pop() {
        Some((npc, nsp, tlen)) => {
            while trail.len() > tlen {
                let (k, old) = trail.pop().unwrap();
                slots[k] = old;
            }
            *pc = npc;
            *sp = nsp;
            true
        }
        None => false,
    }
}

pub(crate) fn fvm_run(
    prog: &[FInst],
    bytes: &[u8],
    start: usize,
    slots: &mut [Option<usize>],
    budget: &mut u64,
) -> Result<Option<usize>, ()> {
    let mut pc: usize = 0;
    let mut sp: usize = start;
    let mut stack: Vec<(usize, usize, usize)> = Vec::new();
    let mut trail: Vec<(usize, Option<usize>)> = Vec::new();
    loop {
        if *budget == 0 {
            return Err(());
        }
        *budget -= 1;
        let ok = match prog[pc] {
            FInst::Char(b) => {
                if sp < bytes.len() && bytes[sp] == b {
                    sp += 1;
                    pc += 1;
                    continue;
                }
                false
            }
            FInst::Class(mask) => {
                if sp < bytes.len() && bytes[sp] < 128 && (mask >> bytes[sp]) & 1 == 1 {
                    sp += 1;
                    pc += 1;
                    continue;
                }
                false
            }
            FInst::Start => {
                if sp == 0 {
                    pc += 1;
                    continue;
                }
                false
            }
            FInst::End => {
                let len = bytes.len();
                let at_end = sp == len
                    || (sp + 1 == len && bytes[sp] == b'\n')
                    || (sp + 2 == len && bytes[sp] == b'\r' && bytes[sp + 1] == b'\n');
                if at_end {
                    pc += 1;
                    continue;
                }
                false
            }
            FInst::Save(k) => {
                trail.push((k, slots[k]));
                slots[k] = Some(sp);
                pc += 1;
                continue;
            }
            FInst::Jmp(x) => {
                pc = x;
                continue;
            }
            FInst::Split(x, y) => {
                stack.push((y, sp, trail.len()));
                pc = x;
                continue;
            }
            FInst::Match => return Ok(Some(sp)),
        };
        if !ok && !fvm_backtrack(&mut stack, &mut trail, slots, &mut pc, &mut sp) {
            return Ok(None);
        }
    }
}

pub(crate) fn next_char_start(bytes: &[u8], pos: usize) -> usize {
    let mut i = pos + 1;
    while i < bytes.len() && (bytes[i] & 0xC0) == 0x80 {
        i += 1;
    }
    i
}

pub(crate) fn apply_regex_linear(
    text: &str,
    rx: &Rx,
    prog: &[FInst],
    tokens: &[ReplTok],
    names: &HashMap<String, usize>,
    ngroups: usize,
    spec: &CountSpec,
    spec_str: &str,
) -> Option<Res<(String, usize)>> {
    let bytes = text.as_bytes();
    let cands: Option<Vec<usize>> = rx_prefix_literals(rx).map(|lits| {
        let mut offs: Vec<usize> = Vec::new();
        for lit in &lits {
            for (b, _) in text.match_indices(lit.as_str()) {
                offs.push(b);
            }
        }
        offs.sort_unstable();
        offs.dedup();
        offs
    });
    let mut budget: u64 = 20_000_000;
    let mut slots: Vec<Option<usize>> = vec![None; 2 * (ngroups + 1)];
    let mut result = String::with_capacity(text.len());
    let mut last = 0usize;
    let mut search_from = 0usize;
    let mut found = 0usize;
    let mut ci = 0usize;
    loop {
        if search_from > bytes.len() {
            break;
        }
        let mut hit: Option<(usize, usize)> = None;
        match &cands {
            Some(cs) => {
                while ci < cs.len() && cs[ci] < search_from {
                    ci += 1;
                }
                while ci < cs.len() {
                    let s = cs[ci];
                    for v in slots.iter_mut() {
                        *v = None;
                    }
                    match fvm_run(prog, bytes, s, &mut slots, &mut budget) {
                        Ok(Some(e)) => {
                            hit = Some((s, e));
                            break;
                        }
                        Ok(None) => {}
                        Err(()) => return None,
                    }
                    ci += 1;
                }
            }
            None => {
                let mut s = search_from;
                while s <= bytes.len() {
                    for v in slots.iter_mut() {
                        *v = None;
                    }
                    match fvm_run(prog, bytes, s, &mut slots, &mut budget) {
                        Ok(Some(e)) => {
                            hit = Some((s, e));
                            break;
                        }
                        Ok(None) => {}
                        Err(()) => return None,
                    }
                    if s == bytes.len() {
                        break;
                    }
                    s = next_char_start(bytes, s);
                }
            }
        }
        let (s, e) = match hit {
            Some(h) => h,
            None => break,
        };
        found += 1;
        result.push_str(&text[last..s]);
        for tok in tokens {
            match tok {
                ReplTok::Lit(t) => result.push_str(t),
                ReplTok::Group(g) => {
                    if *g == 0 {
                        result.push_str(&text[s..e]);
                    } else if let (Some(Some(gs)), Some(Some(ge))) =
                        (slots.get(2 * g).copied(), slots.get(2 * g + 1).copied())
                    {
                        result.push_str(&text[gs..ge]);
                    }
                }
                ReplTok::Name(nm) => {
                    if let Some(idx) = names.get(nm) {
                        if let (Some(Some(gs)), Some(Some(ge))) =
                            (slots.get(2 * idx).copied(), slots.get(2 * idx + 1).copied())
                        {
                            result.push_str(&text[gs..ge]);
                        }
                    }
                }
            }
        }
        last = e;
        if e > s {
            search_from = e;
        } else if e >= bytes.len() {
            search_from = e + 1;
        } else {
            search_from = next_char_start(bytes, e);
        }
    }
    if !count_ok(found, spec) {
        return Some(Err(format!("count guard failed (expected {spec_str}, found {found})")));
    }
    result.push_str(&text[last..]);
    Some(Ok((result, found)))
}

pub(crate) fn apply_regex(
    text: &str,
    pattern: &str,
    repl: &str,
    spec: &CountSpec,
    spec_str: &str,
    nl: &str,
) -> Res<(String, usize)> {
    if pattern.is_empty() {
        return Err("regex: pattern must not be empty".to_string());
    }
    let pat_n = to_file_nl(pattern, nl);
    let repl_n = to_file_nl(repl, nl);
    let (rx, ngroups, names) = rx_parse_full(&pat_n).map_err(normalize_unsupported)?;
    if rx_has_possessive(&rx) {
        return Err("unsupported regex construct: possessive quantifier".to_string());
    }
    let tokens = parse_repl_tokens(&repl_n, ngroups, &names)?;
    if let Some(prog) = compile_linear_rx(&rx) {
        if let Some(res) = apply_regex_linear(text, &rx, &prog, &tokens, &names, ngroups, spec, spec_str) {
            return res;
        }
    }
    let txt: Vec<char> = text.chars().collect();
    let empty_caps: Caps = std::rc::Rc::new(vec![None; ngroups + 1]);
    let mut matches: Vec<(usize, usize, Caps)> = Vec::new();
    let cand_starts: Option<Vec<usize>> = rx_prefix_literals(&rx).map(|lits| {
        let byte_pos: Vec<usize> = text.char_indices().map(|(b, _)| b).collect();
        let mut offs: Vec<usize> = Vec::new();
        for lit in &lits {
            for (b, _) in text.match_indices(lit.as_str()) {
                offs.push(b);
            }
        }
        offs.sort_unstable();
        offs.dedup();
        offs.into_iter().filter_map(|b| byte_pos.binary_search(&b).ok()).collect()
    });
    let mut search_from = 0usize;
    while search_from <= txt.len() {
        let mut found_match: Option<(usize, usize, Caps)> = None;
        match &cand_starts {
            Some(cands) => {
                for &start in cands.iter().filter(|&&s| s >= search_from) {
                    let ends = rx_ends_cap(&rx, &txt, start, &empty_caps);
                    if let Some((end, caps)) = ends.into_iter().next() {
                        found_match = Some((start, end, caps));
                        break;
                    }
                }
            }
            None => {
                for start in search_from..=txt.len() {
                    let ends = rx_ends_cap(&rx, &txt, start, &empty_caps);
                    if let Some((end, caps)) = ends.into_iter().next() {
                        found_match = Some((start, end, caps));
                        break;
                    }
                }
            }
        }
        let (s, e, caps) = match found_match {
            Some(m) => m,
            None => break,
        };
        matches.push((s, e, caps));
        if e > s {
            search_from = e;
        } else {
            search_from = e + 1;
        }
    }
    let found = matches.len();
    if !count_ok(found, spec) {
        return Err(format!("count guard failed (expected {spec_str}, found {found})"));
    }
    let mut result = String::new();
    let mut last = 0usize;
    for (s, e, caps) in &matches {
        result.extend(&txt[last..*s]);
        for tok in &tokens {
            match tok {
                ReplTok::Lit(t) => result.push_str(t),
                ReplTok::Group(g) => {
                    if *g == 0 {
                        result.extend(&txt[*s..*e]);
                    } else if let Some(Some((gs, ge))) = caps.get(*g) {
                        result.extend(&txt[*gs..*ge]);
                    }
                }
                ReplTok::Name(nm) => {
                    if let Some(idx) = names.get(nm) {
                        if let Some(Some((gs, ge))) = caps.get(*idx) {
                            result.extend(&txt[*gs..*ge]);
                        }
                    }
                }
            }
        }
        last = *e;
    }
    result.extend(&txt[last..]);
    Ok((result, found))
}

pub(crate) fn is_literal_pattern(p: &str) -> bool {
    !p.bytes().any(|b| {
        matches!(
            b,
            b'.' | b'*' | b'+' | b'?' | b'(' | b')' | b'[' | b']' | b'{' | b'}' | b'^' | b'$'
                | b'|' | b'\\'
        )
    })
}

pub(crate) fn node_single_char(n: &Node) -> Option<char> {
    match n {
        Node::Char(c) => Some(*c),
        Node::Class { neg, ranges, kinds } if !*neg && kinds.is_empty() && ranges.len() == 1 && ranges[0].0 == ranges[0].1 => {
            Some(ranges[0].0)
        }
        _ => None,
    }
}

pub(crate) fn seq_longest_literal(nodes: &[Node]) -> String {
    fn flush(cur: &mut String, best: &mut String) {
        if cur.chars().count() > best.chars().count() {
            *best = std::mem::take(cur);
        } else {
            cur.clear();
        }
    }
    fn consider(cand: String, best: &mut String) {
        if cand.chars().count() > best.chars().count() {
            *best = cand;
        }
    }
    let mut best = String::new();
    let mut cur = String::new();
    for n in nodes {
        match n {
            Node::Char(c) => cur.push(*c),
            Node::Class { .. } if node_single_char(n).is_some() => cur.push(node_single_char(n).unwrap()),
            Node::Repeat { node, min, .. } if *min >= 1 => {
                if let Some(c) = node_single_char(node) {
                    cur.push(c);
                    flush(&mut cur, &mut best);
                } else {
                    flush(&mut cur, &mut best);
                    if let Node::Group { inner, .. } = &**node {
                        if inner.alts.len() == 1 {
                            consider(seq_longest_literal(&inner.alts[0]), &mut best);
                        }
                    }
                }
            }
            Node::Group { inner, .. } => {
                flush(&mut cur, &mut best);
                if inner.alts.len() == 1 {
                    consider(seq_longest_literal(&inner.alts[0]), &mut best);
                }
            }
            Node::Start | Node::End | Node::WordBoundary(_) | Node::LookAhead(..) | Node::LookBehind(..) => {}
            _ => flush(&mut cur, &mut best),
        }
    }
    flush(&mut cur, &mut best);
    best
}

pub(crate) fn rx_required_literals(rx: &Rx) -> Option<Vec<String>> {
    let mut out = Vec::new();
    for alt in &rx.alts {
        let lit = seq_longest_literal(alt);
        if lit.is_empty() {
            return None;
        }
        out.push(lit);
    }
    Some(out)
}

pub(crate) fn grep_line_span(text: &str, start: usize) -> (usize, usize) {
    match text[start..].find('\n') {
        Some(r) => {
            let nl = start + r;
            let mut e = nl;
            if e > start && text.as_bytes()[e - 1] == b'\r' {
                e -= 1;
            }
            (e, nl + 1)
        }
        None => (text.len(), text.len()),
    }
}

pub(crate) fn advance_line(text: &str, line_no: &mut usize, line_start: &mut usize, hit: usize) -> (usize, usize, usize, usize) {
    loop {
        let (e, ns) = grep_line_span(text, *line_start);
        if hit < ns || ns >= text.len() {
            return (*line_no, *line_start, e, ns);
        }
        *line_no += 1;
        *line_start = ns;
    }
}

pub(crate) fn core_grep(
    pattern: &str,
    files: &[String],
    ignore_case: bool,
    max_matches: usize,
    full: bool,
    glob_pat: Option<&str>,
) -> Res<(String, usize, Vec<String>, bool)> {
    let literal = !ignore_case && is_literal_pattern(pattern);
    let rx = if literal { None } else { Some(rx_parse(pattern)?) };
    let expanded: Vec<String> = expand_grep_paths(files, glob_pat);
    let files: &[String] = &expanded;
    let mut out: Vec<String> = Vec::new();
    let mut skipped: Vec<String> = Vec::new();
    let mut truncated = false;
    'outer: for path in files {
        let raw = match std::fs::read(path) {
            Ok(r) => r,
            Err(_) => continue,
        };
        let enc = sniff_enc(&raw);
        let text_cow: Cow<'_, str> = if enc == Enc::Utf8 {
            let upto = raw.len().min(8192);
            if raw[..upto].contains(&0) {
                skipped.push(path.clone());
                continue;
            }
            let bytes: &[u8] = if raw.starts_with(BOM) { &raw[BOM.len()..] } else { &raw[..] };
            match std::str::from_utf8(bytes) {
                Ok(s) => Cow::Borrowed(s),
                Err(_) => {
                    skipped.push(path.clone());
                    continue;
                }
            }
        } else if enc == Enc::Latin1 {
            match decode_strict(&raw, path) {
                Ok((t, _)) => Cow::Owned(t),
                Err(_) => {
                    skipped.push(path.clone());
                    continue;
                }
            }
        } else {
            match decode_strict(&raw, path) {
                Ok((t, _)) => {
                    if t.contains('\u{0}') {
                        skipped.push(path.clone());
                        continue;
                    }
                    Cow::Owned(t)
                }
                Err(_) => {
                    skipped.push(path.clone());
                    continue;
                }
            }
        };
        let text: &str = &text_cow;
        let mut handled = false;
        if literal && !pattern.contains('\n') {
            handled = true;
            let mut pos = 0usize;
            let mut line_no = 1usize;
            let mut line_start = 0usize;
            while pos < text.len() {
                let rel = match text[pos..].find(pattern) {
                    Some(r) => r,
                    None => break,
                };
                let hit = pos + rel;
                let (ln, ls, le, ns) = advance_line(text, &mut line_no, &mut line_start, hit);
                if max_matches > 0 && out.len() >= max_matches {
                    truncated = true;
                    break 'outer;
                }
                let line = &text[ls..le];
                let shown = if full { line.to_string() } else { elide_line(line) };
                out.push(format!("{path}:{}:{}", ln, shown));
                pos = ns;
            }
        } else if !literal && !ignore_case {
            if let Some(lits) = rx_required_literals(rx.as_ref().unwrap()) {
                handled = true;
                let mut hits: Vec<usize> = Vec::new();
                for lit in &lits {
                    for (off, _) in text.match_indices(lit.as_str()) {
                        hits.push(off);
                    }
                }
                hits.sort_unstable();
                hits.dedup();
                let mut line_no = 1usize;
                let mut line_start = 0usize;
                let mut last_line = 0usize;
                for hit in hits {
                    let (ln, ls, le, _ns) = advance_line(text, &mut line_no, &mut line_start, hit);
                    if ln == last_line {
                        continue;
                    }
                    last_line = ln;
                    let line = &text[ls..le];
                    if rx_search(rx.as_ref().unwrap(), line, false) {
                        if max_matches > 0 && out.len() >= max_matches {
                            truncated = true;
                            break 'outer;
                        }
                        let shown = if full { line.to_string() } else { elide_line(line) };
                        out.push(format!("{path}:{}:{}", ln, shown));
                    }
                }
            }
        }
        if !handled {
            for (i, line) in text.lines().enumerate() {
                let matched = if literal {
                    line.contains(pattern)
                } else {
                    rx_search(rx.as_ref().unwrap(), line, ignore_case)
                };
                if matched {
                    if max_matches > 0 && out.len() >= max_matches {
                        truncated = true;
                        break 'outer;
                    }
                    let shown = if full { line.to_string() } else { elide_line(line) };
                    out.push(format!("{path}:{}:{}", i + 1, shown));
                }
            }
        }
    }
    let count = out.len();
    Ok((out.join("\n"), count, skipped, truncated))
}

pub(crate) fn cmd_regex(args: &[String]) -> i32 {
    let parsed = match parse_cli(
        args,
        &["count", "hash", "expect-hash"],
        &["dry-run", "no-backup", "no-fsync"],
        3,
        3,
    ) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.len() < 3 {
        return cli_fail("regex needs FILE PATTERN REPL");
    }
    let file = parsed.pos[0].clone();
    let pattern = parsed.pos[1].clone();
    let repl = parsed.pos[2].clone();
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
    let (result, found) = match apply_regex(&text, &pattern, &repl, &spec, &spec_str, nl) {
        Ok(v) => v,
        Err(e) => return cli_fail(&format!("{file}: {e}; file untouched")),
    };
    if let Err(e) = check_json(&file, &result) {
        return cli_fail(&format!("JSON parse error, file untouched: {e}"));
    }
    if enc == Enc::Latin1 && result.chars().any(|c| (c as u32) > 0xFF) {
        return cli_fail(&format!("{file}: cannot encode as latin-1 text; file untouched"));
    }
    if parsed.has("dry-run") {
        print!("{}", unified_diff(&file, &text, &result, false));
        let _ = std::io::stdout().flush();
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

pub(crate) fn cmd_grep(args: &[String]) -> i32 {
    let parsed = match parse_cli(args, &["max", "glob"], &["ignore-case", "full"], 1, usize::MAX) {
        Ok(p) => p,
        Err(e) => return cli_fail(&e),
    };
    if parsed.pos.len() < 2 {
        return cli_fail("grep needs PATTERN FILE...");
    }
    let pattern = parsed.pos[0].clone();
    let files: Vec<String> = parsed.pos[1..].to_vec();
    let max = match parse_i64_flag(&parsed, "max") {
        Ok(v) => v.unwrap_or(200).max(0) as usize,
        Err(c) => return c,
    };
    match core_grep(&pattern, &files, parsed.has("ignore-case"), max, parsed.has("full"), parsed.get("glob")) {
        Ok((out, count, skipped, truncated)) => {
            if !out.is_empty() {
                println!("{out}");
            }
            for p in &skipped {
                eprintln!("{}: skipped binary {p}", crate::prog());
            }
            if truncated {
                eprintln!("# grep capped at {max} matches (use --max=0 for all matches)");
            }
            if count > 0 { 0 } else { 1 }
        }
        Err(e) => cli_fail(&e),
    }
}

