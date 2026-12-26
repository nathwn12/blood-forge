package forger

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
)

func writeAtomic(path, text string, backup, sync bool) *xerr {
	return writeAtomicEnc(path, text, backup, sync, encUTF8)
}

func writeAtomicEnc(path, text string, backup, sync bool, enc fileEnc, origRawOpt ...[]byte) *xerr {
	var origRaw []byte
	if len(origRawOpt) > 0 {
		origRaw = origRawOpt[0]
	}
	body := text
	if strings.HasPrefix(body, "\ufeff") {
		body = body[len("\ufeff"):]
	}
	data, encOK := tryEncodeText(body, enc)
	if !encOK {
		return opErr(fmt.Sprintf("%s: cannot encode as latin-1 text", path))
	}
	abs, err := filepath.Abs(path)
	if err != nil {
		return osify(path, err)
	}
	writePath := path
	if lst, lerr := os.Lstat(abs); lerr == nil && lst.Mode()&os.ModeSymlink != 0 {
		resolved, rerr := filepath.EvalSymlinks(abs)
		if rerr != nil {
			return opErr(fmt.Sprintf("%s: dangling symlink", path))
		}
		if !filepath.IsAbs(resolved) {
			resolved, _ = filepath.Abs(resolved)
		}
		writePath = resolved
	} else if lerr != nil && !errors.Is(lerr, fs.ErrNotExist) {
		return osify(path, lerr)
	}
	targetAbs := writePath
	if writePath == path {
		targetAbs = abs
	} else if !filepath.IsAbs(targetAbs) {
		targetAbs, _ = filepath.Abs(targetAbs)
	}
	dir := filepath.Dir(targetAbs)
	if _, serr := os.Stat(dir); serr != nil {
		if err := os.MkdirAll(dir, 0777); err != nil {
			return osify(path, err)
		}
	}
	if backup {
		if origRaw != nil {
			if werr := os.WriteFile(writePath+".pre-edit.bak", origRaw, 0666); werr != nil {
				return osify(writePath+".pre-edit.bak", werr)
			}
		} else if _, serr := os.Stat(writePath); serr == nil {
			orig, rerr := os.ReadFile(writePath)
			if rerr != nil {
				return osify(path, rerr)
			}
			if werr := os.WriteFile(writePath+".pre-edit.bak", orig, 0666); werr != nil {
				return osify(writePath+".pre-edit.bak", werr)
			}
		}
	}
	if nlink, ok := fileLinkCount(writePath); ok && nlink > 1 {
		fh, oerr := os.OpenFile(writePath, os.O_WRONLY|os.O_TRUNC, 0666)
		if oerr != nil {
			return osify(path, oerr)
		}
		if _, werr := fh.Write(data); werr != nil {
			fh.Close()
			return osify(path, werr)
		}
		if sync {
			if serr2 := fh.Sync(); serr2 != nil {
				fh.Close()
				return osify(path, serr2)
			}
		}
		if cerr := fh.Close(); cerr != nil {
			return osify(path, cerr)
		}
		return nil
	}
	tmp, err := os.CreateTemp(dir, ".edit-*.tmp")
	if err != nil {
		return osify(path, err)
	}
	tmpName := tmp.Name()
	committed := false
	defer func() {
		if !committed {
			tmp.Close()
			os.Remove(tmpName)
		}
	}()
	if _, err := tmp.Write(data); err != nil {
		return osify(path, err)
	}
	if sync {
		if err := tmp.Sync(); err != nil {
			return osify(path, err)
		}
	}
	if err := tmp.Close(); err != nil {
		return osify(path, err)
	}
	if err := os.Rename(tmpName, writePath); err != nil {
		return osify(path, err)
	}
	committed = true
	return nil
}

// ---- Core replace / json-set ----

func applyReplace(text, old, new, kind string, n int64, nl string) (string, int, *xerr) {
	oldN := toNL(old, nl)
	newN := toNL(new, nl)
	found := strings.Count(text, oldN)
	if !countOk(found, kind, n) {
		return "", found, valErr(fmt.Sprintf("expected %s, found %d", specRepr(kind, n), found))
	}
	return strings.ReplaceAll(text, oldN, newN), found, nil
}

func isAutoInt(s string) bool {
	if s == "" {
		return false
	}
	i := 0
	if s[0] == '+' || s[0] == '-' {
		i = 1
		if len(s) == 1 {
			return false
		}
	}
	for ; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	return true
}

func isAutoFloat(s string) bool {
	low := strings.ToLower(s)
	if !strings.Contains(s, ".") && !strings.Contains(low, "e") {
		return false
	}
	i := 0
	if i < len(s) && (s[i] == '+' || s[i] == '-') {
		i++
	}
	intDigits := 0
	for i < len(s) && s[i] >= '0' && s[i] <= '9' {
		i++
		intDigits++
	}
	hasDot := false
	fracDigits := 0
	if i < len(s) && s[i] == '.' {
		hasDot = true
		i++
		for i < len(s) && s[i] >= '0' && s[i] <= '9' {
			i++
			fracDigits++
		}
	}
	if hasDot {
		if intDigits == 0 && fracDigits == 0 {
			return false
		}
	} else if intDigits == 0 {
		return false
	}
	if i < len(s) && (s[i] == 'e' || s[i] == 'E') {
		i++
		if i < len(s) && (s[i] == '+' || s[i] == '-') {
			i++
		}
		expDigits := 0
		for i < len(s) && s[i] >= '0' && s[i] <= '9' {
			i++
			expDigits++
		}
		if expDigits == 0 {
			return false
		}
	}
	return i == len(s)
}

// parseValuePy mirrors incumbent parse_value.
func parseValuePy(v interface{}, typeV interface{}) (interface{}, *xerr) {
	typeName, _ := typeV.(string)
	if s, isStr := v.(string); isStr {
		if typeName == "str" {
			return s, nil
		}
		low := strings.ToLower(s)
		if typeName == "bool" {
			if low == "true" || low == "1" {
				return true, nil
			}
			if low == "false" || low == "0" {
				return false, nil
			}
			return nil, opErr(fmt.Sprintf("invalid bool value %s", pyReprStr(s)))
		}
		if typeName == "int" {
			cs, ok := pyParseInt(s)
			if !ok {
				return nil, valErr(intLitMsg(s))
			}
			return JNum(cs), nil
		}
		if typeName == "float" {
			f, ok := pyParseFloat(s)
			if !ok {
				return nil, valErr(floatConvMsg(s))
			}
			return JNum(pyReprFloat(f)), nil
		}
		if low == "true" {
			return true, nil
		}
		if low == "false" {
			return false, nil
		}
		if low == "null" {
			return nil, nil
		}
		if isAutoInt(s) {
			cs, ok := pyParseInt(s)
			if !ok {
				return nil, valErr(intLitMsg(s))
			}
			return JNum(cs), nil
		}
		if isAutoFloat(s) {
			f, ok := pyParseFloat(s)
			if !ok {
				return nil, valErr(floatConvMsg(s))
			}
			return JNum(pyReprFloat(f)), nil
		}
		return s, nil
	}
	if typeName == "str" {
		if b, ok := v.(bool); ok {
			if b {
				return "true", nil
			}
			return "false", nil
		}
		if v == nil {
			return "null", nil
		}
		return pyStr(v), nil
	}
	if typeName == "int" {
		n, err := pyIntValue(v)
		if err != nil {
			return nil, err
		}
		return JNum(strconv.FormatInt(n, 10)), nil
	}
	if typeName == "float" {
		f, err := pyFloatValue(v)
		if err != nil {
			return nil, err
		}
		return JNum(pyReprFloat(f)), nil
	}
	if typeName == "bool" {
		return pyTruthy(v), nil
	}
	return v, nil
}

func encCompactStrict(v interface{}) string {
	switch t := v.(type) {
	case nil:
		return "null"
	case bool:
		if t {
			return "true"
		}
		return "false"
	case string:
		return pyEncStr(t)
	case JNum:
		return string(t)
	case JArr:
		parts := make([]string, len(t))
		for i, el := range t {
			parts[i] = encCompactStrict(el)
		}
		return "[" + strings.Join(parts, ",") + "]"
	case *JObj:
		parts := make([]string, len(t.M))
		for i, m := range t.M {
			parts[i] = pyEncStr(m.K) + ":" + encCompactStrict(m.V)
		}
		return "{" + strings.Join(parts, ",") + "}"
	}
	return "null"
}

func jsonSkipWS(s string, pos int) int {
	for pos < len(s) {
		switch s[pos] {
		case ' ', '\t', '\n', '\r':
			pos++
		default:
			return pos
		}
	}
	return pos
}

func scanJSONStringEnd(s string, pos int) (int, bool) {
	pos++
	for pos < len(s) {
		c := s[pos]
		if c == '\\' {
			pos += 2
			continue
		}
		if c == '"' {
			return pos + 1, true
		}
		pos++
	}
	return 0, false
}

func scanJSONValueEnd(s string, pos int) (int, bool) {
	pos = jsonSkipWS(s, pos)
	if pos >= len(s) {
		return 0, false
	}
	c := s[pos]
	switch {
	case c == '"':
		return scanJSONStringEnd(s, pos)
	case c == '{' || c == '[':
		depth := 0
		for pos < len(s) {
			ch := s[pos]
			if ch == '"' {
				end, ok := scanJSONStringEnd(s, pos)
				if !ok {
					return 0, false
				}
				pos = end
				continue
			}
			if ch == '{' || ch == '[' {
				depth++
			}
			if ch == '}' || ch == ']' {
				depth--
				pos++
				if depth == 0 {
					return pos, true
				}
				continue
			}
			pos++
		}
		return 0, false
	default:
		start := pos
		for pos < len(s) {
			ch := s[pos]
			if ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r' || ch == ',' || ch == '}' || ch == ']' {
				break
			}
			pos++
		}
		if pos == start {
			return 0, false
		}
		return pos, true
	}
}

func findJSONValueSpan(s string, keys []string) (int, int, bool) {
	pos := jsonSkipWS(s, 0)
	for segIdx, key := range keys {
		pos = jsonSkipWS(s, pos)
		if pos >= len(s) || s[pos] != '{' {
			return 0, 0, false
		}
		pos++
		pos = jsonSkipWS(s, pos)
		if pos < len(s) && s[pos] == '}' {
			return 0, 0, false
		}
		foundStart, foundEnd := -1, -1
		for {
			pos = jsonSkipWS(s, pos)
			if pos >= len(s) || s[pos] != '"' {
				return 0, 0, false
			}
			p := &jParser{s: s, pos: pos}
			kv, xerr := p.parseString()
			if xerr != nil {
				return 0, 0, false
			}
			keyStr := kv.(string)
			pos = p.pos
			pos = jsonSkipWS(s, pos)
			if pos >= len(s) || s[pos] != ':' {
				return 0, 0, false
			}
			pos++
			pos = jsonSkipWS(s, pos)
			vStart := pos
			vEnd, ok := scanJSONValueEnd(s, vStart)
			if !ok {
				return 0, 0, false
			}
			if keyStr == key {
				foundStart, foundEnd = vStart, vEnd
			}
			pos = jsonSkipWS(s, vEnd)
			if pos < len(s) && s[pos] == ',' {
				pos++
				continue
			}
			if pos < len(s) && s[pos] == '}' {
				pos++
				break
			}
			return 0, 0, false
		}
		if foundStart < 0 {
			return 0, 0, false
		}
		if segIdx == len(keys)-1 {
			return foundStart, foundEnd, true
		}
		pos = foundStart
	}
	return 0, 0, false
}

func applyJSONSet(text string, keyV, valueV, typeV interface{}) (string, *xerr) {
	nl := dominantNL(text)
	objV, jerr := parseJSONDoc(text)
	if jerr != nil {
		stripped := stripJSONC(text)
		objV2, jerr2 := parseJSONDoc(stripped)
		if jerr2 != nil {
			return "", jerr
		}
		obj2, ok2 := objV2.(*JObj)
		if !ok2 {
			return "", valErr("top level is not a JSON object")
		}
		parsed2, verr2 := parseValuePy(valueV, typeV)
		if verr2 != nil {
			return "", verr2
		}
		keys2 := strings.Split(pyStr(keyV), ".")
		if !jsonKeyExists(obj2, keys2) {
			return "", opErr(fmt.Sprintf("cannot create key %s in JSONC file (comments would be lost)", pyReprStr(pyStr(keyV))))
		}
		if start, end, found := findJSONCValueSpan(text, keys2); found {
			return text[:start] + encCompactStrict(parsed2) + text[end:], nil
		}
		return "", opErr(fmt.Sprintf("cannot locate key %s in JSONC file", pyReprStr(pyStr(keyV))))
	}
	obj, ok := objV.(*JObj)
	if !ok {
		return "", valErr("top level is not a JSON object")
	}
	parsed, verr := parseValuePy(valueV, typeV)
	if verr != nil {
		return "", verr
	}
	keys := strings.Split(pyStr(keyV), ".")
	exists := jsonKeyExists(obj, keys)
	if exists {
		if start, end, found := findJSONValueSpan(text, keys); found {
			return text[:start] + encCompactStrict(parsed) + text[end:], nil
		}
	}
	cur := obj
	for _, k := range keys[:len(keys)-1] {
		var nxt *JObj
		if nv, exists2 := cur.Get(k); exists2 {
			if no, ok2 := nv.(*JObj); ok2 {
				nxt = no
			}
		}
		if nxt == nil {
			nxt = &JObj{}
			cur.Set(k, nxt)
		}
		cur = nxt
	}
	cur.Set(keys[len(keys)-1], parsed)
	out := dumpsIndent2(obj) + "\n"
	return toNL(out, nl), nil
}

// ---- TOML / ENV surgical set ----

type textLine struct {
	start   int
	content string
	term    string
}

func splitTextLines(text string) []textLine {
	if text == "" {
		return nil
	}
	var lines []textLine
	i := 0
	for i < len(text) {
		j := strings.IndexByte(text[i:], '\n')
		if j < 0 {
			lines = append(lines, textLine{i, text[i:], ""})
			break
		}
		end := i + j
		contentEnd := end
		term := "\n"
		if contentEnd > i && text[contentEnd-1] == '\r' {
			contentEnd--
			term = "\r\n"
		}
		lines = append(lines, textLine{i, text[i:contentEnd], term})
		i = end + 1
	}
	return lines
}

func equalSegs(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func isBareKeyChar(c byte) bool {
	return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-'
}

func isBareSafeKey(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		if !isBareKeyChar(s[i]) {
			return false
		}
	}
	return true
}

func tomlBasicQuote(s string) string {
	var sb strings.Builder
	sb.WriteByte('"')
	for _, r := range s {
		switch r {
		case '"':
			sb.WriteString(`\"`)
		case '\\':
			sb.WriteString(`\\`)
		case '\n':
			sb.WriteString(`\n`)
		case '\r':
			sb.WriteString(`\r`)
		case '\t':
			sb.WriteString(`\t`)
		case '\b':
			sb.WriteString(`\b`)
		case '\f':
			sb.WriteString(`\f`)
		default:
			if r < 0x20 || r == 0x7f {
				fmt.Fprintf(&sb, `\u%04X`, r)
			} else {
				sb.WriteRune(r)
			}
		}
	}
	sb.WriteByte('"')
	return sb.String()
}

func tomlQuoteSeg(s string) string {
	if isBareSafeKey(s) {
		return s
	}
	return tomlBasicQuote(s)
}

func parseTOMLDottedKey(s string) ([]string, bool) {
	var segs []string
	i := 0
	skipWS := func() {
		for i < len(s) && (s[i] == ' ' || s[i] == '\t') {
			i++
		}
	}
	for {
		skipWS()
		if i >= len(s) {
			return nil, false
		}
		var seg string
		c := s[i]
		if c == '"' {
			i++
			var sb strings.Builder
			closed := false
			for i < len(s) {
				ch := s[i]
				if ch == '\\' && i+1 < len(s) {
					e := s[i+1]
					switch e {
					case '"':
						sb.WriteByte('"')
					case '\\':
						sb.WriteByte('\\')
					case 'n':
						sb.WriteByte('\n')
					case 'r':
						sb.WriteByte('\r')
					case 't':
						sb.WriteByte('\t')
					case 'b':
						sb.WriteByte('\b')
					case 'f':
						sb.WriteByte('\f')
					case 'u':
						if i+5 < len(s) {
							if v, err := strconv.ParseInt(s[i+2:i+6], 16, 32); err == nil {
								sb.WriteRune(rune(v))
								i += 4
							} else {
								sb.WriteByte(e)
							}
						} else {
							sb.WriteByte(e)
						}
					case 'U':
						if i+9 < len(s) {
							if v, err := strconv.ParseInt(s[i+2:i+10], 16, 32); err == nil {
								sb.WriteRune(rune(v))
								i += 8
							} else {
								sb.WriteByte(e)
							}
						} else {
							sb.WriteByte(e)
						}
					default:
						sb.WriteByte(e)
					}
					i += 2
					continue
				}
				if ch == '"' {
					closed = true
					i++
					break
				}
				sb.WriteByte(ch)
				i++
			}
			if !closed {
				return nil, false
			}
			seg = sb.String()
		} else if c == '\'' {
			j := strings.IndexByte(s[i+1:], '\'')
			if j < 0 {
				return nil, false
			}
			seg = s[i+1 : i+1+j]
			i = i + 1 + j + 1
		} else {
			start := i
			for i < len(s) && s[i] != '.' {
				if s[i] == '#' || s[i] == '=' || s[i] == '[' || s[i] == ']' {
					return nil, false
				}
				i++
			}
			seg = strings.TrimSpace(s[start:i])
			if seg == "" || strings.ContainsAny(seg, "\"'") {
				return nil, false
			}
		}
		segs = append(segs, seg)
		skipWS()
		if i >= len(s) {
			break
		}
		if s[i] != '.' {
			return nil, false
		}
		i++
	}
	if len(segs) == 0 {
		return nil, false
	}
	return segs, true
}

func tomlSerialize(v interface{}) (string, *xerr) {
	switch t := v.(type) {
	case nil:
		return "", opErr("toml-set: null value is not supported")
	case bool:
		if t {
			return "true", nil
		}
		return "false", nil
	case string:
		return tomlBasicQuote(t), nil
	case JNum:
		s := string(t)
		switch s {
		case "NaN":
			return "nan", nil
		case "Infinity":
			return "inf", nil
		case "-Infinity":
			return "-inf", nil
		}
		return s, nil
	case JArr:
		parts := make([]string, len(t))
		for i, el := range t {
			sv, serr := tomlSerialize(el)
			if serr != nil {
				return "", serr
			}
			parts[i] = sv
		}
		return "[" + strings.Join(parts, ", ") + "]", nil
	case *JObj:
		parts := make([]string, len(t.M))
		for i, m := range t.M {
			sv, serr := tomlSerialize(m.V)
			if serr != nil {
				return "", serr
			}
			parts[i] = tomlQuoteSeg(m.K) + " = " + sv
		}
		return "{" + strings.Join(parts, ", ") + "}", nil
	}
	return tomlBasicQuote(pyStr(v)), nil
}

func parseTOMLHeader(content string) ([]string, bool, bool) {
	t := strings.TrimLeft(content, " \t")
	if !strings.HasPrefix(t, "[") {
		return nil, false, false
	}
	isArray := strings.HasPrefix(t, "[[")
	innerStart := 1
	if isArray {
		innerStart = 2
	}
	inBasic := false
	inLiteral := false
	for i := innerStart; i < len(t); i++ {
		c := t[i]
		if inBasic {
			if c == '\\' {
				i++
				continue
			}
			if c == '"' {
				inBasic = false
			}
			continue
		}
		if inLiteral {
			if c == '\'' {
				inLiteral = false
			}
			continue
		}
		if c == '"' {
			inBasic = true
			continue
		}
		if c == '\'' {
			inLiteral = true
			continue
		}
		if c == '#' {
			return nil, false, false
		}
		if isArray {
			if c == ']' && i+1 < len(t) && t[i+1] == ']' {
				inner := t[innerStart:i]
				rest := strings.TrimSpace(t[i+2:])
				if rest != "" && !strings.HasPrefix(rest, "#") {
					return nil, false, false
				}
				segs, ok := parseTOMLDottedKey(inner)
				if !ok {
					return nil, false, false
				}
				return segs, true, true
			}
		} else if c == ']' {
			inner := t[innerStart:i]
			rest := strings.TrimSpace(t[i+1:])
			if rest != "" && !strings.HasPrefix(rest, "#") {
				return nil, false, false
			}
			segs, ok := parseTOMLDottedKey(inner)
			if !ok {
				return nil, false, false
			}
			return segs, false, true
		}
	}
	return nil, false, false
}

func tomlLineEq(content string) int {
	inBasic := false
	inLiteral := false
	for i := 0; i < len(content); i++ {
		c := content[i]
		if inBasic {
			if c == '\\' {
				i++
				continue
			}
			if c == '"' {
				inBasic = false
			}
			continue
		}
		if inLiteral {
			if c == '\'' {
				inLiteral = false
			}
			continue
		}
		if c == '"' {
			inBasic = true
			continue
		}
		if c == '\'' {
			inLiteral = true
			continue
		}
		if c == '#' {
			return -1
		}
		if c == '=' {
			return i
		}
	}
	return -1
}

func tomlValueSpan(text string, eqAbs int) (int, int, *xerr) {
	vStart := eqAbs + 1
	for vStart < len(text) && (text[vStart] == ' ' || text[vStart] == '\t') {
		vStart++
	}
	depth := 0
	inBasic := false
	inLiteral := false
	vEnd := vStart
	i := vStart
	for i < len(text) {
		c := text[i]
		if inBasic {
			if c == '\\' {
				i += 2
				if i > len(text) {
					i = len(text)
				}
				vEnd = i
				continue
			}
			if c == '"' {
				inBasic = false
			}
			i++
			vEnd = i
			continue
		}
		if inLiteral {
			if c == '\'' {
				inLiteral = false
			}
			i++
			vEnd = i
			continue
		}
		if c == '#' {
			if depth == 0 {
				break
			}
			for i < len(text) && text[i] != '\n' {
				i++
			}
			continue
		}
		if c == '"' {
			inBasic = true
			i++
			vEnd = i
			continue
		}
		if c == '\'' {
			inLiteral = true
			i++
			vEnd = i
			continue
		}
		if c == '[' || c == '{' {
			depth++
			i++
			vEnd = i
			continue
		}
		if c == ']' || c == '}' {
			depth--
			i++
			vEnd = i
			continue
		}
		if c == '\n' {
			if depth == 0 {
				break
			}
			i++
			continue
		}
		if c == ' ' || c == '\t' || c == '\r' {
			i++
			continue
		}
		i++
		vEnd = i
	}
	if depth > 0 || inBasic || inLiteral {
		return 0, 0, opErr("toml-set: unterminated value")
	}
	return vStart, vEnd, nil
}

type tomlSection struct {
	headerLine int
	startLine  int
	endLine    int
	segs       []string
	isArray    bool
	hasHeader  bool
}

func applyTOMLSet(text string, keyV, valueV, typeV interface{}) (string, *xerr) {
	keyStr := pyStr(keyV)
	keys, ok := parseTOMLDottedKey(keyStr)
	if !ok || len(keys) == 0 {
		return "", opErr(fmt.Sprintf("toml-set: invalid key %s", pyReprStr(keyStr)))
	}
	parsed, verr := parseValuePy(valueV, typeV)
	if verr != nil {
		return "", verr
	}
	serialized, serr := tomlSerialize(parsed)
	if serr != nil {
		return "", serr
	}
	fileNL := dominantNL(text)
	lines := splitTextLines(text)
	type hdr struct {
		line    int
		segs    []string
		isArray bool
	}
	var headers []hdr
	for idx, ln := range lines {
		if segs, isArr, isHdr := parseTOMLHeader(ln.content); isHdr {
			headers = append(headers, hdr{idx, segs, isArr})
		}
	}
	var sections []tomlSection
	firstHdr := len(lines)
	if len(headers) > 0 {
		firstHdr = headers[0].line
	}
	sections = append(sections, tomlSection{headerLine: -1, startLine: 0, endLine: firstHdr, segs: []string{}, isArray: false, hasHeader: false})
	for hi, h := range headers {
		end := len(lines)
		if hi+1 < len(headers) {
			end = headers[hi+1].line
		}
		sections = append(sections, tomlSection{headerLine: h.line, startLine: h.line + 1, endLine: end, segs: h.segs, isArray: h.isArray, hasHeader: true})
	}
	sectionSegs := keys[:len(keys)-1]
	finalKey := keys[len(keys)-1]
	findLine := func(sec tomlSection, want []string) (int, int, bool) {
		for li := sec.startLine; li < sec.endLine && li < len(lines); li++ {
			content := lines[li].content
			trimmed := strings.TrimSpace(content)
			if trimmed == "" || strings.HasPrefix(trimmed, "#") || strings.HasPrefix(trimmed, "[") {
				continue
			}
			eq := tomlLineEq(content)
			if eq < 0 {
				continue
			}
			keySegs, kok := parseTOMLDottedKey(content[:eq])
			if !kok {
				continue
			}
			if equalSegs(keySegs, want) {
				return li, eq, true
			}
		}
		return 0, 0, false
	}
	replaceAt := func(li, eqInContent int) (string, *xerr) {
		eqAbs := lines[li].start + eqInContent
		vStart, vEnd, verr2 := tomlValueSpan(text, eqAbs)
		if verr2 != nil {
			return "", verr2
		}
		return text[:vStart] + serialized + text[vEnd:], nil
	}
	var matched *tomlSection
	for i := range sections {
		sec := &sections[i]
		if len(sectionSegs) == 0 {
			if !sec.hasHeader {
				matched = sec
				break
			}
			continue
		}
		if sec.hasHeader && equalSegs(sec.segs, sectionSegs) {
			if sec.isArray {
				return "", opErr(fmt.Sprintf("toml-set: section %s is an array of tables (unsupported)", strings.Join(sectionSegs, ".")))
			}
			matched = sec
			break
		}
	}
	if matched != nil {
		if li, eq, found := findLine(*matched, []string{finalKey}); found {
			return replaceAt(li, eq)
		}
	}
	for _, sec := range sections {
		if len(sec.segs) > len(keys) {
			continue
		}
		if !equalSegs(keys[:len(sec.segs)], sec.segs) {
			continue
		}
		want := keys[len(sec.segs):]
		if len(want) == 0 {
			continue
		}
		if li, eq, found := findLine(sec, want); found {
			if sec.isArray {
				return "", opErr(fmt.Sprintf("toml-set: section %s is an array of tables (unsupported)", strings.Join(sec.segs, ".")))
			}
			return replaceAt(li, eq)
		}
	}
	keyLine := tomlQuoteSeg(finalKey) + " = " + serialized
	if matched != nil {
		insertPos := len(text)
		if matched.endLine < len(lines) {
			insertPos = lines[matched.endLine].start
		}
		if insertPos < len(text) {
			return text[:insertPos] + keyLine + fileNL + text[insertPos:], nil
		}
		if text != "" && !strings.HasSuffix(text, "\n") {
			return text + fileNL + keyLine + fileNL, nil
		}
		return text + keyLine + fileNL, nil
	}
	hdrParts := make([]string, len(sectionSegs))
	for i, sg := range sectionSegs {
		hdrParts[i] = tomlQuoteSeg(sg)
	}
	res := text
	if res != "" && !strings.HasSuffix(res, "\n") {
		res += fileNL
	}
	res += "[" + strings.Join(hdrParts, ".") + "]" + fileNL + keyLine + fileNL
	return res, nil
}

func envScalarString(v interface{}) string {
	switch t := v.(type) {
	case nil:
		return "null"
	case bool:
		if t {
			return "true"
		}
		return "false"
	case string:
		return t
	case JNum:
		return string(t)
	default:
		return encCompactStrict(v)
	}
}

func envSerializeValue(s string) string {
	if !strings.ContainsAny(s, " \t#\"'") {
		return s
	}
	esc := strings.ReplaceAll(s, "\\", "\\\\")
	esc = strings.ReplaceAll(esc, "\"", "\\\"")
	return "\"" + esc + "\""
}

func applyEnvSet(text string, keyV, valueV, typeV interface{}) (string, *xerr) {
	key := pyStr(keyV)
	valid := len(key) > 0
	if valid {
		for i := 0; i < len(key); i++ {
			c := key[i]
			okc := (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '_'
			if i > 0 {
				okc = okc || (c >= '0' && c <= '9')
			}
			if !okc {
				valid = false
				break
			}
		}
	}
	if !valid {
		return "", opErr(fmt.Sprintf("env-set: invalid variable name %s", pyReprStr(key)))
	}
	var sval string
	typeName, _ := typeV.(string)
	if s, isStr := valueV.(string); isStr && (typeName == "" || typeName == "auto" || typeName == "str") {
		sval = s
	} else {
		parsed, verr := parseValuePy(valueV, typeV)
		if verr != nil {
			return "", verr
		}
		sval = envScalarString(parsed)
	}
	if strings.ContainsAny(sval, "\n\r") {
		return "", opErr("env-set: value contains a newline")
	}
	serialized := envSerializeValue(sval)
	fileNL := dominantNL(text)
	lines := splitTextLines(text)
	for _, ln := range lines {
		content := ln.content
		pos := 0
		if strings.HasPrefix(content, "export ") {
			pos = len("export")
			for pos < len(content) && content[pos] == ' ' {
				pos++
			}
		}
		if !strings.HasPrefix(content[pos:], key) {
			continue
		}
		j := pos + len(key)
		for j < len(content) && content[j] == ' ' {
			j++
		}
		if j >= len(content) || content[j] != '=' {
			continue
		}
		eq := j
		insertPos := eq + 1
		for insertPos < len(content) && (content[insertPos] == ' ' || content[insertPos] == '\t') {
			insertPos++
		}
		valueEnd := insertPos
		if insertPos < len(content) && content[insertPos] == '"' {
			i := insertPos + 1
			valueEnd = len(content)
			for i < len(content) {
				if content[i] == '\\' {
					i += 2
					continue
				}
				if content[i] == '"' {
					valueEnd = i + 1
					break
				}
				i++
			}
		} else if insertPos < len(content) && content[insertPos] == '\'' {
			idx := strings.IndexByte(content[insertPos+1:], '\'')
			if idx < 0 {
				valueEnd = len(content)
			} else {
				valueEnd = insertPos + 1 + idx + 1
			}
		} else {
			i := insertPos
			valueEnd = insertPos
			for i < len(content) {
				c := content[i]
				if c == '#' && i > insertPos && (content[i-1] == ' ' || content[i-1] == '\t') {
					break
				}
				if c == ' ' || c == '\t' {
					i++
					continue
				}
				i++
				valueEnd = i
			}
		}
		newContent := content[:insertPos] + serialized + content[valueEnd:]
		return text[:ln.start] + newContent + text[ln.start+len(content):], nil
	}
	res := text
	if res != "" && !strings.HasSuffix(res, "\n") {
		res += fileNL
	}
	res += key + "=" + serialized + fileNL
	return res, nil
}

func doDeletePath(path string, backup bool) *xerr {
	lst, err := os.Lstat(path)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return fileNotFoundErr(path)
		}
		return osify(path, err)
	}
	if lst.IsDir() {
		return opErr(fmt.Sprintf("%s: is a directory", path))
	}
	if backup {
		bak := path + ".pre-edit.bak"
		if _, err := os.Lstat(bak); err == nil {
			if err := os.Remove(bak); err != nil {
				return osify(bak, err)
			}
		}
		if err := os.Rename(path, bak); err != nil {
			return osify(path, err)
		}
		return nil
	}
	if err := os.Remove(path); err != nil {
		return osify(path, err)
	}
	return nil
}

func moveFallback(from, to string) *xerr {
	lst, err := os.Lstat(from)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return fileNotFoundErr(from)
		}
		return osify(from, err)
	}
	if lst.Mode()&os.ModeSymlink != 0 {
		target, rerr := os.Readlink(from)
		if rerr != nil {
			return osify(from, rerr)
		}
		if serr := os.Symlink(target, to); serr != nil {
			return osify(to, serr)
		}
		if rerr := os.Remove(from); rerr != nil {
			return osify(from, rerr)
		}
		return nil
	}
	raw, rerr := os.ReadFile(from)
	if rerr != nil {
		return osify(from, rerr)
	}
	perm := lst.Mode().Perm()
	if perm == 0 {
		perm = 0666
	}
	if werr := os.WriteFile(to, raw, perm); werr != nil {
		return osify(to, werr)
	}
	if rerr := os.Remove(from); rerr != nil {
		return osify(from, rerr)
	}
	return nil
}

func doRenamePath(from, to string) *xerr {
	if _, err := os.Lstat(from); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return fileNotFoundErr(from)
		}
		return osify(from, err)
	}
	if _, err := os.Lstat(to); err == nil {
		return opErr(fmt.Sprintf("%s: destination exists: %s", from, to))
	} else if !errors.Is(err, fs.ErrNotExist) {
		return osify(to, err)
	}
	if err := os.MkdirAll(filepath.Dir(to), 0777); err != nil {
		return osify(to, err)
	}
	if err := os.Rename(from, to); err == nil {
		return nil
	}
	return moveFallback(from, to)
}

func coreDeleteOp(path string, backup bool, expect interface{}) (string, *xerr) {
	lst, err := os.Lstat(path)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return "", fileNotFoundErr(path)
		}
		return "", osify(path, err)
	}
	if lst.IsDir() {
		return "", opErr(fmt.Sprintf("%s: is a directory", path))
	}
	if pyTruthy(expect) {
		raw, rerr := os.ReadFile(path)
		if rerr != nil {
			return "", osify(path, rerr)
		}
		if gerr := guardCore(path, []string{sha256Hex(raw)}, expect); gerr != nil {
			return "", gerr
		}
	}
	if werr := doDeletePath(path, backup); werr != nil {
		return "", werr
	}
	return fmt.Sprintf("deleted %s", path), nil
}

func coreRenameOp(op *JObj, from string, expect interface{}) (string, *xerr) {
	toV, hasTo := op.Get("to")
	if !hasTo {
		toV, hasTo = op.Get("dest")
	}
	if !hasTo {
		toV, hasTo = op.Get("target")
	}
	if !hasTo {
		return "", keyErr("to")
	}
	to, terr := reqString(toV, "to")
	if terr != nil {
		return "", terr
	}
	if _, err := os.Lstat(from); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return "", fileNotFoundErr(from)
		}
		return "", osify(from, err)
	}
	if pyTruthy(expect) {
		raw, rerr := os.ReadFile(from)
		if rerr != nil {
			return "", osify(from, rerr)
		}
		if gerr := guardCore(from, []string{sha256Hex(raw)}, expect); gerr != nil {
			return "", gerr
		}
	}
	if werr := doRenamePath(from, to); werr != nil {
		return "", werr
	}
	return fmt.Sprintf("renamed %s to %s", from, to), nil
}

// ---- Core file ops (serve/exec; mirror incumbent core_file_op) ----

func renameDestOf(op *JObj) string {
	for _, fld := range []string{"to", "dest", "target"} {
		if tv, has := op.Get(fld); has {
			if ts, ok := tv.(string); ok {
				return ts
			}
			return ""
		}
	}
	return ""
}

func coreFileOp(op *JObj) (string, *xerr) {
	kindV, _ := op.Get("op")
	kind, _ := kindV.(string)
	path, perr := reqFileField(op)
	if perr != nil {
		return "", perr
	}
	targets := []string{path}
	if kind == "rename" {
		if to := renameDestOf(op); to != "" {
			targets = append(targets, to)
		}
	}
	rel, lerr := lockPaths(targets)
	if lerr != nil {
		return "", lerr
	}
	defer rel()
	return coreFileOpInner(op)
}

func coreFileOpInner(op *JObj) (string, *xerr) {
	kindV, _ := op.Get("op")
	kind, _ := kindV.(string)
	path, perr := reqFileField(op)
	if perr != nil {
		return "", perr
	}
	syncv := true
	if v, has := op.Get("sync"); has {
		syncv = pyTruthy(v)
	}
	backupv := true
	if v, has := op.Get("backup"); has {
		backupv = pyTruthy(v)
	}
	expect := optExpectHash(op)
	if kind == "delete" {
		return coreDeleteOp(path, backupv, expect)
	}
	if kind == "rename" {
		return coreRenameOp(op, path, expect)
	}
	switch kind {
	case "write":
		text, ferr := resolveFrag(op)
		if ferr != nil {
			return "", ferr
		}
		enc := encUTF8
		var origRaw []byte
		if _, serr := os.Stat(path); serr == nil {
			origText, raw, fenc, rerr := readTextEnc(path)
			if rerr != nil {
				return "", rerr
			}
			enc = fenc
			origRaw = raw
			if gerr := guardCoreE(path, raw, origText, enc, expect); gerr != nil {
				return "", gerr
			}
		}
		if jerr := checkJSON(path, text); jerr != nil {
			return "", jerr
		}
		if werr := writeAtomicEnc(path, text, backupv, syncv, enc, origRaw); werr != nil {
			return "", werr
		}
		return fmt.Sprintf("written %s (%d bytes)", path, len(text)), nil
	}
	text, raw, enc, rerr := readTextEnc(path)
	if rerr != nil {
		return "", rerr
	}
	if gerr := guardCoreE(path, raw, text, enc, expect); gerr != nil {
		return "", gerr
	}
	nl := dominantNL(text)
	switch kind {
	case "append":
		frag, ferr := resolveFrag(op)
		if ferr != nil {
			return "", ferr
		}
		newText := text + toNL(frag, nl)
		if jerr := checkJSON(path, newText); jerr != nil {
			return "", jerr
		}
		if werr := writeAtomicEnc(path, newText, backupv, syncv, enc, raw); werr != nil {
			return "", werr
		}
		return fmt.Sprintf("appended %s", path), nil
	case "replace":
		oldV, hasOld := op.Get("old")
		if !hasOld {
			return "", keyErr("old")
		}
		newV, hasNew := op.Get("new")
		if !hasNew {
			return "", keyErr("new")
		}
		oldS, e1 := reqString(oldV, "old")
		if e1 != nil {
			return "", e1
		}
		newS, e2 := reqString(newV, "new")
		if e2 != nil {
			return "", e2
		}
		countV, hasCount := op.Get("count")
		if !hasCount {
			countV = "1"
		}
		sk, sn, cerr := parseCountVal(countV)
		if cerr != nil {
			return "", opErr(fmt.Sprintf("%s: count guard failed (%s)", path, cerr.Msg))
		}
		newText, found, aerr := applyReplace(text, oldS, newS, sk, sn, nl)
		if aerr != nil {
			return "", opErr(fmt.Sprintf("%s: count guard failed (%s)", path, aerr.Msg))
		}
		if jerr := checkJSON(path, newText); jerr != nil {
			return "", jerr
		}
		if werr := writeAtomicEnc(path, newText, backupv, syncv, enc, raw); werr != nil {
			return "", werr
		}
		return fmt.Sprintf("%d replacement(s) in %s", found, path), nil
	case "regex":
		patV, hasPat := op.Get("pattern")
		if !hasPat {
			patV, hasPat = op.Get("old")
		}
		if !hasPat {
			return "", keyErr("pattern")
		}
		newV, hasNew := op.Get("new")
		if !hasNew {
			newV, hasNew = op.Get("repl")
		}
		if !hasNew {
			newV, hasNew = op.Get("replacement")
		}
		if !hasNew {
			return "", keyErr("new")
		}
		patS, e1 := reqString(patV, "pattern")
		if e1 != nil {
			return "", e1
		}
		newS, e2 := reqString(newV, "new")
		if e2 != nil {
			return "", e2
		}
		countV, hasCount := op.Get("count")
		if !hasCount {
			countV = "1"
		}
		sk, sn, cerr := parseCountVal(countV)
		if cerr != nil {
			return "", opErr(fmt.Sprintf("%s: count guard failed (%s)", path, cerr.Msg))
		}
		newText, found, aerr := applyRegex(text, patS, newS, sk, sn, nl)
		if aerr != nil {
			return "", opErr(fmt.Sprintf("%s: %s", path, aerr.Msg))
		}
		if jerr := checkJSON(path, newText); jerr != nil {
			return "", jerr
		}
		dryRun := false
		if dv, has := op.Get("dry_run"); has {
			dryRun = pyTruthy(dv)
		}
		if dv, has := op.Get("dry-run"); has {
			dryRun = dryRun || pyTruthy(dv)
		}
		if dryRun {
			return unifiedDiff(text, newText, path, false, nl), nil
		}
		if werr := writeAtomicEnc(path, newText, backupv, syncv, enc, raw); werr != nil {
			return "", werr
		}
		return fmt.Sprintf("%d replacement(s) in %s", found, path), nil
	case "json-set":
		keyV, hasKey := op.Get("key")
		if !hasKey {
			return "", keyErr("key")
		}
		valV, _ := op.Get("value")
		typeV, hasType := op.Get("type")
		if !hasType {
			typeV = "auto"
		}
		newText, aerr := applyJSONSet(text, keyV, valV, typeV)
		if aerr != nil {
			return "", opErr(fmt.Sprintf("%s: %s", path, aerr.Msg))
		}
		if jerr := checkJSON(path, newText); jerr != nil {
			return "", jerr
		}
		if werr := writeAtomicEnc(path, newText, backupv, syncv, enc, raw); werr != nil {
			return "", werr
		}
		return fmt.Sprintf("set %s in %s", pyStr(keyV), path), nil
	case "toml-set":
		keyV, hasKey := op.Get("key")
		if !hasKey {
			return "", keyErr("key")
		}
		valV, _ := op.Get("value")
		typeV, hasType := op.Get("type")
		if !hasType {
			typeV = "auto"
		}
		newText, aerr := applyTOMLSet(text, keyV, valV, typeV)
		if aerr != nil {
			return "", opErr(fmt.Sprintf("%s: %s", path, aerr.Msg))
		}
		if jerr := checkJSON(path, newText); jerr != nil {
			return "", jerr
		}
		if werr := writeAtomicEnc(path, newText, backupv, syncv, enc, raw); werr != nil {
			return "", werr
		}
		return fmt.Sprintf("set %s in %s", pyStr(keyV), path), nil
	case "env-set":
		keyV, hasKey := op.Get("key")
		if !hasKey {
			return "", keyErr("key")
		}
		valV, _ := op.Get("value")
		typeV, hasType := op.Get("type")
		if !hasType {
			typeV = "auto"
		}
		newText, aerr := applyEnvSet(text, keyV, valV, typeV)
		if aerr != nil {
			return "", opErr(fmt.Sprintf("%s: %s", path, aerr.Msg))
		}
		if jerr := checkJSON(path, newText); jerr != nil {
			return "", jerr
		}
		if werr := writeAtomicEnc(path, newText, backupv, syncv, enc, raw); werr != nil {
			return "", werr
		}
		return fmt.Sprintf("set %s in %s", pyStr(keyV), path), nil
	}
	return "", opErr(fmt.Sprintf("unknown file op %s", pyReprStr(kind)))
}

// ---- Unified diff (difflib-style, LCS based) ----

type opcode struct {
	tag    string
	i1, i2 int
	j1, j2 int
}

func lcsOpcodes(a, b []string) []opcode {
	n, m := len(a), len(b)
	if n == 0 && m == 0 {
		return nil
	}
	if int64(n+1)*int64(m+1) <= 4000000 {
		return lcsCore(a, b)
	}
	// Trim the common prefix/suffix so a small edit deep inside huge inputs
	// gets a minimal diff instead of the delete-all/insert-all fallback.
	pre := 0
	for pre < n && pre < m && a[pre] == b[pre] {
		pre++
	}
	suf := 0
	for suf < n-pre && suf < m-pre && a[n-1-suf] == b[m-1-suf] {
		suf++
	}
	an, bm := n-pre-suf, m-pre-suf
	if an == 0 && bm == 0 {
		return []opcode{{"equal", 0, n, 0, m}}
	}
	if int64(an+1)*int64(bm+1) <= 4000000 {
		var ops []opcode
		if pre > 0 {
			ops = append(ops, opcode{"equal", 0, pre, 0, pre})
		}
		for _, c := range lcsCore(a[pre:n-suf], b[pre:m-suf]) {
			ops = append(ops, opcode{c.tag, c.i1 + pre, c.i2 + pre, c.j1 + pre, c.j2 + pre})
		}
		if suf > 0 {
			ops = append(ops, opcode{"equal", n - suf, n, m - suf, m})
		}
		return ops
	}
	if equalLines(a, b) {
		return []opcode{{"equal", 0, n, 0, m}}
	}
	var ops []opcode
	if n > 0 {
		ops = append(ops, opcode{"delete", 0, n, 0, 0})
	}
	if m > 0 {
		ops = append(ops, opcode{"insert", n, n, 0, m})
	}
	return ops
}

func lcsCore(a, b []string) []opcode {
	n, m := len(a), len(b)
	// dp[i][j] = LCS length of a[i:], b[j:], stored flat at i*stride+j.
	stride := m + 1
	dp := make([]int, (n+1)*stride)
	at := func(i, j int) int { return dp[i*stride+j] }
	for i := n - 1; i >= 0; i-- {
		for j := m - 1; j >= 0; j-- {
			switch {
			case a[i] == b[j]:
				dp[i*stride+j] = at(i+1, j+1) + 1
			case at(i+1, j) >= at(i, j+1):
				dp[i*stride+j] = at(i+1, j)
			default:
				dp[i*stride+j] = at(i, j+1)
			}
		}
	}
	var ops []opcode
	push := func(tag string, i, j int) {
		if len(ops) > 0 && ops[len(ops)-1].tag == tag {
			last := &ops[len(ops)-1]
			if tag == "equal" {
				last.i2++
				last.j2++
			} else if tag == "delete" {
				last.i2++
			} else {
				last.j2++
			}
			return
		}
		switch tag {
		case "equal":
			ops = append(ops, opcode{tag, i, i + 1, j, j + 1})
		case "delete":
			ops = append(ops, opcode{tag, i, i + 1, j, j})
		default:
			ops = append(ops, opcode{tag, i, i, j, j + 1})
		}
	}
	i, j := 0, 0
	for i < n && j < m {
		if a[i] == b[j] {
			push("equal", i, j)
			i++
			j++
		} else if at(i+1, j) >= at(i, j+1) {
			push("delete", i, j)
			i++
		} else {
			push("insert", i, j)
			j++
		}
	}
	for ; i < n; i++ {
		push("delete", i, j)
	}
	for ; j < m; j++ {
		push("insert", i, j)
	}
	return ops
}

func equalLines(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func groupOpcodes(codes []opcode, n int) [][]opcode {
	if len(codes) == 0 {
		codes = []opcode{{"equal", 0, 1, 0, 1}}
	}
	if codes[0].tag == "equal" {
		c := codes[0]
		if c.i2-n > c.i1 {
			c.i1 = c.i2 - n
		}
		if c.j2-n > c.j1 {
			c.j1 = c.j2 - n
		}
		codes[0] = c
	}
	last := len(codes) - 1
	if codes[last].tag == "equal" {
		c := codes[last]
		if c.i1+n < c.i2 {
			c.i2 = c.i1 + n
		}
		if c.j1+n < c.j2 {
			c.j2 = c.j1 + n
		}
		codes[last] = c
	}
	nn := 2 * n
	var groups [][]opcode
	var group []opcode
	for _, c := range codes {
		if c.tag == "equal" && c.i2-c.i1 > nn {
			endI := c.i1 + n
			if c.i2 < endI {
				endI = c.i2
			}
			endJ := c.j1 + n
			if c.j2 < endJ {
				endJ = c.j2
			}
			group = append(group, opcode{"equal", c.i1, endI, c.j1, endJ})
			groups = append(groups, group)
			startI := c.i2 - n
			if startI < c.i1 {
				startI = c.i1
			}
			startJ := c.j2 - n
			if startJ < c.j1 {
				startJ = c.j1
			}
			group = []opcode{{"equal", startI, c.i2, startJ, c.j2}}
			continue
		}
		group = append(group, c)
	}
	if len(group) > 0 && !(len(group) == 1 && group[0].tag == "equal") {
		groups = append(groups, group)
	}
	return groups
}

func formatRange(i1, i2 int) string {
	beginning := i1 + 1
	length := i2 - i1
	if length == 1 {
		return strconv.Itoa(beginning)
	}
	if length == 0 {
		beginning--
	}
	return fmt.Sprintf("%d,%d", beginning, length)
}

func diffTerm(nl string) string {
	if nl == "\r\n" {
		return "\r\n"
	}
	return "\n"
}

func emitDiffContent(sb *strings.Builder, prefix byte, raw string, full bool, term string, unterminated bool) {
	content := strings.TrimSuffix(raw, "\n")
	if !full {
		content = elideLine(content)
	}
	lineTerm := term
	if unterminated {
		lineTerm = "\n"
	}
	sb.WriteByte(prefix)
	sb.WriteString(content)
	sb.WriteString(lineTerm)
}

func emitNoNLMarker(sb *strings.Builder, term string) {
	sb.WriteString("\\ No newline at end of file")
	sb.WriteString(term)
}

func unifiedDiff(oldText, newText, path string, full bool, nl string) string {
	term := diffTerm(nl)
	a := linesKeepEnds(toNL(oldText, "\n"))
	b := linesKeepEnds(toNL(newText, "\n"))
	oldMiss := len(a) > 0 && !strings.HasSuffix(a[len(a)-1], "\n")
	newMiss := len(b) > 0 && !strings.HasSuffix(b[len(b)-1], "\n")
	ops := lcsOpcodes(a, b)
	groups := groupOpcodes(ops, 3)
	var sb strings.Builder
	sb.WriteString("--- ")
	sb.WriteString(path)
	sb.WriteString(term)
	sb.WriteString("+++ ")
	sb.WriteString(path)
	sb.WriteString(term)
	for _, group := range groups {
		first := group[0]
		last := group[len(group)-1]
		sb.WriteString(fmt.Sprintf("@@ -%s +%s @@%s",
			formatRange(first.i1, last.i2), formatRange(first.j1, last.j2), term))
		for _, c := range group {
			switch c.tag {
			case "equal":
				for k := c.i1; k < c.i2; k++ {
					unterm := k == len(a)-1 && oldMiss
					emitDiffContent(&sb, ' ', a[k], full, term, unterm)
					if unterm {
						emitNoNLMarker(&sb, term)
					}
				}
			case "delete":
				for k := c.i1; k < c.i2; k++ {
					unterm := k == len(a)-1 && oldMiss
					emitDiffContent(&sb, '-', a[k], full, term, unterm)
					if unterm {
						emitNoNLMarker(&sb, term)
					}
				}
			case "insert":
				for k := c.j1; k < c.j2; k++ {
					unterm := k == len(b)-1 && newMiss
					emitDiffContent(&sb, '+', b[k], full, term, unterm)
					if unterm {
						emitNoNLMarker(&sb, term)
					}
				}
			}
		}
	}
	return sb.String()
}

func deletionDiff(path, origText string, full bool, nl string) string {
	term := diffTerm(nl)
	a := linesKeepEnds(toNL(origText, "\n"))
	var sb strings.Builder
	sb.WriteString("--- a/")
	sb.WriteString(path)
	sb.WriteString(term)
	sb.WriteString("+++ /dev/null")
	sb.WriteString(term)
	sb.WriteString(fmt.Sprintf("@@ -%s +%s @@%s", formatRange(0, len(a)), formatRange(0, 0), term))
	for k, raw := range a {
		unterm := k == len(a)-1 && !strings.HasSuffix(raw, "\n")
		emitDiffContent(&sb, '-', raw, full, term, unterm)
		if unterm {
			emitNoNLMarker(&sb, term)
		}
	}
	return sb.String()
}

func creationDiff(path, newText string, full bool, nl string) string {
	term := diffTerm(nl)
	b := linesKeepEnds(toNL(newText, "\n"))
	var sb strings.Builder
	sb.WriteString("--- /dev/null")
	sb.WriteString(term)
	sb.WriteString("+++ b/")
	sb.WriteString(path)
	sb.WriteString(term)
	sb.WriteString(fmt.Sprintf("@@ -%s +%s @@%s", formatRange(0, 0), formatRange(0, len(b)), term))
	for k, raw := range b {
		unterm := k == len(b)-1 && !strings.HasSuffix(raw, "\n")
		emitDiffContent(&sb, '+', raw, full, term, unterm)
		if unterm {
			emitNoNLMarker(&sb, term)
		}
	}
	return sb.String()
}

// ---- Batch (gauntlet SPEC: all-or-nothing, unified diff stdout) ----

type batchFile struct {
	display      string
	exists       bool
	origRaw      []byte
	origText     string
	style        string
	cur          string
	created      bool
	touched      bool
	lastOp       int
	lastKind     string
	backup       bool
	sync         bool
	enc          fileEnc
	deleted      bool
	renamedAway  bool
	isRenameDest bool
	deleteBackup bool
}

func (f *batchFile) effectiveExists() bool { return f.exists || f.created }

type renameRec struct {
	src *batchFile
	dst *batchFile
}

type batchCtx struct {
	files       map[string]*batchFile
	order       []string
	defaultPath string
	renames     []*renameRec
}

func commitRename(rec *renameRec, cliNoFsync bool) *xerr {
	src, dst := rec.src, rec.dst
	syncFlag := dst.sync && !cliNoFsync
	if dst.deleted {
		if src.exists || src.isRenameDest {
			if err := os.Remove(src.display); err != nil && !errors.Is(err, fs.ErrNotExist) {
				return osify(src.display, err)
			}
		}
		return nil
	}
	moveOK := src.exists && !src.isRenameDest && !dst.exists && src.cur == src.origText
	if moveOK {
		if err := os.MkdirAll(filepath.Dir(dst.display), 0777); err != nil {
			return osify(dst.display, err)
		}
		if err := os.Rename(src.display, dst.display); err == nil {
			if dst.cur != src.cur {
				if werr := writeAtomicEnc(dst.display, dst.cur, false, syncFlag, dst.enc); werr != nil {
					return werr
				}
			}
			return nil
		}
	}
	if werr := writeAtomicEnc(dst.display, dst.cur, false, syncFlag, dst.enc); werr != nil {
		return werr
	}
	if src.exists || src.isRenameDest {
		if err := os.Remove(src.display); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return osify(src.display, err)
		}
	}
	return nil
}

func (bc *batchCtx) loadFor(pathStr string) (*batchFile, *xerr) {
	key := filepath.Clean(pathStr)
	if f, ok := bc.files[key]; ok {
		return f, nil
	}
	f := &batchFile{display: pathStr, style: "\n", backup: true, sync: true}
	raw, err := os.ReadFile(pathStr)
	if err == nil {
		text, enc, derr := decodeStrict(pathStr, raw)
		if derr != nil {
			return nil, derr
		}
		f.exists = true
		f.enc = enc
		f.origRaw = raw
		f.origText = text
		f.style = dominantNL(f.origText)
		f.cur = f.origText
	} else if !errors.Is(err, fs.ErrNotExist) {
		return nil, osify(pathStr, err)
	}
	bc.files[key] = f
	bc.order = append(bc.order, key)
	return f, nil
}

func batchFail(i int, kind, msg string) int {
	return fail(fmt.Sprintf("op%d (%s) failed: %s; file untouched", i, kind, msg))
}

func runBatch(payload interface{}, cliDryRun, cliNoBackup, cliNoFsync, cliDiff, cliFull bool, cliExpectHash, defaultPath string) int {
	mode := "sequential"
	dryRun := cliDryRun
	wantDiff := cliDiff
	fullDiff := cliFull
	var opsArr JArr
	switch p := payload.(type) {
	case *JObj:
		if mv, has := p.Get("mode"); has {
			ms, ok := mv.(string)
			if !ok {
				return fail("batch mode must be a string")
			}
			if ms != "sequential" && ms != "parallel" {
				return fail(fmt.Sprintf("unknown mode '%s'", ms))
			}
			mode = ms
		}
		if dv, has := p.Get("dry_run"); has {
			dryRun = dryRun || pyTruthy(dv)
		} else if dv, has := p.Get("dryRun"); has {
			dryRun = dryRun || pyTruthy(dv)
		}
		if dv, has := p.Get("diff"); has {
			wantDiff = wantDiff && pyTruthy(dv)
		}
		if fv, has := p.Get("full"); has {
			fullDiff = fullDiff || pyTruthy(fv)
		}
		ov, has := p.Get("ops")
		if !has {
			return fail("batch payload missing ops")
		}
		arr, ok := ov.(JArr)
		if !ok {
			return fail("ops must be a list")
		}
		opsArr = arr
	case JArr:
		opsArr = p
	default:
		return fail("batch payload must be an object or list")
	}
	var lockTargets []string
	if defaultPath != "" {
		lockTargets = append(lockTargets, defaultPath)
	}
	for _, opV := range opsArr {
		obj, isObj := opV.(*JObj)
		if !isObj {
			continue
		}
		if pv, has := obj.Get("path"); has {
			if s, ok := pv.(string); ok {
				lockTargets = append(lockTargets, s)
			}
		} else if fv, has := obj.Get("file"); has {
			if s, ok := fv.(string); ok {
				lockTargets = append(lockTargets, s)
			}
		}
		if kv, _ := obj.Get("op"); kv == "rename" {
			if to := renameDestOf(obj); to != "" {
				lockTargets = append(lockTargets, to)
			}
		}
	}
	rel, lerr := lockPaths(lockTargets)
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	bc := &batchCtx{files: map[string]*batchFile{}, defaultPath: defaultPath}
	hasDelRen := false
	if cliExpectHash != "" && defaultPath != "" {
		txt, raw, fenc, rerr := readTextEnc(defaultPath)
		if rerr != nil {
			return cliMainCatch(rerr)
		}
		if msg, bad := cliGuard(defaultPath, candHexes(raw, txt, fenc), cliExpectHash); bad {
			return fail(msg)
		}
	}
	for i, opV := range opsArr {
		obj, isObj := opV.(*JObj)
		if !isObj {
			return fail(fmt.Sprintf("op%d: unknown op %s; file untouched", i, pyReprVal(opV)))
		}
		kindV, hasKind := obj.Get("op")
		kindStr, isStr := kindV.(string)
		if !isStr {
			rv := kindV
			if !hasKind {
				rv = nil
			}
			return fail(fmt.Sprintf("op%d: unknown op %s; file untouched", i, pyReprVal(rv)))
		}
		kind := kindStr
		if kind != "replace" && kind != "regex" && kind != "json-set" && kind != "write" && kind != "append" && kind != "toml-set" && kind != "env-set" && kind != "delete" && kind != "rename" {
			return fail(fmt.Sprintf("op%d: unknown op %s; file untouched", i, pyReprStr(kind)))
		}
		pathStr := ""
		if pv, has := obj.Get("path"); has {
			s, ok := pv.(string)
			if !ok {
				return batchFail(i, kind, typeErr("path must be a string").Msg)
			}
			pathStr = s
		} else if fv, has := obj.Get("file"); has {
			s, ok := fv.(string)
			if !ok {
				return batchFail(i, kind, typeErr("path must be a string").Msg)
			}
			pathStr = s
		} else if bc.defaultPath != "" {
			pathStr = bc.defaultPath
		} else {
			return batchFail(i, kind, keyErr("path").Msg)
		}
		f, lerr := bc.loadFor(pathStr)
		if lerr != nil {
			return batchFail(i, kind, lerr.Msg)
		}
		if bv, has := obj.Get("backup"); has && !pyTruthy(bv) {
			f.backup = false
		}
		if sv, has := obj.Get("sync"); has && !pyTruthy(sv) {
			f.sync = false
		}
		f.touched = true
		f.lastOp = i
		f.lastKind = kind
		expect := optExpectHash(obj)
		guard := func() *xerr {
			if !pyTruthy(expect) {
				return nil
			}
			var rawB []byte
			if f.exists {
				rawB = f.origRaw
			}
			return guardCore(pathStr, candHexes(rawB, f.cur, f.enc), expect)
		}
		if f.deleted && kind != "delete" {
			return batchFail(i, kind, fmt.Sprintf("%s: file is deleted", pathStr))
		}
		switch kind {
		case "replace":
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			oldV, hasOld := obj.Get("old")
			if !hasOld {
				return batchFail(i, kind, keyErr("old").Msg)
			}
			newV, hasNew := obj.Get("new")
			if !hasNew {
				return batchFail(i, kind, keyErr("new").Msg)
			}
			oldS, ok1 := oldV.(string)
			if !ok1 {
				return batchFail(i, kind, typeErr("old must be a string").Msg)
			}
			newS, ok2 := newV.(string)
			if !ok2 {
				return batchFail(i, kind, typeErr("new must be a string").Msg)
			}
			countV, hasCount := obj.Get("count")
			if !hasCount {
				countV = "1"
			}
			sk, sn, cerr := parseCountVal(countV)
			if cerr != nil {
				return batchFail(i, kind, cerr.Msg)
			}
			res, _, aerr := applyReplace(f.cur, oldS, newS, sk, sn, f.style)
			if aerr != nil {
				return batchFail(i, kind, aerr.Msg)
			}
			f.cur = res
		case "regex":
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			patV, hasPat := obj.Get("pattern")
			if !hasPat {
				patV, hasPat = obj.Get("old")
			}
			if !hasPat {
				return batchFail(i, kind, keyErr("pattern").Msg)
			}
			newV, hasNew := obj.Get("new")
			if !hasNew {
				newV, hasNew = obj.Get("repl")
			}
			if !hasNew {
				newV, hasNew = obj.Get("replacement")
			}
			if !hasNew {
				return batchFail(i, kind, keyErr("new").Msg)
			}
			patS, ok1 := patV.(string)
			if !ok1 {
				return batchFail(i, kind, typeErr("pattern must be a string").Msg)
			}
			newS, ok2 := newV.(string)
			if !ok2 {
				return batchFail(i, kind, typeErr("new must be a string").Msg)
			}
			countV, hasCount := obj.Get("count")
			if !hasCount {
				countV = "1"
			}
			sk, sn, cerr := parseCountVal(countV)
			if cerr != nil {
				return batchFail(i, kind, cerr.Msg)
			}
			res, _, aerr := applyRegex(f.cur, patS, newS, sk, sn, f.style)
			if aerr != nil {
				return batchFail(i, kind, aerr.Msg)
			}
			f.cur = res
		case "json-set":
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			keyV, hasKey := obj.Get("key")
			if !hasKey {
				return batchFail(i, kind, keyErr("key").Msg)
			}
			valV, _ := obj.Get("value")
			typeV, hasType := obj.Get("type")
			if !hasType {
				typeV = "auto"
			}
			res, aerr := applyJSONSet(f.cur, keyV, valV, typeV)
			if aerr != nil {
				return batchFail(i, kind, aerr.Msg)
			}
			f.cur = res
		case "write":
			if f.effectiveExists() {
				if gerr := guard(); gerr != nil {
					return batchFail(i, kind, gerr.Msg)
				}
			}
			text, ferr := resolveFrag(obj)
			if ferr != nil {
				return batchFail(i, kind, ferr.Msg)
			}
			f.cur = text
			f.created = true
		case "append":
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			frag, ferr := resolveFrag(obj)
			if ferr != nil {
				return batchFail(i, kind, ferr.Msg)
			}
			f.cur = f.cur + toNL(frag, f.style)
		case "toml-set":
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			keyV, hasKey := obj.Get("key")
			if !hasKey {
				return batchFail(i, kind, keyErr("key").Msg)
			}
			valV, _ := obj.Get("value")
			typeV, hasType := obj.Get("type")
			if !hasType {
				typeV = "auto"
			}
			res, aerr := applyTOMLSet(f.cur, keyV, valV, typeV)
			if aerr != nil {
				return batchFail(i, kind, aerr.Msg)
			}
			f.cur = res
		case "env-set":
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			keyV, hasKey := obj.Get("key")
			if !hasKey {
				return batchFail(i, kind, keyErr("key").Msg)
			}
			valV, _ := obj.Get("value")
			typeV, hasType := obj.Get("type")
			if !hasType {
				typeV = "auto"
			}
			res, aerr := applyEnvSet(f.cur, keyV, valV, typeV)
			if aerr != nil {
				return batchFail(i, kind, aerr.Msg)
			}
			f.cur = res
		case "delete":
			if f.deleted {
				return batchFail(i, kind, fmt.Sprintf("%s: file is deleted", pathStr))
			}
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			delBackup := true
			if bv, has := obj.Get("backup"); has {
				delBackup = pyTruthy(bv)
			}
			f.deleted = true
			f.deleteBackup = delBackup
			hasDelRen = true
		case "rename":
			toV, hasTo := obj.Get("to")
			if !hasTo {
				toV, hasTo = obj.Get("dest")
			}
			if !hasTo {
				toV, hasTo = obj.Get("target")
			}
			if !hasTo {
				return batchFail(i, kind, keyErr("to").Msg)
			}
			toStr, okTo := toV.(string)
			if !okTo {
				return batchFail(i, kind, typeErr("to must be a string").Msg)
			}
			if gerr := guard(); gerr != nil {
				return batchFail(i, kind, gerr.Msg)
			}
			if !f.effectiveExists() {
				return batchFail(i, kind, fileNotFoundErr(pathStr).Msg)
			}
			fromKey := filepath.Clean(pathStr)
			toKey := filepath.Clean(toStr)
			if fromKey == toKey {
				return batchFail(i, kind, fmt.Sprintf("%s: destination exists: %s", pathStr, toStr))
			}
			dst, inState := bc.files[toKey]
			if inState {
				if !dst.deleted && dst.effectiveExists() {
					return batchFail(i, kind, fmt.Sprintf("%s: destination exists: %s", pathStr, toStr))
				}
				if !dst.deleted && !dst.effectiveExists() {
					if _, err := os.Lstat(toStr); err == nil {
						return batchFail(i, kind, fmt.Sprintf("%s: destination exists: %s", pathStr, toStr))
					}
				}
			} else {
				if _, err := os.Lstat(toStr); err == nil {
					return batchFail(i, kind, fmt.Sprintf("%s: destination exists: %s", pathStr, toStr))
				} else if err != nil && !errors.Is(err, fs.ErrNotExist) {
					return batchFail(i, kind, osify(toStr, err).Msg)
				}
				var lerr *xerr
				dst, lerr = bc.loadFor(toStr)
				if lerr != nil {
					return batchFail(i, kind, lerr.Msg)
				}
			}
			dst.cur = f.cur
			dst.enc = f.enc
			dst.style = f.style
			dst.created = true
			dst.isRenameDest = true
			dst.backup = false
			dst.sync = f.sync
			dst.touched = true
			dst.lastOp = i
			dst.lastKind = kind
			dst.deleted = false
			dst.renamedAway = false
			f.deleted = true
			f.renamedAway = true
			hasDelRen = true
			bc.renames = append(bc.renames, &renameRec{f, dst})
		}
	}
	// Final JSON parse-check per touched .json file.
	for _, key := range bc.order {
		f := bc.files[key]
		if !f.touched {
			continue
		}
		if jerr := checkJSON(f.display, f.cur); jerr != nil {
			return batchFail(f.lastOp, f.lastKind, jerr.Msg)
		}
	}
	for _, key := range bc.order {
		f := bc.files[key]
		if f.deleted {
			continue
		}
		willWrite := f.isRenameDest || (f.created && !f.exists) || f.cur != f.origText
		if !willWrite {
			continue
		}
		body := f.cur
		if strings.HasPrefix(body, "\ufeff") {
			body = body[len("\ufeff"):]
		}
		if f.enc == encLatin1 && !canEncodeLatin1(body) {
			return batchFail(f.lastOp, f.lastKind, fmt.Sprintf("%s: cannot encode as latin-1 text", f.display))
		}
	}
	if wantDiff {
		for _, key := range bc.order {
			f := bc.files[key]
			if f.deleted {
				if f.exists {
					io.WriteString(os.Stdout, deletionDiff(f.display, f.origText, fullDiff, f.style))
				}
				continue
			}
			if f.isRenameDest && !f.exists {
				io.WriteString(os.Stdout, creationDiff(f.display, f.cur, fullDiff, f.style))
				continue
			}
			isChanged := (f.created && !f.exists) || f.cur != f.origText
			if isChanged {
				io.WriteString(os.Stdout, unifiedDiff(f.origText, f.cur, f.display, fullDiff, f.style))
			}
		}
	}
	if dryRun {
		return 0
	}
	writeOne := func(f *batchFile) *xerr {
		var orig []byte
		if f.exists {
			orig = f.origRaw
		}
		return writeAtomicEnc(f.display, f.cur, f.backup && !cliNoBackup, f.sync && !cliNoFsync, f.enc, orig)
	}
	var normal []*batchFile
	for _, key := range bc.order {
		f := bc.files[key]
		if f.deleted || f.isRenameDest {
			continue
		}
		if (f.created && !f.exists) || f.cur != f.origText {
			normal = append(normal, f)
		}
	}
	if mode == "sequential" || hasDelRen {
		for _, f := range normal {
			if werr := writeOne(f); werr != nil {
				return fail(werr.Msg)
			}
		}
		for _, key := range bc.order {
			f := bc.files[key]
			if !f.deleted || f.renamedAway || !f.exists {
				continue
			}
			if werr := doDeletePath(f.display, f.deleteBackup && !cliNoBackup); werr != nil {
				return fail(werr.Msg)
			}
		}
		for _, rec := range bc.renames {
			if werr := commitRename(rec, cliNoFsync); werr != nil {
				return fail(werr.Msg)
			}
		}
		return 0
	}
	var wg sync.WaitGroup
	sem := make(chan struct{}, 8)
	var mu sync.Mutex
	var firstErr *xerr
	for _, f := range normal {
		f := f
		wg.Add(1)
		sem <- struct{}{}
		go func() {
			defer wg.Done()
			defer func() { <-sem }()
			if werr := writeOne(f); werr != nil {
				mu.Lock()
				if firstErr == nil {
					firstErr = werr
				}
				mu.Unlock()
			}
		}()
	}
	wg.Wait()
	if firstErr != nil {
		return fail(firstErr.Msg)
	}
	return 0
}
