package forger

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"unicode"
	"unicode/utf16"
	"unicode/utf8"
	"unsafe"
)

var bomBytes = []byte{0xEF, 0xBB, 0xBF}

// xerr mimics a Python exception: Class is the exception type name and Msg
// is str(exception). Serve prefixes "Class: Msg"; CLI fails print Msg only.
type xerr struct {
	Class    string
	Msg      string
	JSONMsg  string
	JSONLine int
	JSONCol  int
	JSONPos  int
}

func (e *xerr) Error() string { return e.Class + ": " + e.Msg }

func opErr(msg string) *xerr   { return &xerr{Class: "OpError", Msg: msg} }
func valErr(msg string) *xerr  { return &xerr{Class: "ValueError", Msg: msg} }
func typeErr(msg string) *xerr { return &xerr{Class: "TypeError", Msg: msg} }
func keyErr(field string) *xerr {
	return &xerr{Class: "KeyError", Msg: pyReprStr(field)}
}
func fileNotFoundErr(path string) *xerr {
	return &xerr{Class: "FileNotFoundError",
		Msg: fmt.Sprintf("[Errno 2] No such file or directory: %s", pyReprStr(path))}
}

// osify classifies a Go os error into a Python-style OSError subclass error.
func osify(path string, err error) *xerr {
	if errors.Is(err, fs.ErrNotExist) {
		return fileNotFoundErr(path)
	}
	if errors.Is(err, fs.ErrPermission) {
		return &xerr{Class: "PermissionError",
			Msg: fmt.Sprintf("[Errno 13] Permission denied: %s", pyReprStr(path))}
	}
	if st, serr := os.Stat(path); serr == nil && st.IsDir() {
		return &xerr{Class: "IsADirectoryError",
			Msg: fmt.Sprintf("[Errno 21] Is a directory: %s", pyReprStr(path))}
	}
	return &xerr{Class: "OSError", Msg: err.Error()}
}

func pyBool(b bool) string {
	if b {
		return "True"
	}
	return "False"
}

func pyTypeName(v interface{}) string {
	switch t := v.(type) {
	case nil:
		return "NoneType"
	case bool:
		return "bool"
	case string:
		return "str"
	case JNum:
		if isFloatFormNum(string(t)) {
			return "float"
		}
		return "int"
	case JArr:
		return "list"
	case *JObj:
		return "dict"
	}
	return "object"
}

func isFloatFormNum(s string) bool {
	if s == "NaN" || s == "Infinity" || s == "-Infinity" {
		return true
	}
	return strings.ContainsAny(s, ".eE")
}

// pyReprStr renders a Python repr() of a string.
func pyReprStr(s string) string {
	quote := byte('\'')
	if strings.Contains(s, "'") && !strings.Contains(s, "\"") {
		quote = '"'
	}
	var sb strings.Builder
	sb.WriteByte(quote)
	for _, r := range s {
		switch {
		case r == '\\':
			sb.WriteString(`\\`)
		case byte(r) == quote && r < 0x80:
			sb.WriteByte('\\')
			sb.WriteRune(r)
		case r == '\n':
			sb.WriteString(`\n`)
		case r == '\r':
			sb.WriteString(`\r`)
		case r == '\t':
			sb.WriteString(`\t`)
		case r < 0x20 || r == 0x7f:
			fmt.Fprintf(&sb, `\x%02x`, r)
		case !unicode.IsPrint(r):
			if r < 0x100 {
				fmt.Fprintf(&sb, `\x%02x`, r)
			} else if r < 0x10000 {
				fmt.Fprintf(&sb, `\u%04x`, r)
			} else {
				fmt.Fprintf(&sb, `\U%08x`, r)
			}
		default:
			sb.WriteRune(r)
		}
	}
	sb.WriteByte(quote)
	return sb.String()
}

// pyReprVal renders Python repr() of a JSON-decoded value.
func pyReprVal(v interface{}) string {
	switch t := v.(type) {
	case nil:
		return "None"
	case bool:
		return pyBool(t)
	case string:
		return pyReprStr(t)
	case JNum:
		return string(t)
	case JArr:
		parts := make([]string, len(t))
		for i, el := range t {
			parts[i] = pyReprVal(el)
		}
		return "[" + strings.Join(parts, ", ") + "]"
	case *JObj:
		parts := make([]string, len(t.M))
		for i, m := range t.M {
			parts[i] = pyReprStr(m.K) + ": " + pyReprVal(m.V)
		}
		return "{" + strings.Join(parts, ", ") + "}"
	}
	return "None"
}

// pyStr renders Python str() of a JSON-decoded value.
func pyStr(v interface{}) string {
	switch t := v.(type) {
	case nil:
		return "None"
	case bool:
		return pyBool(t)
	case string:
		return t
	case JNum:
		return string(t)
	default:
		return pyReprVal(v)
	}
}

func pyTruthy(v interface{}) bool {
	switch t := v.(type) {
	case nil:
		return false
	case bool:
		return t
	case string:
		return len(t) > 0
	case JNum:
		s := string(t)
		if isFloatFormNum(s) {
			f, _ := numToFloat(s)
			return f != 0 || math.IsNaN(f)
		}
		return s != "0"
	case JArr:
		return len(t) > 0
	case *JObj:
		return len(t.M) > 0
	}
	return false
}

func numToFloat(s string) (float64, bool) {
	if s == "NaN" {
		return math.NaN(), true
	}
	if s == "Infinity" {
		return math.Inf(1), true
	}
	if s == "-Infinity" {
		return math.Inf(-1), true
	}
	f, err := strconv.ParseFloat(s, 64)
	if err != nil {
		var ne *strconv.NumError
		if errors.As(err, &ne) && errors.Is(ne.Err, strconv.ErrRange) {
			return f, true
		}
		return 0, false
	}
	return f, true
}

// pyParseInt validates like Python int(str) and returns the canonical decimal
// string (what str(int) would produce).
func pyParseInt(s string) (string, bool) {
	t := strings.TrimSpace(s)
	if t == "" {
		return "", false
	}
	i := 0
	neg := false
	if t[0] == '+' {
		i = 1
	} else if t[0] == '-' {
		neg = true
		i = 1
	}
	rest := t[i:]
	if rest == "" {
		return "", false
	}
	// digits with single underscores between digits
	for j := 0; j < len(rest); j++ {
		c := rest[j]
		if c >= '0' && c <= '9' {
			continue
		}
		if c == '_' && j > 0 && j+1 < len(rest) &&
			rest[j-1] >= '0' && rest[j-1] <= '9' &&
			rest[j+1] >= '0' && rest[j+1] <= '9' {
			continue
		}
		return "", false
	}
	d := strings.ReplaceAll(rest, "_", "")
	d = strings.TrimLeft(d, "0")
	if d == "" {
		return "0", true
	}
	if neg {
		return "-" + d, true
	}
	return d, true
}

func intLitMsg(s string) string {
	return fmt.Sprintf("invalid literal for int() with base 10: %s", pyReprStr(s))
}

func floatConvMsg(s string) string {
	return fmt.Sprintf("could not convert string to float: %s", pyReprStr(s))
}

// clampParseInt64 parses a canonical decimal string, clamping on overflow.
func clampParseInt64(s string) int64 {
	n, err := strconv.ParseInt(s, 10, 64)
	if err != nil {
		if strings.HasPrefix(s, "-") {
			return math.MinInt64
		}
		return math.MaxInt64
	}
	return n
}

var pyFloatDecimalRe *regexp.Regexp
var pyFloatDecimalReOnce sync.Once

// floatDecimalRe compiles the Python-float pattern lazily so --help and
// other non-float paths pay no regexp compile cost at startup.
func floatDecimalRe() *regexp.Regexp {
	pyFloatDecimalReOnce.Do(func() {
		pyFloatDecimalRe = regexp.MustCompile(`^[+-]?(?:\d(?:_?\d)*(\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[eE][+-]?\d(?:_?\d)*)?$`)
	})
	return pyFloatDecimalRe
}

// pyParseFloat validates like Python float(str).
func pyParseFloat(s string) (float64, bool) {
	t := strings.TrimSpace(s)
	if t == "" {
		return 0, false
	}
	rest := t
	neg := false
	if strings.HasPrefix(rest, "+") {
		rest = rest[1:]
	} else if strings.HasPrefix(rest, "-") {
		neg = true
		rest = rest[1:]
	}
	low := strings.ToLower(rest)
	if low == "inf" || low == "infinity" {
		if neg {
			return math.Inf(-1), true
		}
		return math.Inf(1), true
	}
	if low == "nan" {
		return math.NaN(), true
	}
	if !floatDecimalRe().MatchString(t) {
		return 0, false
	}
	clean := strings.ReplaceAll(t, "_", "")
	f, err := strconv.ParseFloat(clean, 64)
	if err != nil {
		var ne *strconv.NumError
		if errors.As(err, &ne) && errors.Is(ne.Err, strconv.ErrRange) {
			return f, true
		}
		return 0, false
	}
	return f, true
}

func pyIsInt(s string) bool {
	_, ok := pyParseInt(s)
	return ok
}

func pyIsFloat(s string) bool {
	_, ok := pyParseFloat(s)
	return ok
}

// pyReprFloat renders a float64 the way Python repr(float) does (which is
// what json.dumps emits for floats).
func pyReprFloat(f float64) string {
	if math.IsNaN(f) {
		return "NaN"
	}
	if math.IsInf(f, 1) {
		return "Infinity"
	}
	if math.IsInf(f, -1) {
		return "-Infinity"
	}
	if f == 0 {
		if math.Signbit(f) {
			return "-0.0"
		}
		return "0.0"
	}
	s := strconv.FormatFloat(f, 'e', -1, 64) // e.g. "-1.2345e+06"
	neg := false
	if strings.HasPrefix(s, "-") {
		neg = true
		s = s[1:]
	}
	ep := strings.IndexByte(s, 'e')
	mant := s[:ep]
	exp, _ := strconv.Atoi(s[ep+1:])
	digits := strings.Replace(mant, ".", "", 1)
	decpt := exp + 1
	var out string
	if decpt <= -4 || decpt > 16 {
		m := digits[:1]
		if len(digits) > 1 {
			m += "." + digits[1:]
		}
		es := "+"
		ea := exp
		if exp < 0 {
			es = "-"
			ea = -exp
		}
		ed := strconv.Itoa(ea)
		if ea < 10 {
			ed = "0" + ed
		}
		out = m + "e" + es + ed
	} else if decpt <= 0 {
		out = "0." + strings.Repeat("0", -decpt) + digits
	} else if decpt >= len(digits) {
		out = digits + strings.Repeat("0", decpt-len(digits)) + ".0"
	} else {
		out = digits[:decpt] + "." + digits[decpt:]
	}
	if neg {
		return "-" + out
	}
	return out
}

func clampFloatToInt64(f float64) int64 {
	if f >= 9.223372036854776e18 {
		return math.MaxInt64
	}
	if f <= -9.223372036854776e18 {
		return math.MinInt64
	}
	return int64(f)
}

// pyIntValue converts a JSON value like Python int(v).
func pyIntValue(v interface{}) (int64, *xerr) {
	switch t := v.(type) {
	case JNum:
		s := string(t)
		if isFloatFormNum(s) {
			f, _ := numToFloat(s)
			if math.IsNaN(f) {
				return 0, valErr("cannot convert float NaN to integer")
			}
			if math.IsInf(f, 0) {
				return 0, &xerr{Class: "OverflowError", Msg: "cannot convert float infinity to integer"}
			}
			return clampFloatToInt64(f), nil
		}
		return clampParseInt64(s), nil
	case string:
		cs, ok := pyParseInt(t)
		if !ok {
			return 0, valErr(intLitMsg(t))
		}
		return clampParseInt64(cs), nil
	case bool:
		if t {
			return 1, nil
		}
		return 0, nil
	case nil:
		return 0, typeErr("int() argument must be a string, a bytes-like object or a real number, not 'NoneType'")
	default:
		return 0, typeErr(fmt.Sprintf("int() argument must be a string, a bytes-like object or a real number, not '%s'", pyTypeName(v)))
	}
}

// pyFloatValue converts a JSON value like Python float(v).
func pyFloatValue(v interface{}) (float64, *xerr) {
	switch t := v.(type) {
	case JNum:
		f, _ := numToFloat(string(t))
		return f, nil
	case string:
		f, ok := pyParseFloat(t)
		if !ok {
			return 0, valErr(floatConvMsg(t))
		}
		return f, nil
	case bool:
		if t {
			return 1, nil
		}
		return 0, nil
	case nil:
		return 0, typeErr("float() argument must be a string or a real number, not 'NoneType'")
	default:
		return 0, typeErr(fmt.Sprintf("float() argument must be a string or a real number, not '%s'", pyTypeName(v)))
	}
}

// parseCountStr mirrors parse_count for a string spec: "any", ">=N", or "N".
func parseCountStr(spec string) (string, int64, *xerr) {
	if spec == "any" {
		return "any", 0, nil
	}
	if strings.HasPrefix(spec, ">=") {
		cs, ok := pyParseInt(spec[2:])
		if !ok {
			return "", 0, valErr(intLitMsg(spec[2:]))
		}
		return "min", clampParseInt64(cs), nil
	}
	cs, ok := pyParseInt(spec)
	if !ok {
		return "", 0, valErr(intLitMsg(spec))
	}
	return "eq", clampParseInt64(cs), nil
}

// parseCountVal mirrors parse_count for a JSON value (string or number).
func parseCountVal(spec interface{}) (string, int64, *xerr) {
	if s, ok := spec.(string); ok {
		return parseCountStr(s)
	}
	n, err := pyIntValue(spec)
	if err != nil {
		return "", 0, err
	}
	return "eq", n, nil
}

func specRepr(kind string, n int64) string {
	return fmt.Sprintf("('%s', %d)", kind, n)
}

func countOk(found int, kind string, n int64) bool {
	switch kind {
	case "any":
		return true
	case "min":
		return int64(found) >= n
	default:
		return int64(found) == n
	}
}

// ---- Ordered JSON value model (dict order preserved like Python) ----

type JNum string

type JMember struct {
	K string
	V interface{}
}

type JObj struct {
	M []JMember
}

func (o *JObj) Get(k string) (interface{}, bool) {
	for _, m := range o.M {
		if m.K == k {
			return m.V, true
		}
	}
	return nil, false
}

func (o *JObj) Set(k string, v interface{}) {
	for i := range o.M {
		if o.M[i].K == k {
			o.M[i].V = v
			return
		}
	}
	o.M = append(o.M, JMember{K: k, V: v})
}

type JArr []interface{}

// ---- Hand-rolled JSON parser with Python-style errors ----

type jParser struct {
	s   string
	pos int
}

func (p *jParser) fail(msg string, pos int) *xerr {
	line := 1
	lastNL := -1
	for i := 0; i < pos && i < len(p.s); i++ {
		if p.s[i] == '\n' {
			line++
			lastNL = i
		}
	}
	col := pos - lastNL
	return &xerr{
		Class:    "JSONDecodeError",
		Msg:      fmt.Sprintf("%s: line %d column %d (char %d)", msg, line, col, pos),
		JSONMsg:  msg,
		JSONLine: line,
		JSONCol:  col,
		JSONPos:  pos,
	}
}

func (p *jParser) skipWS() {
	for p.pos < len(p.s) {
		switch p.s[p.pos] {
		case ' ', '\t', '\n', '\r':
			p.pos++
		default:
			return
		}
	}
}

func isDigit(c byte) bool { return c >= '0' && c <= '9' }

func (p *jParser) parseValue() (interface{}, *xerr) {
	p.skipWS()
	if p.pos >= len(p.s) {
		return nil, p.fail("Expecting value", p.pos)
	}
	switch c := p.s[p.pos]; {
	case c == '{':
		return p.parseObject()
	case c == '[':
		return p.parseArray()
	case c == '"':
		return p.parseString()
	case c == 't':
		if strings.HasPrefix(p.s[p.pos:], "true") {
			p.pos += 4
			return true, nil
		}
		return nil, p.fail("Expecting value", p.pos)
	case c == 'f':
		if strings.HasPrefix(p.s[p.pos:], "false") {
			p.pos += 5
			return false, nil
		}
		return nil, p.fail("Expecting value", p.pos)
	case c == 'n':
		if strings.HasPrefix(p.s[p.pos:], "null") {
			p.pos += 4
			return nil, nil
		}
		return nil, p.fail("Expecting value", p.pos)
	case c == 'N':
		if strings.HasPrefix(p.s[p.pos:], "NaN") {
			p.pos += 3
			return JNum("NaN"), nil
		}
		return nil, p.fail("Expecting value", p.pos)
	case c == 'I':
		if strings.HasPrefix(p.s[p.pos:], "Infinity") {
			p.pos += 8
			return JNum("Infinity"), nil
		}
		return nil, p.fail("Expecting value", p.pos)
	case c == '-' || isDigit(c):
		return p.parseNumber()
	default:
		return nil, p.fail("Expecting value", p.pos)
	}
}

func (p *jParser) parseObject() (interface{}, *xerr) {
	p.pos++ // '{'
	obj := &JObj{}
	p.skipWS()
	if p.pos < len(p.s) && p.s[p.pos] == '}' {
		p.pos++
		return obj, nil
	}
	for {
		p.skipWS()
		if p.pos >= len(p.s) || p.s[p.pos] != '"' {
			return nil, p.fail("Expecting property name enclosed in double quotes", p.pos)
		}
		kv, err := p.parseString()
		if err != nil {
			return nil, err
		}
		key := kv.(string)
		p.skipWS()
		if p.pos >= len(p.s) || p.s[p.pos] != ':' {
			return nil, p.fail("Expecting ':' delimiter", p.pos)
		}
		p.pos++
		val, err := p.parseValue()
		if err != nil {
			return nil, err
		}
		obj.Set(key, val)
		p.skipWS()
		if p.pos < len(p.s) && p.s[p.pos] == ',' {
			p.pos++
			continue
		}
		if p.pos < len(p.s) && p.s[p.pos] == '}' {
			p.pos++
			return obj, nil
		}
		return nil, p.fail("Expecting ',' delimiter", p.pos)
	}
}

func (p *jParser) parseArray() (interface{}, *xerr) {
	p.pos++ // '['
	arr := JArr{}
	p.skipWS()
	if p.pos < len(p.s) && p.s[p.pos] == ']' {
		p.pos++
		return arr, nil
	}
	for {
		val, err := p.parseValue()
		if err != nil {
			return nil, err
		}
		arr = append(arr, val)
		p.skipWS()
		if p.pos < len(p.s) && p.s[p.pos] == ',' {
			p.pos++
			continue
		}
		if p.pos < len(p.s) && p.s[p.pos] == ']' {
			p.pos++
			return arr, nil
		}
		return nil, p.fail("Expecting ',' delimiter", p.pos)
	}
}

func (p *jParser) readHex4() (int, bool) {
	if p.pos+4 > len(p.s) {
		return 0, false
	}
	v := 0
	for i := 0; i < 4; i++ {
		c := p.s[p.pos+i]
		var d int
		switch {
		case c >= '0' && c <= '9':
			d = int(c - '0')
		case c >= 'a' && c <= 'f':
			d = int(c-'a') + 10
		case c >= 'A' && c <= 'F':
			d = int(c-'A') + 10
		default:
			return 0, false
		}
		v = v*16 + d
	}
	p.pos += 4
	return v, true
}

func (p *jParser) parseString() (interface{}, *xerr) {
	start := p.pos
	p.pos++ // opening quote
	var sb strings.Builder
	for {
		if p.pos >= len(p.s) {
			return nil, p.fail("Unterminated string starting at", start)
		}
		c := p.s[p.pos]
		if c == '"' {
			p.pos++
			return sb.String(), nil
		}
		if c == '\\' {
			escPos := p.pos
			p.pos++
			if p.pos >= len(p.s) {
				return nil, p.fail("Unterminated string starting at", start)
			}
			e := p.s[p.pos]
			p.pos++
			switch e {
			case '"', '\\', '/':
				sb.WriteByte(e)
			case 'b':
				sb.WriteByte(0x08)
			case 'f':
				sb.WriteByte(0x0c)
			case 'n':
				sb.WriteByte('\n')
			case 'r':
				sb.WriteByte('\r')
			case 't':
				sb.WriteByte('\t')
			case 'u':
				cp, ok := p.readHex4()
				if !ok {
					return nil, p.fail(`Invalid \uXXXX escape`, escPos)
				}
				if cp >= 0xD800 && cp <= 0xDBFF {
					combined := false
					if p.pos+1 < len(p.s) && p.s[p.pos] == '\\' && p.s[p.pos+1] == 'u' {
						save := p.pos
						p.pos += 2
						if lo, ok2 := p.readHex4(); ok2 && lo >= 0xDC00 && lo <= 0xDFFF {
							cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)
							combined = true
						} else {
							p.pos = save
						}
					}
					if combined {
						sb.WriteRune(rune(cp))
					} else {
						sb.WriteRune(0xFFFD)
					}
				} else if cp >= 0xDC00 && cp <= 0xDFFF {
					sb.WriteRune(0xFFFD)
				} else {
					sb.WriteRune(rune(cp))
				}
			default:
				return nil, p.fail(`Invalid \escape`, escPos)
			}
			continue
		}
		if c < 0x20 {
			return nil, p.fail("Invalid control character at", p.pos)
		}
		sb.WriteByte(c)
		p.pos++
	}
}

func (p *jParser) parseNumber() (interface{}, *xerr) {
	start := p.pos
	if strings.HasPrefix(p.s[p.pos:], "-Infinity") {
		p.pos += 9
		return JNum("-Infinity"), nil
	}
	i := p.pos
	if i < len(p.s) && p.s[i] == '-' {
		i++
	}
	intDigits := 0
	if i < len(p.s) && p.s[i] == '0' {
		i++
		intDigits = 1
	} else if i < len(p.s) && p.s[i] >= '1' && p.s[i] <= '9' {
		for i < len(p.s) && isDigit(p.s[i]) {
			i++
			intDigits++
		}
	}
	if intDigits == 0 {
		return nil, p.fail("Expecting value", start)
	}
	isFloat := false
	if i < len(p.s) && p.s[i] == '.' && i+1 < len(p.s) && isDigit(p.s[i+1]) {
		isFloat = true
		i++
		for i < len(p.s) && isDigit(p.s[i]) {
			i++
		}
	}
	if i < len(p.s) && (p.s[i] == 'e' || p.s[i] == 'E') {
		j := i + 1
		if j < len(p.s) && (p.s[j] == '+' || p.s[j] == '-') {
			j++
		}
		if j < len(p.s) && isDigit(p.s[j]) {
			isFloat = true
			i = j
			for i < len(p.s) && isDigit(p.s[i]) {
				i++
			}
		}
	}
	tok := p.s[start:i]
	p.pos = i
	if !isFloat {
		if tok == "-0" {
			tok = "0"
		}
		return JNum(tok), nil
	}
	f, _ := strconv.ParseFloat(tok, 64)
	return JNum(pyReprFloat(f)), nil
}

// parseJSONDoc parses a whole JSON document like Python json.loads.
func parseJSONDoc(text string) (interface{}, *xerr) {
	p := &jParser{s: text}
	v, err := p.parseValue()
	if err != nil {
		return nil, err
	}
	p.skipWS()
	if p.pos < len(p.s) {
		return nil, p.fail("Extra data", p.pos)
	}
	return v, nil
}

// ---- JSON encoder (Python dumps style) ----

// pyEncStr quotes a string like json.dumps(..., ensure_ascii=False).
func pyEncStr(s string) string {
	var sb strings.Builder
	sb.WriteByte('"')
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch c {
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
		case 0x08:
			sb.WriteString(`\b`)
		case 0x0c:
			sb.WriteString(`\f`)
		default:
			if c < 0x20 {
				fmt.Fprintf(&sb, `\u%04x`, c)
			} else {
				sb.WriteByte(c)
			}
		}
	}
	sb.WriteByte('"')
	return sb.String()
}

func encJSON(v interface{}, indent string, pretty bool) string {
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
	case *JObj:
		if len(t.M) == 0 {
			return "{}"
		}
		inner := indent + "  "
		parts := make([]string, len(t.M))
		for i, m := range t.M {
			prefix := ""
			if pretty {
				prefix = inner
			}
			parts[i] = prefix + pyEncStr(m.K) + ": " + encJSON(m.V, inner, pretty)
		}
		if pretty {
			return "{\n" + strings.Join(parts, ",\n") + "\n" + indent + "}"
		}
		return "{" + strings.Join(parts, ", ") + "}"
	case JArr:
		if len(t) == 0 {
			return "[]"
		}
		inner := indent + "  "
		parts := make([]string, len(t))
		for i, el := range t {
			prefix := ""
			if pretty {
				prefix = inner
			}
			parts[i] = prefix + encJSON(el, inner, pretty)
		}
		if pretty {
			return "[\n" + strings.Join(parts, ",\n") + "\n" + indent + "]"
		}
		return "[" + strings.Join(parts, ", ") + "]"
	}
	return "null"
}

func dumpsIndent2(v interface{}) string { return encJSON(v, "", true) }
func encCompact(v interface{}) string   { return encJSON(v, "", false) }

// ---- Newline helpers (mirror incumbent dominant_nl / to_file_nl) ----

func dominantNL(text string) string {
	if strings.Contains(text, "\r\n") {
		return "\r\n"
	}
	return "\n"
}

func toNL(frag, nl string) string {
	// Effective target: CRLF only when nl is CRLF, else LF (matches the
	// previous three-pass ReplaceAll chain for every nl value).
	target := "\n"
	if nl == "\r\n" {
		target = "\r\n"
	}
	if target == "\n" && strings.IndexByte(frag, '\r') < 0 {
		return frag
	}
	if target == "\r\n" && strings.IndexByte(frag, '\n') < 0 && strings.IndexByte(frag, '\r') < 0 {
		return frag
	}
	var b strings.Builder
	b.Grow(len(frag) + 16)
	for i := 0; i < len(frag); i++ {
		switch frag[i] {
		case '\r':
			if i+1 < len(frag) && frag[i+1] == '\n' {
				i++
			}
			b.WriteString(target)
		case '\n':
			b.WriteString(target)
		default:
			b.WriteByte(frag[i])
		}
	}
	return b.String()
}

// ---- Python splitlines ----

func splitlinesPy(text string) []string {
	var out []string
	start := 0
	i := 0
	n := len(text)
	for i < n {
		c := text[i]
		if c < 0x80 {
			if c == '\n' || c == '\v' || c == '\f' || c == 0x1c || c == 0x1d || c == 0x1e {
				out = append(out, text[start:i])
				i++
				start = i
				continue
			}
			if c == '\r' {
				out = append(out, text[start:i])
				i++
				if i < n && text[i] == '\n' {
					i++
				}
				start = i
				continue
			}
			i++
			continue
		}
		r, size := utf8.DecodeRuneInString(text[i:])
		if r == 0x85 || r == 0x2028 || r == 0x2029 {
			out = append(out, text[start:i])
			i += size
			start = i
			continue
		}
		i += size
	}
	if start < n {
		out = append(out, text[start:])
	}
	return out
}

// linesKeepEnds splits after each '\n' (input should be LF-normalized).
func linesKeepEnds(text string) []string {
	if text == "" {
		return nil
	}
	out := make([]string, 0, strings.Count(text, "\n")+1)
	start := 0
	for {
		i := strings.IndexByte(text[start:], '\n')
		if i < 0 {
			break
		}
		end := start + i + 1
		out = append(out, text[start:end])
		start = end
	}
	if start < len(text) {
		out = append(out, text[start:])
	}
	return out
}

// ---- File helpers ----

func stripBOMStr(s string) string {
	return strings.TrimPrefix(s, string(bomBytes))
}

// ---- Uniform encoding extension v2 ----

type fileEnc int

const (
	encUTF8 fileEnc = iota
	encUTF16LE
	encUTF16BE
	encLatin1
)

var utf16LEBOM = []byte{0xFF, 0xFE}
var utf16BEBOM = []byte{0xFE, 0xFF}

func sniffEnc(raw []byte) fileEnc {
	switch {
	case bytes.HasPrefix(raw, utf16LEBOM):
		return encUTF16LE
	case bytes.HasPrefix(raw, utf16BEBOM):
		return encUTF16BE
	case bytes.HasPrefix(raw, bomBytes):
		return encUTF8
	case utf8.Valid(raw):
		return encUTF8
	}
	lim := 8192
	if len(raw) < lim {
		lim = len(raw)
	}
	if bytes.IndexByte(raw[:lim], 0) >= 0 {
		return encUTF8
	}
	return encLatin1
}

func decodeLatin1(raw []byte) string {
	runes := make([]rune, len(raw))
	for i, b := range raw {
		runes[i] = rune(b)
	}
	return string(runes)
}

func canEncodeLatin1(text string) bool {
	for _, r := range text {
		if r > 0xFF {
			return false
		}
	}
	return true
}

func encodeLatin1Strict(text string) ([]byte, bool) {
	out := make([]byte, 0, len(text))
	for _, r := range text {
		if r > 0xFF {
			return nil, false
		}
		out = append(out, byte(r))
	}
	return out, true
}

func hasAnyBOM(raw []byte) bool {
	return bytes.HasPrefix(raw, bomBytes) || bytes.HasPrefix(raw, utf16LEBOM) || bytes.HasPrefix(raw, utf16BEBOM)
}

func boolLower(b bool) string {
	if b {
		return "true"
	}
	return "false"
}

func decodeUTF16Strict(raw []byte, enc fileEnc) (string, bool) {
	body := raw[2:]
	if len(body)%2 != 0 {
		return "", false
	}
	units := make([]uint16, 0, len(body)/2)
	for i := 0; i+1 < len(body); i += 2 {
		if enc == encUTF16LE {
			units = append(units, uint16(body[i])|uint16(body[i+1])<<8)
		} else {
			units = append(units, uint16(body[i])<<8|uint16(body[i+1]))
		}
	}
	for i := 0; i < len(units); {
		u := units[i]
		if u >= 0xD800 && u <= 0xDBFF {
			if i+1 >= len(units) || units[i+1] < 0xDC00 || units[i+1] > 0xDFFF {
				return "", false
			}
			i += 2
			continue
		}
		if u >= 0xDC00 && u <= 0xDFFF {
			return "", false
		}
		i++
	}
	return string(utf16.Decode(units)), true
}

func tryDecodeRaw(raw []byte, enc fileEnc) (string, bool) {
	if enc == encUTF16LE || enc == encUTF16BE {
		if len(raw) < 2 {
			return "", false
		}
		return decodeUTF16Strict(raw, enc)
	}
	if enc == encLatin1 {
		return decodeLatin1(raw), true
	}
	body := bytes.TrimPrefix(raw, bomBytes)
	if !utf8.Valid(body) {
		return "", false
	}
	return string(body), true
}

func encodeText(text string, enc fileEnc) []byte {
	switch enc {
	case encUTF16LE:
		units := utf16.Encode([]rune(text))
		out := make([]byte, 0, 2+len(units)*2)
		out = append(out, utf16LEBOM...)
		for _, u := range units {
			out = append(out, byte(u), byte(u>>8))
		}
		return out
	case encUTF16BE:
		units := utf16.Encode([]rune(text))
		out := make([]byte, 0, 2+len(units)*2)
		out = append(out, utf16BEBOM...)
		for _, u := range units {
			out = append(out, byte(u>>8), byte(u))
		}
		return out
	case encLatin1:
		b, ok := encodeLatin1Strict(text)
		if !ok {
			return nil
		}
		return b
	default:
		return []byte(text)
	}
}

func tryEncodeText(text string, enc fileEnc) ([]byte, bool) {
	if enc == encLatin1 {
		return encodeLatin1Strict(text)
	}
	return encodeText(text, enc), true
}

func decodeStrict(path string, raw []byte) (string, fileEnc, *xerr) {
	enc := sniffEnc(raw)
	if enc == encUTF16LE || enc == encUTF16BE {
		text, ok := decodeUTF16Strict(raw, enc)
		if !ok {
			return "", enc, opErr(fmt.Sprintf("%s: cannot decode as utf-16 text", path))
		}
		if strings.ContainsRune(text, '\x00') {
			return "", enc, opErr(fmt.Sprintf("%s: binary file (refusing to decode as text)", path))
		}
		return text, enc, nil
	}
	if enc == encLatin1 {
		return decodeLatin1(raw), enc, nil
	}
	lim := 8192
	if len(raw) < lim {
		lim = len(raw)
	}
	if bytes.IndexByte(raw[:lim], 0) >= 0 {
		return "", enc, opErr(fmt.Sprintf("%s: binary file (refusing to decode as text)", path))
	}
	body := bytes.TrimPrefix(raw, bomBytes)
	if !utf8.Valid(body) {
		return "", enc, opErr(fmt.Sprintf("%s: cannot decode as utf-8 text", path))
	}
	return string(body), enc, nil
}

func readTextEnc(path string) (string, []byte, fileEnc, *xerr) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return "", nil, encUTF8, osify(path, err)
	}
	text, enc, derr := decodeStrict(path, raw)
	if derr != nil {
		return "", raw, enc, derr
	}
	return text, raw, enc, nil
}

func readText(path string) (string, []byte, *xerr) {
	text, raw, _, err := readTextEnc(path)
	return text, raw, err
}

func fragText(path string) (string, *xerr) {
	text, _, _, err := readTextEnc(path)
	return text, err
}

func sha256Hex(raw []byte) string {
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

var kernel32DLL = syscall.NewLazyDLL("kernel32.dll")
var procGetFileInformationByHandle = kernel32DLL.NewProc("GetFileInformationByHandle")

type byHandleFileInformation struct {
	FileAttributes     uint32
	CreationTime       syscall.Filetime
	LastAccessTime     syscall.Filetime
	LastWriteTime      syscall.Filetime
	VolumeSerialNumber uint32
	FileSizeHigh       uint32
	FileSizeLow        uint32
	NumberOfLinks      uint32
	FileIndexHigh      uint32
	FileIndexLow       uint32
}

func fileLinkCount(path string) (uint32, bool) {
	f, err := os.OpenFile(path, os.O_RDONLY, 0)
	if err != nil {
		return 0, false
	}
	defer f.Close()
	var info byHandleFileInformation
	r1, _, _ := procGetFileInformationByHandle.Call(uintptr(f.Fd()), uintptr(unsafe.Pointer(&info)))
	if r1 == 0 {
		return 0, false
	}
	return info.NumberOfLinks, true
}

func isJSONPath(path string) bool {
	return strings.HasSuffix(strings.ToLower(path), ".json")
}

func checkJSON(path, text string) *xerr {
	if !isJSONPath(path) {
		return nil
	}
	if _, err := parseJSONDoc(text); err == nil {
		return nil
	} else {
		if _, err2 := parseJSONDoc(stripJSONC(text)); err2 == nil {
			return nil
		}
		return err
	}
}

func stripJSONC(s string) string {
	var b strings.Builder
	b.Grow(len(s))
	i := 0
	for i < len(s) {
		c := s[i]
		if c == '"' {
			b.WriteByte(c)
			i++
			for i < len(s) {
				b.WriteByte(s[i])
				if s[i] == '\\' && i+1 < len(s) {
					i++
					b.WriteByte(s[i])
					i++
					continue
				}
				if s[i] == '"' {
					i++
					break
				}
				i++
			}
			continue
		}
		if c == '/' && i+1 < len(s) && s[i+1] == '/' {
			b.WriteByte(' ')
			for i < len(s) && s[i] != '\n' {
				i++
			}
			continue
		}
		if c == '/' && i+1 < len(s) && s[i+1] == '*' {
			b.WriteByte(' ')
			i += 2
			for i < len(s) {
				if s[i] == '\n' {
					b.WriteByte('\n')
					i++
					continue
				}
				if s[i] == '*' && i+1 < len(s) && s[i+1] == '/' {
					i += 2
					break
				}
				i++
			}
			continue
		}
		if c == ',' {
			j := i + 1
			for j < len(s) {
				if s[j] == ' ' || s[j] == '\t' || s[j] == '\n' || s[j] == '\r' {
					j++
					continue
				}
				if s[j] == '/' && j+1 < len(s) && s[j+1] == '/' {
					for j < len(s) && s[j] != '\n' {
						j++
					}
					continue
				}
				if s[j] == '/' && j+1 < len(s) && s[j+1] == '*' {
					j += 2
					for j < len(s) && !(s[j] == '*' && j+1 < len(s) && s[j+1] == '/') {
						j++
					}
					if j < len(s) {
						j += 2
					}
					continue
				}
				break
			}
			if j < len(s) && (s[j] == '}' || s[j] == ']') {
				i++
				continue
			}
			b.WriteByte(c)
			i++
			continue
		}
		b.WriteByte(c)
		i++
	}
	return b.String()
}

func jsoncSkipWS(s string, pos int) int {
	for pos < len(s) {
		switch {
		case s[pos] == ' ' || s[pos] == '\t' || s[pos] == '\n' || s[pos] == '\r':
			pos++
		case s[pos] == '/' && pos+1 < len(s) && s[pos+1] == '/':
			for pos < len(s) && s[pos] != '\n' {
				pos++
			}
		case s[pos] == '/' && pos+1 < len(s) && s[pos+1] == '*':
			pos += 2
			for pos < len(s) && !(s[pos] == '*' && pos+1 < len(s) && s[pos+1] == '/') {
				pos++
			}
			if pos < len(s) {
				pos += 2
			}
		default:
			return pos
		}
	}
	return pos
}

func scanJSONCValueEnd(s string, pos int) (int, bool) {
	pos = jsoncSkipWS(s, pos)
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
			if ch == '/' && pos+1 < len(s) && s[pos+1] == '/' {
				for pos < len(s) && s[pos] != '\n' {
					pos++
				}
				continue
			}
			if ch == '/' && pos+1 < len(s) && s[pos+1] == '*' {
				pos += 2
				closed := false
				for pos < len(s) {
					if s[pos] == '*' && pos+1 < len(s) && s[pos+1] == '/' {
						pos += 2
						closed = true
						break
					}
					pos++
				}
				if !closed {
					return 0, false
				}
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
			if ch == '/' && pos+1 < len(s) && (s[pos+1] == '/' || s[pos+1] == '*') {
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

func findJSONCValueSpan(s string, keys []string) (int, int, bool) {
	pos := jsoncSkipWS(s, 0)
	for segIdx, key := range keys {
		pos = jsoncSkipWS(s, pos)
		if pos >= len(s) || s[pos] != '{' {
			return 0, 0, false
		}
		pos++
		pos = jsoncSkipWS(s, pos)
		if pos < len(s) && s[pos] == '}' {
			return 0, 0, false
		}
		foundStart, foundEnd := -1, -1
		for {
			pos = jsoncSkipWS(s, pos)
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
			pos = jsoncSkipWS(s, pos)
			if pos >= len(s) || s[pos] != ':' {
				return 0, 0, false
			}
			pos++
			pos = jsoncSkipWS(s, pos)
			vStart := pos
			vEnd, ok := scanJSONCValueEnd(s, vStart)
			if !ok {
				return 0, 0, false
			}
			if keyStr == key {
				foundStart, foundEnd = vStart, vEnd
			}
			pos = jsoncSkipWS(s, vEnd)
			if pos < len(s) && s[pos] == ',' {
				pos++
				pos = jsoncSkipWS(s, pos)
				if pos < len(s) && s[pos] == '}' {
					pos++
					break
				}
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

func jsonKeyExists(obj *JObj, keys []string) bool {
	curObj := obj
	for i, k := range keys {
		v, has := curObj.Get(k)
		if !has {
			return false
		}
		if i == len(keys)-1 {
			return true
		}
		no, ok := v.(*JObj)
		if !ok {
			return false
		}
		curObj = no
	}
	return len(keys) > 0
}

func candHexes(raw []byte, current string, enc fileEnc) []string {
	var out []string
	if raw != nil {
		out = append(out, sha256Hex(raw))
	}
	if b, ok := tryEncodeText(current, enc); ok {
		out = append(out, sha256Hex(b))
	}
	return out
}

func first12(cands []string) string {
	if len(cands) == 0 {
		return sha256Hex(nil)[:12]
	}
	return cands[0][:12]
}

// guardCore mirrors guard_hash_op (serve/batch style message).
func guardCore(path string, cands []string, expect interface{}) *xerr {
	if !pyTruthy(expect) {
		return nil
	}
	expStr := pyStr(expect)
	want := strings.ToLower(expStr)
	for _, hexv := range cands {
		if strings.HasPrefix(hexv, want) {
			return nil
		}
	}
	return opErr(fmt.Sprintf("hash guard failed for %s (expected %s, actual %s)",
		path, expStr, first12(cands)))
}

// cliGuard mirrors guard_hash (CLI style message text, without fail prefix).
func cliGuard(path string, cands []string, expect string) (string, bool) {
	if expect == "" {
		return "", false
	}
	want := strings.ToLower(expect)
	for _, hexv := range cands {
		if strings.HasPrefix(hexv, want) {
			return "", false
		}
	}
	return fmt.Sprintf("%s: hash guard failed (expected prefix %s, actual %s); file untouched",
		path, expect, first12(cands)), true
}

// guardCoreE is guardCore with lazy candidate hashing: no sha256 is computed
// when no hash guard was requested.
func guardCoreE(path string, raw []byte, current string, enc fileEnc, expect interface{}) *xerr {
	if !pyTruthy(expect) {
		return nil
	}
	return guardCore(path, candHexes(raw, current, enc), expect)
}

// cliGuardE is cliGuard with lazy candidate hashing (see guardCoreE).
func cliGuardE(path string, raw []byte, current string, enc fileEnc, expect string) (string, bool) {
	if expect == "" {
		return "", false
	}
	return cliGuard(path, candHexes(raw, current, enc), expect)
}

func hasExoticBreaks(b []byte) bool {
	if bytes.IndexAny(b, "\v\f\x1c\x1d\x1e") >= 0 {
		return true
	}
	if bytes.Contains(b, []byte{0xC2, 0x85}) {
		return true
	}
	if bytes.Contains(b, []byte{0xE2, 0x80, 0xA8}) || bytes.Contains(b, []byte{0xE2, 0x80, 0xA9}) {
		return true
	}
	return false
}

func countBreaksNL(b []byte) int {
	return bytes.Count(b, []byte{'\n'}) + bytes.Count(b, []byte{'\r'}) - bytes.Count(b, []byte{'\r', '\n'})
}

func lineSpanNL(b []byte, start int) (int, int) {
	n1 := bytes.IndexByte(b[start:], '\n')
	limit := len(b)
	if n1 >= 0 {
		limit = start + n1
	}
	r1 := bytes.IndexByte(b[start:limit], '\r')
	term := -1
	termByte := byte(0)
	switch {
	case n1 >= 0 && r1 >= 0:
		if r1 < n1 {
			term, termByte = r1, '\r'
		} else {
			term, termByte = n1, '\n'
		}
	case n1 >= 0:
		term, termByte = n1, '\n'
	case r1 >= 0:
		term, termByte = r1, '\r'
	}
	if term < 0 {
		return len(b), len(b)
	}
	ce := start + term
	ns := ce + 1
	if termByte == '\r' && ns < len(b) && b[ns] == '\n' {
		ns++
	}
	return ce, ns
}

func offsetAfterBreaksNL(b []byte, count int) int {
	return offsetAfterBreaksNLFrom(b, 0, count)
}

func offsetAfterBreaksNLFrom(b []byte, from int, count int) int {
	pos := from
	remaining := count
	var prevLast byte
	hasPrev := false
	for remaining > 0 && pos < len(b) {
		blockEnd := pos + 1<<20
		if blockEnd > len(b) {
			blockEnd = len(b)
		}
		bc := countBreaksNL(b[pos:blockEnd])
		if hasPrev && prevLast == '\r' && b[pos] == '\n' {
			bc--
		}
		if bc < remaining {
			remaining -= bc
			prevLast = b[blockEnd-1]
			hasPrev = true
			pos = blockEnd
			continue
		}
		for remaining > 0 && pos < len(b) {
			_, ns := lineSpanNL(b, pos)
			if ns <= pos {
				return pos
			}
			pos = ns
			remaining--
		}
		return pos
	}
	return pos
}

func totalLinesNL(b []byte) int {
	if len(b) == 0 {
		return 0
	}
	n := countBreaksNL(b)
	last := b[len(b)-1]
	if last != '\n' && last != '\r' {
		n++
	}
	return n
}

type nlCursor struct {
	body      []byte
	countedTo int
	breaks    int
	lineStart int
}

func (c *nlCursor) advance(hit int) (int, int, int, int) {
	c.breaks += countBreaksNL(c.body[c.countedTo:hit])
	c.countedTo = hit
	lineNo := c.breaks + 1
	ls := c.lineStart
	end := hit
	for {
		lo := end - 65536
		if lo < ls {
			lo = ls
		}
		seg := c.body[lo:end]
		cand := -1
		if i := bytes.LastIndexByte(seg, '\n'); i >= 0 {
			cand = lo + i + 1
		}
		if i := bytes.LastIndexByte(seg, '\r'); i >= 0 && lo+i+1 > cand {
			cand = lo + i + 1
		}
		if cand >= 0 {
			ls = cand
			break
		}
		if lo <= ls {
			break
		}
		end = lo
	}
	c.lineStart = ls
	ce, ns := lineSpanNL(c.body, ls)
	return lineNo, ls, ce, ns
}

// ---- Core run ----

func pyReprList(items []string) string {
	parts := make([]string, len(items))
	for i, s := range items {
		parts[i] = pyReprStr(s)
	}
	return "[" + strings.Join(parts, ", ") + "]"
}

// ---- Cross-process per-file locks (OS-released, byte locks in %TEMP%\forgers-locks) ----

var (
	procLockFileEx   = kernel32DLL.NewProc("LockFileEx")
	procUnlockFileEx = kernel32DLL.NewProc("UnlockFileEx")
)

const lockfileExclusiveLock = 0x00000002

// lockOffset maps an absolute target path to a byte offset in the shared lock
// file via sha256. Distinct paths colliding on an offset only share a mutex.
func lockOffset(target string) (uint64, *xerr) {
	abs, err := filepath.Abs(target)
	if err != nil {
		return 0, osify(target, err)
	}
	abs = filepath.Clean(abs)
	if runtime.GOOS == "windows" {
		abs = strings.ToLower(abs)
	}
	sum := sha256.Sum256([]byte(abs))
	return binary.LittleEndian.Uint64(sum[:8]) & 0x7fffffffffffffff, nil
}

func lockFilePath() (string, *xerr) {
	dir := os.Getenv("TEMP")
	if dir == "" {
		dir = os.TempDir()
	}
	ldir := filepath.Join(dir, "forgers-locks")
	if err := os.MkdirAll(ldir, 0777); err != nil {
		return "", osify(ldir, err)
	}
	return filepath.Join(ldir, "forgers.lock"), nil
}

func lockCall(f *os.File, off uint64, unlock bool) (uintptr, error) {
	var ol syscall.Overlapped
	ol.Offset = uint32(off & 0xffffffff)
	ol.OffsetHigh = uint32(off >> 32)
	if unlock {
		r1, _, e1 := procUnlockFileEx.Call(uintptr(f.Fd()), 0, 1, 0, uintptr(unsafe.Pointer(&ol)))
		return r1, e1
	}
	r1, _, e1 := procLockFileEx.Call(uintptr(f.Fd()), lockfileExclusiveLock, 0, 1, 0, uintptr(unsafe.Pointer(&ol)))
	return r1, e1
}

// lockPaths takes exclusive OS byte locks in one sidecar for every distinct
// target, in sorted byte-offset order to avoid deadlocks. The OS releases the
// locks if the process dies; the returned func unlocks and closes the handle.
func lockPaths(targets []string) (func(), *xerr) {
	seen := map[uint64]bool{}
	var offs []uint64
	for _, t := range targets {
		if t == "" {
			continue
		}
		off, lerr := lockOffset(t)
		if lerr != nil {
			return nil, lerr
		}
		if !seen[off] {
			seen[off] = true
			offs = append(offs, off)
		}
	}
	if len(offs) == 0 {
		return func() {}, nil
	}
	sort.Slice(offs, func(i, j int) bool { return offs[i] < offs[j] })
	lp, lerr := lockFilePath()
	if lerr != nil {
		return nil, lerr
	}
	f, err := os.OpenFile(lp, os.O_CREATE|os.O_RDWR, 0666)
	if err != nil {
		return nil, osify(lp, err)
	}
	held := make([]uint64, 0, len(offs))
	release := func() {
		for i := len(held) - 1; i >= 0; i-- {
			lockCall(f, held[i], true)
		}
		f.Close()
	}
	for _, off := range offs {
		r1, e1 := lockCall(f, off, false)
		if r1 == 0 {
			release()
			if e1 != nil && e1 != syscall.Errno(0) {
				return nil, opErr(fmt.Sprintf("lock failed for %s: %v", lp, e1))
			}
			return nil, opErr(fmt.Sprintf("lock failed for %s", lp))
		}
		held = append(held, off)
	}
	return release, nil
}
