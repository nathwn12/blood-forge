package forger

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strconv"
	"strings"
)

func reqString(v interface{}, field string) (string, *xerr) {
	s, ok := v.(string)
	if !ok {
		return "", typeErr(fmt.Sprintf("%s must be a string", field))
	}
	return s, nil
}

func reqFileField(op *JObj) (string, *xerr) {
	if v, has := op.Get("file"); has {
		return reqString(v, "file")
	}
	if v, has := op.Get("path"); has {
		return reqString(v, "path")
	}
	return "", keyErr("file")
}

func fileFieldOf(op *JObj) (interface{}, bool) {
	if v, has := op.Get("file"); has {
		return v, true
	}
	return op.Get("path")
}

func reqFilesField(op *JObj) ([]string, *xerr) {
	if v, has := op.Get("files"); has {
		switch t := v.(type) {
		case JArr:
			out := make([]string, 0, len(t))
			for _, el := range t {
				if s, ok := el.(string); ok {
					out = append(out, s)
				} else {
					out = append(out, pyStr(el))
				}
			}
			return out, nil
		case string:
			return []string{t}, nil
		default:
			return nil, typeErr("files must be a list of strings")
		}
	}
	if v, has := fileFieldOf(op); has {
		s, err := reqString(v, "file")
		if err != nil {
			return nil, err
		}
		return []string{s}, nil
	}
	return nil, keyErr("files")
}

func resolveFrag(op *JObj) (string, *xerr) {
	if tv, has := op.Get("text"); has && tv != nil {
		return reqString(tv, "text")
	}
	for _, k := range []string{"from", "from_file"} {
		if fv, has := op.Get(k); has && pyTruthy(fv) {
			fs, err := reqString(fv, k)
			if err != nil {
				return "", err
			}
			return fragText(fs)
		}
	}
	return "", keyErr("from")
}

func optExpectHash(op *JObj) interface{} {
	if v, has := op.Get("expect_hash"); has {
		return v
	}
	if v, has := op.Get("hash"); has {
		return v
	}
	return nil
}

func fail(msg string) int {
	fmt.Fprintf(os.Stderr, "%s: error: %s\n", progName, msg)
	return 2
}

func cliMainCatch(e *xerr) int {
	if e.Class == "JSONDecodeError" {
		return fail("JSON parse error, file untouched: " + e.Msg)
	}
	return fail(e.Msg)
}

func usageErr(msg string) int { return fail(msg) }

type flagSpec struct {
	Long       string
	Dest       string
	TakesValue bool
	Short      byte
}

type parsedArgs struct {
	pos        []string
	vals       map[string]string
	valPresent map[string]bool
	bools      map[string]bool
	help       bool
	errMsg     string
}

func (p *parsedArgs) v(dest string) (string, bool) {
	s, ok := p.vals[dest]
	return s, p.valPresent[dest] && ok
}

func (p *parsedArgs) b(dest string) bool { return p.bools[dest] }

func (p *parsedArgs) expectHash() string {
	s, _ := p.vals["expect_hash"]
	return s
}

func parseArgs(args []string, specs []flagSpec, literalSlots int) *parsedArgs {
	p := &parsedArgs{vals: map[string]string{}, valPresent: map[string]bool{}, bools: map[string]bool{}}
	byLong := map[string]flagSpec{}
	byShort := map[byte]flagSpec{}
	for _, sp := range specs {
		byLong[sp.Long] = sp
		if sp.Short != 0 {
			byShort[sp.Short] = sp
		}
	}
	resolveLong := func(name string) (flagSpec, string) {
		if sp, ok := byLong[name]; ok {
			return sp, ""
		}
		var cands []flagSpec
		for _, sp := range specs {
			if strings.HasPrefix(sp.Long, name) {
				cands = append(cands, sp)
			}
		}
		if len(cands) == 1 {
			return cands[0], ""
		}
		if len(cands) > 1 {
			names := make([]string, len(cands))
			for i, c := range cands {
				names[i] = "--" + c.Long
			}
			return flagSpec{}, fmt.Sprintf("ambiguous option: --%s could match %s", name, strings.Join(names, ", "))
		}
		if name == "help" {
			return flagSpec{}, "__help__"
		}
		return flagSpec{}, "unknown"
	}
	endFlags := false
	i := 0
	for i < len(args) {
		tok := args[i]
		if endFlags {
			p.pos = append(p.pos, tok)
			i++
			continue
		}
		if tok == "--" {
			endFlags = true
			i++
			continue
		}
		if strings.HasPrefix(tok, "--") && len(tok) > 2 {
			body := tok[2:]
			name, val := body, ""
			hasEq := false
			if eq := strings.Index(body, "="); eq >= 0 {
				name, val, hasEq = body[:eq], body[eq+1:], true
			}
			sp, rerr := resolveLong(name)
			if rerr == "__help__" {
				p.help = true
				return p
			}
			if rerr == "unknown" {
				if len(p.pos) < literalSlots {
					p.pos = append(p.pos, tok)
					i++
					continue
				}
				p.errMsg = "unrecognized arguments: " + tok
				return p
			}
			if rerr != "" {
				if len(p.pos) < literalSlots {
					p.pos = append(p.pos, tok)
					i++
					continue
				}
				p.errMsg = rerr
				return p
			}
			if sp.TakesValue {
				if hasEq {
					p.vals[sp.Dest] = val
					p.valPresent[sp.Dest] = true
				} else {
					if i+1 >= len(args) {
						p.errMsg = fmt.Sprintf("argument --%s: expected one argument", sp.Long)
						return p
					}
					p.vals[sp.Dest] = args[i+1]
					p.valPresent[sp.Dest] = true
					i++
				}
			} else {
				p.bools[sp.Dest] = true
			}
			i++
			continue
		}
		if strings.HasPrefix(tok, "-") && tok != "-" && len(tok) >= 2 {
			if len(p.pos) < literalSlots {
				unknownShort := false
				charsPre := tok[1:]
				for ciPre := 0; ciPre < len(charsPre); ciPre++ {
					chPre := charsPre[ciPre]
					if chPre == 'h' {
						if _, okPre := byShort['h']; !okPre {
							break
						}
					}
					spPre, okPre2 := byShort[chPre]
					if !okPre2 {
						unknownShort = true
						break
					}
					if spPre.TakesValue {
						break
					}
				}
				if unknownShort {
					p.pos = append(p.pos, tok)
					i++
					continue
				}
			}
			chars := tok[1:]
			consumedNext := false
			failed := false
			for ci := 0; ci < len(chars); ci++ {
				ch := chars[ci]
				if ch == 'h' {
					if _, ok := byShort['h']; !ok {
						p.help = true
						return p
					}
				}
				sp, ok := byShort[ch]
				if !ok {
					p.errMsg = "unrecognized arguments: -" + string(ch)
					failed = true
					break
				}
				if sp.TakesValue {
					rest := chars[ci+1:]
					rest = strings.TrimPrefix(rest, "=")
					if rest != "" {
						p.vals[sp.Dest] = rest
						p.valPresent[sp.Dest] = true
					} else {
						if i+1 >= len(args) {
							p.errMsg = fmt.Sprintf("argument -%s: expected one argument", string(ch))
							failed = true
							break
						}
						p.vals[sp.Dest] = args[i+1]
						p.valPresent[sp.Dest] = true
						consumedNext = true
					}
					break
				}
				p.bools[sp.Dest] = true
			}
			if failed {
				return p
			}
			i++
			if consumedNext {
				i++
			}
			continue
		}
		p.pos = append(p.pos, tok)
		i++
	}
	return p
}

func parseArgInt(val, flagDisplay string) (int64, string) {
	cs, ok := pyParseInt(val)
	if !ok {
		return 0, fmt.Sprintf("argument %s: invalid int value: '%s'", flagDisplay, val)
	}
	return clampParseInt64(cs), ""
}

func extrasErr(p *parsedArgs, n int) string {
	if len(p.pos) > n {
		return "unrecognized arguments: " + strings.Join(p.pos[n:], " ")
	}
	return ""
}

func opStripBom(files []string) int {
	rel, lerr := lockPaths(files)
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	for _, path := range files {
		raw, err := os.ReadFile(path)
		if err != nil {
			return cliMainCatch(osify(path, err))
		}
		if bytes.HasPrefix(raw, utf16LEBOM) || bytes.HasPrefix(raw, utf16BEBOM) {
			text, ok := decodeUTF16Strict(raw, sniffEnc(raw))
			if !ok {
				return cliMainCatch(opErr(fmt.Sprintf("%s: cannot decode as utf-16 text", path)))
			}
			if werr := writeAtomic(path, text, false, true); werr != nil {
				return cliMainCatch(werr)
			}
			fmt.Printf("%s: BOM stripped\n", path)
		} else if bytes.HasPrefix(raw, bomBytes) {
			text := stripBOMStr(string(raw))
			if werr := writeAtomic(path, text, false, true); werr != nil {
				return cliMainCatch(werr)
			}
			fmt.Printf("%s: BOM stripped\n", path)
		} else {
			fmt.Printf("%s: no BOM\n", path)
		}
	}
	return 0
}

func cliSourceText(p *parsedArgs) (string, bool, *xerr) {
	if t, has := p.v("text"); has {
		return t, true, nil
	}
	if f, has := p.v("from_file"); has {
		text, err := fragText(f)
		if err != nil {
			return "", false, err
		}
		return text, true, nil
	}
	return "", false, nil
}

func opWriteCLI(file string, p *parsedArgs) int {
	rel, lerr := lockPaths([]string{file})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	text, have, serr := cliSourceText(p)
	if serr != nil {
		return cliMainCatch(serr)
	}
	if !have {
		return fail("write needs --from FILE or --text TEXT")
	}
	enc := encUTF8
	if _, serr2 := os.Stat(file); serr2 == nil {
		origText, raw, fenc, rerr := readTextEnc(file)
		if rerr != nil {
			return cliMainCatch(rerr)
		}
		enc = fenc
		if msg, bad := cliGuardE(file, raw, origText, enc, p.expectHash()); bad {
			return fail(msg)
		}
	}
	if jerr := checkJSON(file, text); jerr != nil {
		return cliMainCatch(jerr)
	}
	if werr := writeAtomicEnc(file, text, !p.b("no_backup"), !p.b("no_fsync"), enc); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("%s: written (%d bytes, no BOM)\n", file, len(text))
	return 0
}

func opAppendCLI(file string, p *parsedArgs) int {
	rel, lerr := lockPaths([]string{file})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	text, raw, enc, rerr := readTextEnc(file)
	if rerr != nil {
		return cliMainCatch(rerr)
	}
	if msg, bad := cliGuardE(file, raw, text, enc, p.expectHash()); bad {
		return fail(msg)
	}
	frag, have, serr := cliSourceText(p)
	if serr != nil {
		return cliMainCatch(serr)
	}
	if !have {
		return fail("append needs --from FILE or --text TEXT")
	}
	fragNL := toNL(frag, dominantNL(text))
	newText := text + fragNL
	if jerr := checkJSON(file, newText); jerr != nil {
		return cliMainCatch(jerr)
	}
	if werr := writeAtomicEnc(file, newText, !p.b("no_backup"), !p.b("no_fsync"), enc); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("%s: appended %d bytes\n", file, len(fragNL))
	return 0
}

func opReplaceCLI(file string, p *parsedArgs, posOld string, hasPosOld bool, posNew string, hasPosNew bool) int {
	rel, lerr := lockPaths([]string{file})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	text, raw, enc, rerr := readTextEnc(file)
	if rerr != nil {
		return cliMainCatch(rerr)
	}
	if msg, bad := cliGuardE(file, raw, text, enc, p.expectHash()); bad {
		return fail(msg)
	}
	nl := dominantNL(text)
	resolve := func(pos string, hasPos bool, flagDest, fileDest string) (string, bool, *xerr) {
		if hasPos {
			return pos, true, nil
		}
		if fv, has := p.v(flagDest); has {
			return fv, true, nil
		}
		if ff, has := p.v(fileDest); has {
			t, err := fragText(ff)
			if err != nil {
				return "", false, err
			}
			return t, true, nil
		}
		return "", false, nil
	}
	oldS, haveOld, oerr := resolve(posOld, hasPosOld, "old", "old_file")
	if oerr != nil {
		return cliMainCatch(oerr)
	}
	if !haveOld {
		return usageErr("replace needs OLD or --old/--old-file")
	}
	newS, haveNew, nerr := resolve(posNew, hasPosNew, "new", "new_file")
	if nerr != nil {
		return cliMainCatch(nerr)
	}
	if !haveNew {
		return usageErr("replace needs NEW or --new/--new-file")
	}
	countStr := "1"
	if cs, has := p.v("count"); has {
		countStr = cs
	}
	sk, sn, cerr := parseCountStr(countStr)
	if cerr != nil {
		return fail(fmt.Sprintf("%s: count guard failed (%s); file untouched", file, cerr.Msg))
	}
	result, found, aerr := applyReplace(text, oldS, newS, sk, sn, nl)
	if aerr != nil {
		return fail(fmt.Sprintf("%s: count guard failed (%s); file untouched", file, aerr.Msg))
	}
	if jerr := checkJSON(file, result); jerr != nil {
		return cliMainCatch(jerr)
	}
	if p.b("dry_run") {
		fmt.Printf("%s: dry-run OK, %d replacement(s) would apply\n", file, found)
		return 0
	}
	if werr := writeAtomicEnc(file, result, !p.b("no_backup"), !p.b("no_fsync"), enc); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("%s: %d replacement(s) applied\n", file, found)
	return 0
}

func opRegexCLI(file string, p *parsedArgs) int {
	rel, lerr := lockPaths([]string{file})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	text, raw, enc, rerr := readTextEnc(file)
	if rerr != nil {
		return cliMainCatch(rerr)
	}
	if msg, bad := cliGuardE(file, raw, text, enc, p.expectHash()); bad {
		return fail(msg)
	}
	patS, havePat := "", false
	if fv, has := p.v("pattern_att"); has {
		patS, havePat = fv, true
	} else if len(p.pos) >= 2 {
		patS, havePat = p.pos[1], true
	}
	newS, haveNew := "", false
	if nv, has := p.v("new"); has {
		newS, haveNew = nv, true
	} else if len(p.pos) >= 3 {
		newS, haveNew = p.pos[2], true
	}
	if !havePat || !haveNew {
		return fail("regex needs PATTERN REPL")
	}
	countStr := "1"
	if cs, has := p.v("count"); has {
		countStr = cs
	}
	sk, sn, cerr := parseCountStr(countStr)
	if cerr != nil {
		return fail(fmt.Sprintf("%s: count guard failed (%s); file untouched", file, cerr.Msg))
	}
	nl := dominantNL(text)
	result, found, aerr := applyRegex(text, patS, newS, sk, sn, nl)
	if aerr != nil {
		return fail(aerr.Msg + "; file untouched")
	}
	if jerr := checkJSON(file, result); jerr != nil {
		return cliMainCatch(jerr)
	}
	if p.b("dry_run") {
		io.WriteString(os.Stdout, unifiedDiff(text, result, file, false, nl))
		return 0
	}
	if werr := writeAtomicEnc(file, result, !p.b("no_backup"), !p.b("no_fsync"), enc); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("%s: %d replacement(s) applied\n", file, found)
	return 0
}

func opGlobCLI(p *parsedArgs) int {
	root := "."
	if rv, has := p.v("root"); has && rv != "" {
		root = rv
	}
	results := coreGlob(p.pos, root)
	if len(results) == 0 {
		return 1
	}
	for _, r := range results {
		fmt.Println(r)
	}
	return 0
}

func opSetCLI(file, key, value, typeName string, p *parsedArgs) int {
	rel, lerr := lockPaths([]string{file})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	text, raw, enc, rerr := readTextEnc(file)
	if rerr != nil {
		return cliMainCatch(rerr)
	}
	if msg, bad := cliGuardE(file, raw, text, enc, p.expectHash()); bad {
		return fail(msg)
	}
	out, aerr := applyJSONSet(text, key, value, typeName)
	if aerr != nil {
		return fail(fmt.Sprintf("%s: %s; file untouched", file, aerr.Msg))
	}
	if jerr := checkJSON(file, out); jerr != nil {
		return cliMainCatch(jerr)
	}
	if p.b("dry_run") {
		fmt.Printf("%s: dry-run OK, would set %s\n", file, key)
		return 0
	}
	if werr := writeAtomicEnc(file, out, !p.b("no_backup"), !p.b("no_fsync"), enc); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("%s: set %s\n", file, key)
	return 0
}

func opTomlEnvCLI(file, key, value, typeName string, p *parsedArgs, apply func(string, interface{}, interface{}, interface{}) (string, *xerr)) int {
	rel, lerr := lockPaths([]string{file})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	text, raw, enc, rerr := readTextEnc(file)
	if rerr != nil {
		return cliMainCatch(rerr)
	}
	if msg, bad := cliGuardE(file, raw, text, enc, p.expectHash()); bad {
		return fail(msg)
	}
	out, aerr := apply(text, key, value, typeName)
	if aerr != nil {
		return fail(fmt.Sprintf("%s: %s; file untouched", file, aerr.Msg))
	}
	if jerr := checkJSON(file, out); jerr != nil {
		return cliMainCatch(jerr)
	}
	if p.b("dry_run") {
		fmt.Printf("%s: dry-run OK, would set %s\n", file, key)
		return 0
	}
	if werr := writeAtomicEnc(file, out, !p.b("no_backup"), !p.b("no_fsync"), enc); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("%s: set %s\n", file, key)
	return 0
}

func opDeleteCLI(file string, p *parsedArgs) int {
	rel, lerr := lockPaths([]string{file})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	lst, err := os.Lstat(file)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return fail(fileNotFoundErr(file).Msg)
		}
		return cliMainCatch(osify(file, err))
	}
	if lst.IsDir() {
		return fail(fmt.Sprintf("%s: is a directory", file))
	}
	if exp := p.expectHash(); exp != "" {
		raw, rerr := os.ReadFile(file)
		if rerr != nil {
			return cliMainCatch(osify(file, rerr))
		}
		if msg, bad := cliGuard(file, []string{sha256Hex(raw)}, exp); bad {
			return fail(msg)
		}
	}
	if werr := doDeletePath(file, !p.b("no_backup")); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("%s: deleted\n", file)
	return 0
}

func opRenameCLI(from, to string, p *parsedArgs) int {
	rel, lerr := lockPaths([]string{from, to})
	if lerr != nil {
		return cliMainCatch(lerr)
	}
	defer rel()
	if _, err := os.Lstat(from); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return fail(fileNotFoundErr(from).Msg)
		}
		return cliMainCatch(osify(from, err))
	}
	if exp := p.expectHash(); exp != "" {
		raw, rerr := os.ReadFile(from)
		if rerr != nil {
			return cliMainCatch(osify(from, rerr))
		}
		if msg, bad := cliGuard(from, []string{sha256Hex(raw)}, exp); bad {
			return fail(msg)
		}
	}
	if werr := doRenamePath(from, to); werr != nil {
		return cliMainCatch(werr)
	}
	fmt.Printf("renamed %s to %s\n", from, to)
	return 0
}

func readPayloadText(opsSrc string) (string, *xerr) {
	if opsSrc == "-" {
		b, err := io.ReadAll(os.Stdin)
		if err != nil {
			return "", &xerr{Class: "OSError", Msg: err.Error()}
		}
		return stripBOMStr(string(b)), nil
	}
	return fragText(opsSrc)
}

func parseOpsPayload(data string) (interface{}, *xerr) {
	v, jerr := parseJSONDoc(data)
	if jerr == nil {
		return v, nil
	}
	t := strings.TrimSpace(data)
	if t == "" {
		return nil, jerr
	}
	var ops JArr
	okAll := true
	for _, line := range splitlinesPy(t) {
		if strings.TrimSpace(line) == "" {
			continue
		}
		lv, lerr := parseJSONDoc(line)
		if lerr != nil {
			okAll = false
			break
		}
		ops = append(ops, lv)
	}
	if okAll && len(ops) > 0 {
		return ops, nil
	}
	return nil, jerr
}

func opBatchCLI(p *parsedArgs) int {
	opsSrc, hasOps := p.v("ops")
	if !hasOps {
		return usageErr("the following arguments are required: --ops")
	}
	if len(p.pos) > 1 {
		return usageErr("unrecognized arguments: " + strings.Join(p.pos[1:], " "))
	}
	defaultPath := ""
	if len(p.pos) == 1 {
		defaultPath = p.pos[0]
	}
	data, rerr := readPayloadText(opsSrc)
	if rerr != nil {
		return cliMainCatch(rerr)
	}
	payload, jerr := parseOpsPayload(data)
	if jerr != nil {
		return cliMainCatch(jerr)
	}
	return runBatch(payload, p.b("dry_run"), p.b("no_backup"), p.b("no_fsync"), !p.b("no_diff"), p.b("full"), p.expectHash(), defaultPath)
}

func opCheckCLI(files []string) int {
	text, bad := coreCheck(files)
	fmt.Println(text)
	if bad > 0 {
		return 1
	}
	return 0
}

func opReadCLI(file string, p *parsedArgs) int {
	var headV, tailV, linesV interface{}
	if hv, has := p.v("head"); has {
		n, emsg := parseArgInt(hv, "--head")
		if emsg != "" {
			return usageErr(emsg)
		}
		headV = JNum(strconv.FormatInt(n, 10))
	}
	if tv, has := p.v("tail"); has {
		n, emsg := parseArgInt(tv, "--tail")
		if emsg != "" {
			return usageErr(emsg)
		}
		tailV = JNum(strconv.FormatInt(n, 10))
	}
	if lv, has := p.v("lines"); has {
		linesV = lv
	}
	out, xerr := coreRead(file, headV, tailV, linesV, p.b("full"))
	if xerr != nil {
		return fail(xerr.Msg)
	}
	io.WriteString(os.Stdout, out)
	return 0
}

func opGrepCLI(pattern string, files []string, p *parsedArgs) int {
	maxI := int64(200)
	if mv, has := p.v("max"); has {
		n, emsg := parseArgInt(mv, "--max")
		if emsg != "" {
			return usageErr(emsg)
		}
		maxI = n
	}
	globPat, _ := p.v("glob")
	out, count, skipped, capped, gerr := coreGrep(pattern, files, p.b("ignore_case"), maxI, p.b("full"), globPat)
	if gerr != nil {
		return fail(gerr.Msg)
	}
	if out != "" {
		fmt.Println(out)
	}
	for _, fp := range skipped {
		fmt.Fprintf(os.Stderr, "edit.py: skipped binary %s\n", fp)
	}
	if capped {
		fmt.Fprintf(os.Stderr, "# grep capped at %d matches (use --max=0 for all matches)\n", maxI)
	}
	if count > 0 {
		return 0
	}
	return 1
}

func opHashCLI(files []string) int {
	out, xerr := coreHash(files)
	if xerr != nil {
		return cliMainCatch(xerr)
	}
	fmt.Println(out)
	return 0
}

var progName = "edit.py"
var usageText string

type toolSpec struct {
	prog    string
	cmds    []string
	choices string
}

var tools = map[string]toolSpec{
	"read":  {"edit-read", []string{"read", "check", "hash"}, "'read', 'check', 'hash'"},
	"write": {"edit-write", []string{"strip-bom", "write", "append", "replace", "json-set", "batch", "toml-set", "env-set", "delete", "rename"}, "'strip-bom', 'write', 'append', 'replace', 'json-set', 'batch', 'toml-set', 'env-set', 'delete', 'rename'"},
	"regex": {"edit-regex", []string{"grep", "regex"}, "'grep', 'regex'"},
	"glob":  {"edit-glob", []string{"glob"}, "'glob'"},
}

func toolChoices(tool string) string { return tools[tool].choices }

func toolAllows(tool, cmd string) bool {
	if cmd == "set" && tool == "write" {
		return true
	}
	for _, c := range tools[tool].cmds {
		if c == cmd {
			return true
		}
	}
	return false
}

func usageFor(tool string) string {
	spec := tools[tool]
	var sb strings.Builder
	fmt.Fprintf(&sb, "usage: %s [-h] {%s} ...\n", spec.prog, strings.Join(spec.cmds, ","))
	sb.WriteString("\nBOM-proof atomic editor (v3).\n")
	sb.WriteString("\ncommands:\n")
	for _, c := range spec.cmds {
		fmt.Fprintf(&sb, "  %s\n", c)
	}
	return sb.String()
}

func subUsageText(cmd string, specs []flagSpec) string {
	var pos string
	switch cmd {
	case "read", "delete", "write", "append":
		pos = "FILE"
	case "check", "hash", "strip-bom":
		pos = "FILE..."
	case "replace":
		pos = "FILE OLD NEW"
	case "json-set", "set", "toml-set", "env-set":
		pos = "FILE KEY VALUE"
	case "rename":
		pos = "OLD NEW"
	case "batch":
		pos = "[--ops FILE]"
	case "grep":
		pos = "PATTERN FILE..."
	case "regex":
		pos = "FILE PATTERN REPL"
	case "glob":
		pos = "PATTERN..."
	}
	seen := map[string]int{}
	var opts []string
	for _, sp := range specs {
		name := "--" + sp.Long
		if sp.Short != 0 {
			name += " (-" + string(sp.Short) + ")"
		}
		if sp.TakesValue {
			name += "=VALUE"
		}
		if idx, ok := seen[sp.Dest]; ok {
			opts[idx] += "|" + name
			continue
		}
		seen[sp.Dest] = len(opts)
		opts = append(opts, name)
	}
	var sb strings.Builder
	fmt.Fprintf(&sb, "usage: %s %s [-h]", progName, cmd)
	for _, o := range opts {
		sb.WriteString(" [" + o + "]")
	}
	if pos != "" {
		sb.WriteString(" " + pos)
	}
	sb.WriteString("\n")
	if len(opts) > 0 {
		sb.WriteString("\noptions:\n")
		for _, o := range opts {
			fmt.Fprintf(&sb, "  %s\n", o)
		}
	}
	return sb.String()
}

func Run(tool string, argv []string) int {
	spec, ok := tools[tool]
	if !ok {
		return 2
	}
	progName = spec.prog
	usageText = usageFor(tool)
	return runTool(tool, argv)
}

var hashFlagSpecs = []flagSpec{
	{Long: "expect-hash", Dest: "expect_hash", TakesValue: true},
	{Long: "hash", Dest: "expect_hash", TakesValue: true},
}

func withHash(specs ...flagSpec) []flagSpec {
	out := append([]flagSpec{}, specs...)
	return append(out, hashFlagSpecs...)
}

func runTool(tool string, argv []string) int {
	if len(argv) == 0 {
		fmt.Fprint(os.Stderr, usageText)
		return 2
	}
	cmd := argv[0]
	rest := argv[1:]
	if cmd == "-h" || cmd == "--help" {
		fmt.Print(usageText)
		return 0
	}
	if !toolAllows(tool, cmd) {
		return usageErr(fmt.Sprintf("argument op: invalid choice: '%s' (choose from %s)", cmd, toolChoices(tool)))
	}
	var specs []flagSpec
	switch cmd {
	case "strip-bom":
		specs = nil
	case "write", "append":
		specs = withHash(
			flagSpec{Long: "from", Dest: "from_file", TakesValue: true},
			flagSpec{Long: "text", Dest: "text", TakesValue: true},
			flagSpec{Long: "no-backup", Dest: "no_backup"},
			flagSpec{Long: "no-fsync", Dest: "no_fsync"},
		)
	case "replace":
		specs = withHash(
			flagSpec{Long: "old", Dest: "old", TakesValue: true},
			flagSpec{Long: "new", Dest: "new", TakesValue: true},
			flagSpec{Long: "old-file", Dest: "old_file", TakesValue: true},
			flagSpec{Long: "new-file", Dest: "new_file", TakesValue: true},
			flagSpec{Long: "count", Dest: "count", TakesValue: true},
			flagSpec{Long: "dry-run", Dest: "dry_run"},
			flagSpec{Long: "no-backup", Dest: "no_backup"},
			flagSpec{Long: "no-fsync", Dest: "no_fsync"},
		)
	case "json-set", "set":
		specs = withHash(
			flagSpec{Long: "type", Dest: "type", TakesValue: true},
			flagSpec{Long: "dry-run", Dest: "dry_run"},
			flagSpec{Long: "no-backup", Dest: "no_backup"},
			flagSpec{Long: "no-fsync", Dest: "no_fsync"},
		)
	case "toml-set", "env-set":
		specs = withHash(
			flagSpec{Long: "type", Dest: "type", TakesValue: true},
			flagSpec{Long: "dry-run", Dest: "dry_run"},
			flagSpec{Long: "no-backup", Dest: "no_backup"},
			flagSpec{Long: "no-fsync", Dest: "no_fsync"},
		)
	case "delete":
		specs = withHash(
			flagSpec{Long: "no-backup", Dest: "no_backup"},
		)
	case "rename":
		specs = withHash()
	case "batch":
		specs = withHash(
			flagSpec{Long: "ops", Dest: "ops", TakesValue: true},
			flagSpec{Long: "dry-run", Dest: "dry_run"},
			flagSpec{Long: "no-backup", Dest: "no_backup"},
			flagSpec{Long: "no-fsync", Dest: "no_fsync"},
			flagSpec{Long: "no-diff", Dest: "no_diff"},
			flagSpec{Long: "full", Dest: "full"},
		)
	case "check", "hash":
		specs = nil
	case "read":
		specs = []flagSpec{
			{Long: "head", Dest: "head", TakesValue: true},
			{Long: "tail", Dest: "tail", TakesValue: true},
			{Long: "lines", Dest: "lines", TakesValue: true},
			{Long: "full", Dest: "full"},
		}
	case "grep":
		specs = []flagSpec{
			{Long: "ignore-case", Dest: "ignore_case", Short: 'i'},
			{Long: "max", Dest: "max", TakesValue: true},
			{Long: "glob", Dest: "glob", TakesValue: true},
			{Long: "full", Dest: "full"},
		}
	case "glob":
		specs = []flagSpec{
			{Long: "root", Dest: "root", TakesValue: true},
		}
	case "regex":
		specs = withHash(
			flagSpec{Long: "pattern", Dest: "pattern_att", TakesValue: true},
			flagSpec{Long: "repl", Dest: "new", TakesValue: true},
			flagSpec{Long: "new", Dest: "new", TakesValue: true},
			flagSpec{Long: "count", Dest: "count", TakesValue: true},
			flagSpec{Long: "dry-run", Dest: "dry_run"},
			flagSpec{Long: "no-backup", Dest: "no_backup"},
			flagSpec{Long: "no-fsync", Dest: "no_fsync"},
		)
	default:
		return usageErr(fmt.Sprintf("argument op: invalid choice: '%s' (choose from %s)", cmd, toolChoices(tool)))
	}
	literalSlots := 0
	switch cmd {
	case "strip-bom":
		literalSlots = 1 << 30
	case "write", "append", "delete", "read", "batch", "grep":
		literalSlots = 1
	case "rename":
		literalSlots = 2
	case "replace", "json-set", "set", "toml-set", "env-set", "regex":
		literalSlots = 3
	}
	p := parseArgs(rest, specs, literalSlots)
	if p.help {
		fmt.Print(subUsageText(cmd, specs))
		return 0
	}
	if p.errMsg != "" {
		return usageErr(p.errMsg)
	}
	switch cmd {
	case "strip-bom":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: files")
		}
		return opStripBom(p.pos)
	case "write":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: file")
		}
		if em := extrasErr(p, 1); em != "" {
			return usageErr(em)
		}
		return opWriteCLI(p.pos[0], p)
	case "append":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: file")
		}
		if em := extrasErr(p, 1); em != "" {
			return usageErr(em)
		}
		return opAppendCLI(p.pos[0], p)
	case "replace":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: file")
		}
		if em := extrasErr(p, 3); em != "" {
			return usageErr(em)
		}
		posOld, hasPosOld := "", len(p.pos) >= 2
		if hasPosOld {
			posOld = p.pos[1]
		}
		posNew, hasPosNew := "", len(p.pos) >= 3
		if hasPosNew {
			posNew = p.pos[2]
		}
		return opReplaceCLI(p.pos[0], p, posOld, hasPosOld, posNew, hasPosNew)
	case "json-set", "set":
		if len(p.pos) < 3 {
			return usageErr("the following arguments are required: file, key, value")
		}
		if em := extrasErr(p, 3); em != "" {
			return usageErr(em)
		}
		typeName := "auto"
		if tv, has := p.v("type"); has {
			typeName = tv
		}
		switch typeName {
		case "auto", "str", "int", "bool", "float":
		default:
			return usageErr(fmt.Sprintf("argument --type: invalid choice: '%s' (choose from 'auto', 'str', 'int', 'bool', 'float')", typeName))
		}
		return opSetCLI(p.pos[0], p.pos[1], p.pos[2], typeName, p)
	case "toml-set", "env-set":
		if len(p.pos) < 3 {
			return usageErr("the following arguments are required: file, key, value")
		}
		if em := extrasErr(p, 3); em != "" {
			return usageErr(em)
		}
		typeName := "auto"
		if tv, has := p.v("type"); has {
			typeName = tv
		}
		switch typeName {
		case "auto", "str", "int", "bool", "float":
		default:
			return usageErr(fmt.Sprintf("argument --type: invalid choice: '%s' (choose from 'auto', 'str', 'int', 'bool', 'float')", typeName))
		}
		if cmd == "toml-set" {
			return opTomlEnvCLI(p.pos[0], p.pos[1], p.pos[2], typeName, p, applyTOMLSet)
		}
		return opTomlEnvCLI(p.pos[0], p.pos[1], p.pos[2], typeName, p, applyEnvSet)
	case "delete":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: file")
		}
		if em := extrasErr(p, 1); em != "" {
			return usageErr(em)
		}
		return opDeleteCLI(p.pos[0], p)
	case "rename":
		if len(p.pos) < 2 {
			return usageErr("the following arguments are required: from, to")
		}
		if em := extrasErr(p, 2); em != "" {
			return usageErr(em)
		}
		return opRenameCLI(p.pos[0], p.pos[1], p)
	case "batch":
		return opBatchCLI(p)
	case "check":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: files")
		}
		return opCheckCLI(p.pos)
	case "read":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: file")
		}
		if em := extrasErr(p, 1); em != "" {
			return usageErr(em)
		}
		return opReadCLI(p.pos[0], p)
	case "grep":
		if len(p.pos) < 2 {
			return usageErr("the following arguments are required: pattern, files")
		}
		return opGrepCLI(p.pos[0], p.pos[1:], p)
	case "glob":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: patterns")
		}
		return opGlobCLI(p)
	case "regex":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: file")
		}
		if em := extrasErr(p, 3); em != "" {
			return usageErr(em)
		}
		return opRegexCLI(p.pos[0], p)
	case "hash":
		if len(p.pos) < 1 {
			return usageErr("the following arguments are required: files")
		}
		return opHashCLI(p.pos)
	}
	return 2
}
