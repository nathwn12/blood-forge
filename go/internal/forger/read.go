package forger

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"strings"
	"unicode/utf8"
)

// ---- Slice helpers with Python semantics ----

func pySlice(ls []string, start, end int64) []string {
	L := int64(len(ls))
	if end < 0 {
		end += L
	}
	if start < 0 {
		start += L
	}
	if start < 0 {
		start = 0
	}
	if end < 0 {
		end = 0
	}
	if start > L {
		start = L
	}
	if end > L {
		end = L
	}
	if start >= end {
		return nil
	}
	return ls[start:end]
}

func linesRangeStr(s string, lineCount int) (int64, int64, *xerr) {
	idx := strings.Index(s, "-")
	a, b := s, ""
	if idx >= 0 {
		a = s[:idx]
		b = s[idx+1:]
	}
	start := int64(1)
	if strings.TrimSpace(a) != "" {
		cs, ok := pyParseInt(a)
		if !ok {
			return 0, 0, valErr(intLitMsg(a))
		}
		start = clampParseInt64(cs)
		if start < 1 {
			start = 1
		}
	}
	end := int64(lineCount)
	if strings.TrimSpace(b) != "" {
		cs, ok := pyParseInt(b)
		if !ok {
			return 0, 0, valErr(intLitMsg(b))
		}
		end = clampParseInt64(cs)
	}
	return start - 1, end, nil
}

func linesRange(linesV interface{}, lineCount int) (int64, int64, *xerr) {
	if s, ok := linesV.(string); ok {
		return linesRangeStr(s, lineCount)
	}
	if arr, ok := linesV.(JArr); ok && len(arr) > 0 {
		start := int64(1)
		if arr[0] != nil {
			av, err := pyIntValue(arr[0])
			if err != nil {
				return 0, 0, err
			}
			start = av
			if start < 1 {
				start = 1
			}
		}
		end := int64(lineCount)
		if len(arr) > 1 && arr[1] != nil {
			bv, err := pyIntValue(arr[1])
			if err != nil {
				return 0, 0, err
			}
			end = bv
		}
		return start - 1, end, nil
	}
	return linesRangeStr(pyStr(linesV), lineCount)
}

func hasNUL(b []byte) bool { return bytes.IndexByte(b, 0) >= 0 }

func truncRunes(s string, n int) string {
	c := utf8.RuneCountInString(s)
	if c <= n {
		return s
	}
	r := []rune(s)
	if len(r) > n {
		r = r[:n]
	}
	return string(r)
}

func elideLine(s string) string {
	if len(s) <= 200 {
		return s
	}
	r := []rune(s)
	if len(r) <= 200 {
		return s
	}
	return string(r[:200]) + fmt.Sprintf("...[+%d chars]", len(r)-200)
}

// ---- Core read / grep / hash / check ----

func coreRead(path string, headV, tailV, linesV interface{}, full bool) (string, *xerr) {
	if out, handled := streamCoreRead(path, headV, tailV, linesV, full); handled {
		return out, nil
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return "", osify(path, err)
	}
	text, _, derr := decodeStrict(path, raw)
	if derr != nil {
		return "", derr
	}
	return sliceReadText(text, headV, tailV, linesV, full)
}

// ---- Streaming windowed read (UTF-8 tier only) ----
//
// Windowed reads (head / positive lines range / tail) stream or seek so cost
// is proportional to the window, not the file. Any file outside the plain
// UTF-8 tier (UTF-16, Latin-1, binary) or with invalid UTF-8 inside the
// consumed bytes falls back to the whole-file path above, which reproduces
// the exact decoding tiers and errors. Invalid bytes located only after the
// requested window are not consumed (window-proportional cost).

type streamLineScanner struct {
	r         *bufio.Reader
	invalid   bool
	exhausted bool
}

// next returns the next line without its boundary, with the same boundary
// set as splitlinesPy. ok is false at end of input.
func (s *streamLineScanner) next() (string, bool) {
	if s.exhausted {
		return "", false
	}
	var buf []byte
	for {
		b, err := s.r.ReadByte()
		if err != nil {
			s.exhausted = true
			if len(buf) == 0 {
				return "", false
			}
			return string(buf), true
		}
		if b < 0x80 {
			switch b {
			case '\n', '\v', '\f', 0x1c, 0x1d, 0x1e:
				return string(buf), true
			case '\r':
				if nb, e2 := s.r.ReadByte(); e2 == nil && nb != '\n' {
					s.r.UnreadByte()
				}
				return string(buf), true
			default:
				buf = append(buf, b)
			}
			continue
		}
		s.r.UnreadByte()
		rn, size, rerr := s.r.ReadRune()
		if rerr != nil {
			s.exhausted = true
			if len(buf) == 0 {
				return "", false
			}
			return string(buf), true
		}
		if rn == utf8.RuneError && size == 1 {
			s.invalid = true
			return "", false
		}
		if rn == 0x85 || rn == 0x2028 || rn == 0x2029 {
			return string(buf), true
		}
		var tmp [utf8.UTFMax]byte
		m := utf8.EncodeRune(tmp[:], rn)
		buf = append(buf, tmp[:m]...)
	}
}

// streamHeaderOK reads the 8KB guard/sniff header and reports the BOM strip
// length when the file is plain UTF-8 tier with no NUL in the header.
// ok=false means the caller must fall back to the whole-file path.
func streamHeaderOK(f *os.File) (int64, bool) {
	hdr := make([]byte, 8192)
	n, _ := io.ReadFull(f, hdr)
	hdr = hdr[:n]
	if bytes.HasPrefix(hdr, utf16LEBOM) || bytes.HasPrefix(hdr, utf16BEBOM) {
		return 0, false
	}
	if bytes.IndexByte(hdr, 0) >= 0 {
		return 0, false
	}
	var strip int64
	body := hdr
	if bytes.HasPrefix(hdr, bomBytes) {
		body = hdr[len(bomBytes):]
		strip = int64(len(bomBytes))
	}
	if !utf8.Valid(body) {
		return 0, false
	}
	return strip, true
}

// streamLinesWindow parses a positive, fully-bounded lines window (1-based
// inclusive). ok=false means fall back (unbounded/negative/exotic forms).
func streamLinesWindow(linesV interface{}) (int64, int64, bool) {
	if s, ok := linesV.(string); ok {
		idx := strings.Index(s, "-")
		if idx < 0 {
			return 0, 0, false
		}
		aStr, bStr := s[:idx], s[idx+1:]
		if strings.TrimSpace(bStr) == "" {
			return 0, 0, false
		}
		start := int64(1)
		if strings.TrimSpace(aStr) != "" {
			cs, ok := pyParseInt(aStr)
			if !ok {
				return 0, 0, false
			}
			start = clampParseInt64(cs)
			if start < 1 {
				start = 1
			}
		}
		cs, ok := pyParseInt(bStr)
		if !ok {
			return 0, 0, false
		}
		end := clampParseInt64(cs)
		if end < 0 {
			return 0, 0, false
		}
		return start, end, true
	}
	if arr, ok := linesV.(JArr); ok && len(arr) >= 2 && arr[0] != nil && arr[1] != nil {
		av, err := pyIntValue(arr[0])
		if err != nil {
			return 0, 0, false
		}
		bv, err := pyIntValue(arr[1])
		if err != nil {
			return 0, 0, false
		}
		if av < 1 || bv < 0 {
			return 0, 0, false
		}
		return av, bv, true
	}
	return 0, 0, false
}

func streamTail(f *os.File, strip int64, n int64, full bool) (string, bool) {
	fi, err := f.Stat()
	if err != nil {
		return "", false
	}
	size := fi.Size()
	if size == 0 {
		return "", true
	}
	segStart := size
	var ls []string
	for {
		segStart -= 65536
		if segStart < 0 {
			segStart = 0
		}
		seg := make([]byte, size-segStart)
		if _, rerr := f.ReadAt(seg, segStart); rerr != nil {
			return "", false
		}
		body := seg
		if segStart == 0 && strip > 0 {
			body = seg[strip:]
		}
		if !utf8.Valid(body) {
			return "", false
		}
		ls = splitlinesPy(string(body))
		if segStart == 0 || int64(len(ls)) > n+1 {
			break
		}
	}
	if segStart > 0 {
		ls = ls[1:]
	}
	if int64(len(ls)) > n {
		ls = ls[int64(len(ls))-n:]
	}
	if len(ls) == 0 {
		return "", true
	}
	if !full {
		for i := range ls {
			ls[i] = elideLine(ls[i])
		}
	}
	return strings.Join(ls, "\n") + "\n", true
}

func streamCoreRead(path string, headV, tailV, linesV interface{}, full bool) (string, bool) {
	var start1, end1 int64
	tailMode := false
	var tailN int64
	if pyTruthy(linesV) {
		s, e, ok := streamLinesWindow(linesV)
		if !ok {
			return "", false
		}
		start1, end1 = s, e
	} else if headV != nil {
		h, herr := pyIntValue(headV)
		if herr != nil || h < 0 {
			return "", false
		}
		start1, end1 = 1, h
	} else if tailV != nil {
		n, terr := pyIntValue(tailV)
		if terr != nil || n <= 0 {
			return "", false
		}
		tailMode = true
		tailN = n
	} else {
		return "", false
	}
	f, err := os.Open(path)
	if err != nil {
		return "", false
	}
	defer f.Close()
	strip, ok := streamHeaderOK(f)
	if !ok {
		return "", false
	}
	if tailMode {
		return streamTail(f, strip, tailN, full)
	}
	if _, serr := f.Seek(strip, io.SeekStart); serr != nil {
		return "", false
	}
	if start1 > 1000 {
		if out, ok := streamReadWindowChunked(f, strip, start1, end1, full); ok {
			return out, true
		}
		if _, serr := f.Seek(strip, io.SeekStart); serr != nil {
			return "", false
		}
	}
	sc := &streamLineScanner{r: bufio.NewReaderSize(f, 32768)}
	var out []string
	for idx := int64(1); idx <= end1; idx++ {
		line, has := sc.next()
		if sc.invalid {
			return "", false
		}
		if !has {
			break
		}
		if idx >= start1 {
			out = append(out, line)
		}
	}
	if len(out) == 0 {
		return "", true
	}
	if !full {
		for i := range out {
			out[i] = elideLine(out[i])
		}
	}
	return strings.Join(out, "\n") + "\n", true
}

// scanPlain counts line breaks in seg and reports whether every byte is
// printable ASCII plus \n, \r and \t. Such bytes are valid UTF-8 and hold no
// exotic break, so windowed reads touching only them need no UTF-8 or
// break-class scan. A trailing \r counts as a break; callers carry the CRLF
// continuation across chunk boundaries.
func scanPlain(seg []byte) (int, bool) {
	breaks := 0
	i := 0
	n := len(seg)
	for i+8 <= n {
		w := binary.LittleEndian.Uint64(seg[i:])
		if w&0x8080808080808080 != 0 {
			return 0, false
		}
		if (w-0x2020202020202020)&^w&0x8080808080808080 == 0 {
			i += 8
			continue
		}
		for k := i; k < i+8; k++ {
			c := seg[k]
			if c < 0x20 {
				switch c {
				case '\n':
					if k == 0 || seg[k-1] != '\r' {
						breaks++
					}
				case '\r':
					breaks++
				case '\t':
				default:
					return 0, false
				}
			}
		}
		i += 8
	}
	for ; i < n; i++ {
		c := seg[i]
		if c >= 0x80 {
			return 0, false
		}
		if c < 0x20 {
			switch c {
			case '\n':
				if i == 0 || seg[i-1] != '\r' {
					breaks++
				}
			case '\r':
				breaks++
			case '\t':
			default:
				return 0, false
			}
		}
	}
	return breaks, true
}

func streamReadWindowChunked(f *os.File, strip, start1, end1 int64, full bool) (string, bool) {
	if _, err := f.Seek(strip, io.SeekStart); err != nil {
		return "", false
	}
	buf := make([]byte, 1<<20)
	skip := start1 - 1
	prevCR := false
	// Phase 1: scan forward to the start line without retaining bytes.
	for skip > 0 {
		n, rerr := f.Read(buf)
		if n > 0 {
			seg := buf[:n]
			if prevCR && seg[0] == '\n' {
				seg = seg[1:]
			}
			prevCR = false
			if len(seg) > 0 {
				cnt, ok := scanPlain(seg)
				if !ok {
					return "", false
				}
				if int64(cnt) >= skip {
					off := offsetAfterBreaksNL(seg, int(skip))
					if off == len(seg) && seg[len(seg)-1] == '\r' {
						// The matched break ends on CR at the chunk edge; a
						// following LF belongs to the same break.
						var one [1]byte
						m, _ := f.Read(one[:])
						if m == 1 && one[0] != '\n' {
							if _, serr := f.Seek(-1, io.SeekCurrent); serr != nil {
								return "", false
							}
						}
					} else if _, serr := f.Seek(-int64(len(seg)-off), io.SeekCurrent); serr != nil {
						return "", false
					}
					skip = 0
					break
				}
				skip -= int64(cnt)
				prevCR = seg[len(seg)-1] == '\r'
			}
		}
		if rerr != nil {
			if rerr == io.EOF {
				break
			}
			return "", false
		}
	}
	if skip > 0 {
		return "", true
	}
	// Phase 2: collect just the requested lines.
	want := end1 - start1 + 1
	if want <= 0 {
		return "", true
	}
	step := buf
	if len(step) > 65536 {
		step = step[:65536]
	}
	var win []byte
	var breaks int64
	prevCR = false
	for breaks < want {
		n, rerr := f.Read(step)
		if n > 0 {
			seg := buf[:n]
			if prevCR && seg[0] == '\n' {
				seg = seg[1:]
			}
			prevCR = false
			if len(seg) > 0 {
				cnt, ok := scanPlain(seg)
				if !ok {
					return "", false
				}
				win = append(win, seg...)
				breaks += int64(cnt)
				prevCR = seg[len(seg)-1] == '\r'
			}
		}
		if rerr != nil {
			if rerr == io.EOF {
				break
			}
			return "", false
		}
	}
	eb := offsetAfterBreaksNL(win, int(want))
	ls := splitlinesPy(string(win[:eb]))
	if len(ls) == 0 {
		return "", true
	}
	if !full {
		for i := range ls {
			ls[i] = elideLine(ls[i])
		}
	}
	return strings.Join(ls, "\n") + "\n", true
}

func serveReadWindowFast(raw []byte, headV, tailV, linesV interface{}, full bool) (string, int, bool) {
	if sniffEnc(raw) != encUTF8 {
		return "", 0, false
	}
	lim := 8192
	if len(raw) < lim {
		lim = len(raw)
	}
	if hasNUL(raw[:lim]) {
		return "", 0, false
	}
	body := bytes.TrimPrefix(raw, bomBytes)
	if bytes.HasPrefix(raw, bomBytes) && !utf8.Valid(body) {
		return "", 0, false
	}
	if hasExoticBreaks(body) {
		return "", 0, false
	}
	total := totalLinesNL(body)
	var start1, end1 int64
	if pyTruthy(linesV) {
		s, e, ok := streamLinesWindow(linesV)
		if !ok {
			return "", 0, false
		}
		start1, end1 = s, e
	} else if headV != nil {
		h, herr := pyIntValue(headV)
		if herr != nil || h < 0 {
			return "", 0, false
		}
		start1, end1 = 1, h
	} else {
		return "", 0, false
	}
	sb := offsetAfterBreaksNL(body, int(start1-1))
	eb := sb
	if end1 >= start1 {
		eb = offsetAfterBreaksNLFrom(body, sb, int(end1-(start1-1)))
	}
	ls := splitlinesPy(string(body[sb:eb]))
	if len(ls) == 0 {
		return "", total, true
	}
	if !full {
		for i := range ls {
			ls[i] = elideLine(ls[i])
		}
	}
	return strings.Join(ls, "\n") + "\n", total, true
}

func sliceReadText(text string, headV, tailV, linesV interface{}, full bool) (string, *xerr) {
	ls := splitlinesPy(text)
	if pyTruthy(linesV) {
		start, end, lerr := linesRange(linesV, len(ls))
		if lerr != nil {
			return "", lerr
		}
		ls = pySlice(ls, start, end)
	} else if headV != nil {
		h, herr := pyIntValue(headV)
		if herr != nil {
			return "", herr
		}
		ls = pySlice(ls, 0, h)
	} else if tailV != nil {
		n, terr := pyIntValue(tailV)
		if terr != nil {
			return "", terr
		}
		if n > 0 {
			if n < int64(len(ls)) {
				ls = ls[int64(len(ls))-n:]
			}
		} else {
			ls = nil
		}
	}
	if len(ls) == 0 {
		return "", nil
	}
	if !full {
		for i := range ls {
			ls[i] = elideLine(ls[i])
		}
	}
	return strings.Join(ls, "\n") + "\n", nil
}

func coreHash(files []string) (string, *xerr) {
	lines := make([]string, 0, len(files))
	for _, path := range files {
		raw, err := os.ReadFile(path)
		if err != nil {
			return "", osify(path, err)
		}
		lines = append(lines, sha256Hex(raw)+"  "+path)
	}
	return strings.Join(lines, "\n"), nil
}

func coreCheck(files []string) (string, int) {
	var lines []string
	bad := 0
	for _, path := range files {
		raw, err := os.ReadFile(path)
		if err != nil {
			lines = append(lines, fmt.Sprintf("%s: ERROR %s", path, osify(path, err).Msg))
			bad++
			continue
		}
		enc := sniffEnc(raw)
		bom := hasAnyBOM(raw)
		text, decOK := tryDecodeRaw(raw, enc)
		nl := "LF"
		if decOK {
			if strings.Contains(text, "\r\n") {
				nl = "CRLF"
			}
		} else if bytes.Contains(raw, []byte("\r\n")) {
			nl = "CRLF"
		}
		js := "-"
		if enc == encLatin1 {
			js = "-"
		} else if isJSONPath(path) && decOK {
			_, jerr := parseJSONDoc(text)
			if jerr == nil {
				js = "ok"
			} else {
				js = fmt.Sprintf("INVALID (%s line %d col %d)", jerr.JSONMsg, jerr.JSONLine, jerr.JSONCol)
				bad++
			}
		}
		if bom {
			bad++
		}
		lines = append(lines, fmt.Sprintf("%s: bytes=%d bom=%s nl=%s json=%s sha256=%s",
			path, len(raw), boolLower(bom), nl, js, sha256Hex(raw)[:12]))
	}
	return strings.Join(lines, "\n"), bad
}
