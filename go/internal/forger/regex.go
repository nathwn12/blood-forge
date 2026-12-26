package forger

import (
	"bytes"
	"fmt"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"unicode/utf8"
)

// ---- Core regex (v6) ----

type replToken struct {
	kind  string // "lit", "group", "name"
	lit   string
	group int
	name  string
}

// regexUnsupportedConstruct names the first RE2-unsupported construct in
// pattern (outside character classes), or "" when none is found.
func regexUnsupportedConstruct(pattern string) string {
	inClass := false
	for i := 0; i < len(pattern); i++ {
		c := pattern[i]
		if c == '\\' && i+1 < len(pattern) {
			n := pattern[i+1]
			if !inClass && n >= '1' && n <= '9' {
				return fmt.Sprintf("backreference \\%c", n)
			}
			if !inClass && n == 'k' {
				return "backreference \\k"
			}
			i++
			continue
		}
		if c == '[' {
			inClass = true
		} else if c == ']' {
			inClass = false
		}
	}
	for _, tok := range []string{"(?<=", "(?<!", "(?=", "(?!", "(?>", "(?P="} {
		if strings.Contains(pattern, tok) {
			if tok == "(?P=" {
				return "backreference (?P=name)"
			}
			return tok
		}
	}
	return ""
}

// compileRegexRE compiles pattern for RE2, refusing unsupported constructs
// with an "unsupported regex construct: NAME" error.
var regexCacheMu sync.Mutex
var regexCache = map[string]*regexp.Regexp{}

// compileRegexCached compiles with a small bounded cache; patterns repeat
// across batch/serve ops and RE2 compilation dominates tiny regex ops.
func compileRegexCached(pattern string) (*regexp.Regexp, error) {
	regexCacheMu.Lock()
	defer regexCacheMu.Unlock()
	if rx, ok := regexCache[pattern]; ok {
		return rx, nil
	}
	rx, err := regexp.Compile(pattern)
	if err != nil {
		return nil, err
	}
	if len(regexCache) >= 128 {
		regexCache = map[string]*regexp.Regexp{}
	}
	regexCache[pattern] = rx
	return rx, nil
}

func compileRegexRE(pattern string) (*regexp.Regexp, *xerr) {
	if name := regexUnsupportedConstruct(pattern); name != "" {
		return nil, opErr("unsupported regex construct: " + name)
	}
	rx, err := compileRegexCached(pattern)
	if err != nil {
		msg := strings.TrimPrefix(err.Error(), "error parsing regexp: ")
		return nil, opErr("unsupported regex construct: " + msg)
	}
	return rx, nil
}

// parseReplTokens validates a replacement string against rx and splits it
// into literal/group tokens. Supported: \\, \1..\9, \g<name>, \g<N>.
func parseReplTokens(repl string, rx *regexp.Regexp) ([]replToken, *xerr) {
	var tokens []replToken
	var lit strings.Builder
	flush := func() {
		if lit.Len() > 0 {
			tokens = append(tokens, replToken{kind: "lit", lit: lit.String()})
			lit.Reset()
		}
	}
	names := rx.SubexpNames()
	ngroups := rx.NumSubexp()
	i := 0
	for i < len(repl) {
		c := repl[i]
		if c != '\\' {
			lit.WriteByte(c)
			i++
			continue
		}
		if i+1 >= len(repl) {
			return nil, opErr("unsupported regex construct: trailing backslash")
		}
		nxt := repl[i+1]
		switch {
		case nxt == '\\':
			lit.WriteByte('\\')
			i += 2
		case nxt >= '1' && nxt <= '9':
			g := int(nxt - '0')
			if g > ngroups {
				return nil, opErr(fmt.Sprintf("unsupported regex construct: \\%d", g))
			}
			flush()
			tokens = append(tokens, replToken{kind: "group", group: g})
			i += 2
		case nxt == 'g':
			if i+2 >= len(repl) || repl[i+2] != '<' {
				return nil, opErr("unsupported regex construct: \\g")
			}
			j := strings.IndexByte(repl[i+3:], '>')
			if j < 0 {
				return nil, opErr("unsupported regex construct: \\g<")
			}
			name := repl[i+3 : i+3+j]
			isDigits := len(name) > 0
			for k := 0; k < len(name); k++ {
				if name[k] < '0' || name[k] > '9' {
					isDigits = false
					break
				}
			}
			if isDigits {
				g, _ := strconv.Atoi(name)
				if g > ngroups {
					return nil, opErr(fmt.Sprintf("unsupported regex construct: \\g<%s>", name))
				}
				flush()
				tokens = append(tokens, replToken{kind: "group", group: g})
			} else {
				found := false
				for _, nm := range names {
					if nm == name && name != "" {
						found = true
						break
					}
				}
				if !found {
					return nil, opErr(fmt.Sprintf("unsupported regex construct: \\g<%s>", name))
				}
				flush()
				tokens = append(tokens, replToken{kind: "name", name: name})
			}
			i = i + 3 + j + 1
		default:
			return nil, opErr(fmt.Sprintf("unsupported regex construct: \\%c", nxt))
		}
	}
	flush()
	return tokens, nil
}

// applyRegex mirrors the Python apply_regex: count guard over matches,
// REPL group refs expanded from each match.
func applyRegex(text, pattern, repl, kind string, n int64, nl string) (string, int, *xerr) {
	if pattern == "" {
		return "", 0, opErr("regex: pattern must not be empty")
	}
	pat := toNL(pattern, nl)
	replT := toNL(repl, nl)
	rx, cerr := compileRegexRE(pat)
	if cerr != nil {
		return "", 0, cerr
	}
	tokens, terr := parseReplTokens(replT, rx)
	if terr != nil {
		return "", 0, terr
	}
	matches := rx.FindAllStringSubmatchIndex(text, -1)
	found := len(matches)
	if !countOk(found, kind, n) {
		want := ""
		switch kind {
		case "any":
			want = "any"
		case "min":
			want = fmt.Sprintf(">=%d", n)
		default:
			want = strconv.FormatInt(n, 10)
		}
		return "", found, opErr(fmt.Sprintf("count guard failed (expected %s, found %d)", want, found))
	}
	nameIdx := map[string]int{}
	for gi, nm := range rx.SubexpNames() {
		if nm != "" {
			if _, ok := nameIdx[nm]; !ok {
				nameIdx[nm] = gi
			}
		}
	}
	var sb strings.Builder
	last := 0
	for _, m := range matches {
		sb.WriteString(text[last:m[0]])
		for _, tok := range tokens {
			switch tok.kind {
			case "lit":
				sb.WriteString(tok.lit)
			case "group":
				if m[2*tok.group] >= 0 {
					sb.WriteString(text[m[2*tok.group]:m[2*tok.group+1]])
				}
			case "name":
				gi := nameIdx[tok.name]
				if m[2*gi] >= 0 {
					sb.WriteString(text[m[2*gi]:m[2*gi+1]])
				}
			}
		}
		last = m[1]
	}
	sb.WriteString(text[last:])
	return sb.String(), found, nil
}

func grepCompileError(pattern string, err error) *xerr {
	inClass := false
	for i := 0; i < len(pattern); i++ {
		c := pattern[i]
		if c == '\\' && i+1 < len(pattern) {
			n := pattern[i+1]
			if !inClass && n >= '1' && n <= '9' {
				return &xerr{Class: "error", Msg: fmt.Sprintf("unsupported regexp construct: backreference \\%c", n)}
			}
			if !inClass && n == 'k' {
				return &xerr{Class: "error", Msg: "unsupported regexp construct: backreference \\k"}
			}
			i++
			continue
		}
		if c == '[' {
			inClass = true
		} else if c == ']' {
			inClass = false
		}
	}
	for _, tok := range []string{"(?=", "(?!", "(?<=", "(?<!", "(?>"} {
		if strings.Contains(pattern, tok) {
			return &xerr{Class: "error", Msg: fmt.Sprintf("unsupported regexp construct: %s", tok)}
		}
	}
	msg := strings.TrimPrefix(err.Error(), "error parsing regexp: ")
	return &xerr{Class: "error", Msg: msg}
}

func fastGrepLiteral(body []byte, pattern, path string, maxMatches int64, full bool, outLines *[]string, capped *bool) {
	needle := []byte(pattern)
	cur := &nlCursor{body: body}
	pos := 0
	for pos < len(body) {
		idx := bytes.Index(body[pos:], needle)
		if idx < 0 {
			break
		}
		hit := pos + idx
		lineNo, ls, ce, ns := cur.advance(hit)
		if maxMatches > 0 && int64(len(*outLines)) >= maxMatches {
			*capped = true
			return
		}
		content := string(body[ls:ce])
		if !full {
			content = elideLine(content)
		}
		*outLines = append(*outLines, fmt.Sprintf("%s:%d:%s", path, lineNo, content))
		pos = ns
	}
}

func fastGrepRegexPrefix(body, prefix []byte, rx *regexp.Regexp, path string, maxMatches int64, full bool, outLines *[]string, capped *bool) {
	cur := &nlCursor{body: body}
	pos := 0
	for pos < len(body) {
		idx := bytes.Index(body[pos:], prefix)
		if idx < 0 {
			break
		}
		hit := pos + idx
		lineNo, ls, ce, ns := cur.advance(hit)
		if rx.Match(body[ls:ce]) {
			if maxMatches > 0 && int64(len(*outLines)) >= maxMatches {
				*capped = true
				return
			}
			content := string(body[ls:ce])
			if !full {
				content = elideLine(content)
			}
			*outLines = append(*outLines, fmt.Sprintf("%s:%d:%s", path, lineNo, content))
		}
		pos = ns
	}
}

func coreGrep(pattern string, files []string, ignoreCase bool, maxMatches int64, full bool, globPat string) (string, int, []string, bool, *xerr) {
	pat := pattern
	if ignoreCase {
		pat = "(?i)" + pat
	}
	literal := !ignoreCase && !strings.ContainsAny(pattern, "\\.+*?()|[]{}^$")
	var rx *regexp.Regexp
	if !literal {
		var err error
		rx, err = compileRegexCached(pat)
		if err != nil {
			return "", 0, nil, false, grepCompileError(pattern, err)
		}
	}
	files = expandGrepPaths(files, globPat)
	var outLines []string
	var skipped []string
	capped := false
	for _, path := range files {
		raw, rerr := os.ReadFile(path)
		if rerr != nil {
			continue
		}
		enc := sniffEnc(raw)
		if !capped && enc == encUTF8 {
			body := bytes.TrimPrefix(raw, bomBytes)
			lim := 8192
			if len(raw) < lim {
				lim = len(raw)
			}
			validOK := !bytes.HasPrefix(raw, bomBytes)
			if !validOK {
				validOK = utf8.Valid(body)
			}
			if validOK && !hasNUL(raw[:lim]) && !hasExoticBreaks(body) {
				if literal && !strings.ContainsAny(pattern, "\n\r") {
					fastGrepLiteral(body, pattern, path, maxMatches, full, &outLines, &capped)
					continue
				}
				if !literal && !ignoreCase {
					if prefix, _ := rx.LiteralPrefix(); len(prefix) > 0 && !strings.ContainsAny(prefix, "\n\r") {
						fastGrepRegexPrefix(body, []byte(prefix), rx, path, maxMatches, full, &outLines, &capped)
						continue
					}
				}
			}
		}
		text, ok := tryDecodeRaw(raw, enc)
		if !ok {
			skipped = append(skipped, path)
			continue
		}
		if enc == encUTF16LE || enc == encUTF16BE {
			if strings.ContainsRune(text, '\x00') {
				skipped = append(skipped, path)
				continue
			}
		} else {
			lim := 8192
			if len(raw) < lim {
				lim = len(raw)
			}
			if hasNUL(raw[:lim]) {
				skipped = append(skipped, path)
				continue
			}
		}
		ls := splitlinesPy(text)
		for i, line := range ls {
			if literal {
				if !strings.Contains(line, pattern) {
					continue
				}
			} else if !rx.MatchString(line) {
				continue
			}
			if maxMatches > 0 && int64(len(outLines)) >= maxMatches {
				capped = true
				continue
			}
			content := line
			if !full {
				content = elideLine(line)
			}
			outLines = append(outLines, fmt.Sprintf("%s:%d:%s", path, i+1, content))
		}
	}
	return strings.Join(outLines, "\n"), len(outLines), skipped, capped, nil
}
