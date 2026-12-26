package forger

import (
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// ---- Glob (v6) ----

// fnmatchSeg matches one path segment (or a whole string for grep --glob)
// against a fnmatch pattern. Both inputs must already be lowercased.
// Supports *, ?, and [...] classes with [!...] negation.
func fnmatchSeg(pattern, name string) bool {
	p := []rune(pattern)
	n := []rune(name)
	type key struct{ i, j int }
	memo := map[key]bool{}
	var rec func(i, j int) bool
	rec = func(i, j int) bool {
		k := key{i, j}
		if v, ok := memo[k]; ok {
			return v
		}
		res := false
		defer func() { memo[k] = res }()
		if i >= len(p) {
			res = j >= len(n)
			return res
		}
		c := p[i]
		switch c {
		case '*':
			for t := j; t <= len(n); t++ {
				if rec(i+1, t) {
					res = true
					return res
				}
			}
		case '?':
			if j < len(n) {
				res = rec(i+1, j+1)
			}
		case '[':
			// Find closing bracket.
			j2 := i + 1
			neg := false
			if j2 < len(p) && p[j2] == '!' {
				neg = true
				j2++
			}
			start := j2
			if start < len(p) && p[start] == ']' {
				j2++
			}
			for j2 < len(p) && p[j2] != ']' {
				j2++
			}
			if j2 >= len(p) || j >= len(n) {
				// Unterminated class: literal '['.
				if j < len(n) && n[j] == '[' {
					res = rec(i+1, j+1)
				}
				return res
			}
			matched := false
			ch := n[j]
			for t := start; t < j2; t++ {
				if t+2 < j2 && p[t+1] == '-' {
					if p[t] <= ch && ch <= p[t+2] {
						matched = true
					}
					t += 2
				} else if p[t] == ch {
					matched = true
				}
			}
			if matched != neg {
				res = rec(j2+1, j+1)
			}
		default:
			if j < len(n) && n[j] == c {
				res = rec(i+1, j+1)
			}
		}
		return res
	}
	return rec(0, 0)
}

// globMatchSegs matches pattern segments against target segments; a "**"
// segment spans any number of target segments including zero.
func globMatchSegs(psegs, tsegs []string) bool {
	type key struct{ i, j int }
	memo := map[key]bool{}
	var rec func(i, j int) bool
	rec = func(i, j int) bool {
		k := key{i, j}
		if v, ok := memo[k]; ok {
			return v
		}
		res := false
		defer func() { memo[k] = res }()
		switch {
		case i >= len(psegs):
			res = j >= len(tsegs)
		case psegs[i] == "**":
			for t := j; t <= len(tsegs); t++ {
				if rec(i+1, t) {
					res = true
					break
				}
			}
		case j >= len(tsegs):
			res = false
		case !fnmatchSeg(psegs[i], tsegs[j]):
			res = false
		default:
			res = rec(i+1, j+1)
		}
		return res
	}
	return rec(0, 0)
}

type walkPair struct{ full, rel string }

// walkFilesRel lists files under base as (full path, base-relative path with
// forward slashes). .git directories are always skipped.
func walkFilesRel(base string) []walkPair {
	if strings.ToLower(filepath.Base(filepath.Clean(base))) == ".git" {
		return nil
	}
	var out []walkPair
	_ = filepath.WalkDir(base, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			if d != nil && d.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if d.IsDir() {
			if path != base && strings.ToLower(d.Name()) == ".git" {
				return fs.SkipDir
			}
			return nil
		}
		if d.Type()&fs.ModeSymlink != 0 {
			if st, serr := os.Stat(path); serr != nil || st.IsDir() {
				return nil
			}
		}
		rel, rerr := filepath.Rel(base, path)
		if rerr != nil {
			return nil
		}
		out = append(out, walkPair{full: path, rel: filepath.ToSlash(rel)})
		return nil
	})
	return out
}

func isASCIILetter(c byte) bool {
	return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
}

// coreGlob mirrors the Python core_glob.
func coreGlob(patterns []string, root string) []string {
	results := map[string]bool{}
	for _, raw := range patterns {
		pat := strings.ReplaceAll(raw, "\\", "/")
		if pat == "" {
			continue
		}
		isAbs := strings.HasPrefix(pat, "/") || (len(pat) >= 2 && isASCIILetter(pat[0]) && pat[1] == ':')
		if isAbs {
			segs := strings.Split(pat, "/")
			gi := -1
			for idx, s := range segs {
				if strings.ContainsAny(s, "*?[") {
					gi = idx
					break
				}
			}
			var prefix, suffix []string
			if gi < 0 {
				prefix = segs[:len(segs)-1]
				suffix = segs[len(segs)-1:]
			} else {
				prefix = segs[:gi]
				suffix = segs[gi:]
			}
			var suf []string
			for _, s := range suffix {
				if s != "" {
					suf = append(suf, s)
				}
			}
			suffix = suf
			if len(suffix) == 0 {
				continue
			}
			var nonempty []string
			for _, s := range prefix {
				if s != "" {
					nonempty = append(nonempty, s)
				}
			}
			var base string
			switch {
			case strings.HasPrefix(pat, "//"):
				base = "//" + strings.Join(nonempty, "/")
			case strings.HasPrefix(pat, "/"):
				base = "/" + strings.Join(nonempty, "/")
			default:
				base = strings.Join(nonempty, "/")
				if strings.HasSuffix(base, ":") {
					base += "/"
				}
			}
			if base == "" {
				base = "/"
			}
			// Drive-letter bases like "S:/dir" need a trailing form WalkDir
			// accepts; filepath handles the slash form natively.
			slow := make([]string, len(suffix))
			for i, s := range suffix {
				slow[i] = strings.ToLower(s)
			}
			for _, wp := range walkFilesRel(base) {
				parts := strings.Split(wp.rel, "/")
				tsegs := make([]string, len(parts))
				for i, s := range parts {
					tsegs[i] = strings.ToLower(s)
				}
				if globMatchSegs(slow, tsegs) {
					results[filepath.ToSlash(wp.full)] = true
				}
			}
		} else {
			p := pat
			for strings.HasPrefix(p, "./") {
				p = p[2:]
			}
			var segs []string
			for _, s := range strings.Split(p, "/") {
				if s != "" && s != "." {
					segs = append(segs, s)
				}
			}
			if len(segs) == 0 {
				continue
			}
			ups := 0
			for len(segs) > 0 && segs[0] == ".." {
				ups++
				segs = segs[1:]
			}
			if len(segs) == 0 {
				continue
			}
			base := root
			if base == "" {
				base = "."
			}
			prefixOut := ""
			if ups > 0 {
				parts := []string{base}
				for i := 0; i < ups; i++ {
					parts = append(parts, "..")
				}
				base = filepath.Clean(filepath.Join(parts...))
				prefixOut = strings.Repeat("../", ups)
			}
			slow := make([]string, len(segs))
			for i, s := range segs {
				slow[i] = strings.ToLower(s)
			}
			for _, wp := range walkFilesRel(base) {
				parts := strings.Split(wp.rel, "/")
				tsegs := make([]string, len(parts))
				for i, s := range parts {
					tsegs[i] = strings.ToLower(s)
				}
				if globMatchSegs(slow, tsegs) {
					results[prefixOut+wp.rel] = true
				}
			}
		}
	}
	out := make([]string, 0, len(results))
	for r := range results {
		out = append(out, r)
	}
	sort.Strings(out)
	return out
}

// expandGrepPaths recurses into directory paths (files sorted, .git
// skipped). When globPat is non-empty, walked files are kept only when the
// file name or walked-root-relative path matches case-insensitively.
// Explicit file arguments pass through unchanged.
func expandGrepPaths(paths []string, globPat string) []string {
	var out []string
	gLower := ""
	if globPat != "" {
		gLower = strings.ToLower(globPat)
	}
	for _, pth := range paths {
		st, err := os.Stat(pth)
		if err == nil && st.IsDir() {
			if strings.ToLower(filepath.Base(filepath.Clean(pth))) == ".git" {
				continue
			}
			pairs := walkFilesRel(pth)
			sort.Slice(pairs, func(a, b int) bool { return pairs[a].rel < pairs[b].rel })
			for _, wp := range pairs {
				if gLower != "" {
					name := filepath.Base(wp.full)
					if !fnmatchSeg(gLower, strings.ToLower(name)) &&
						!fnmatchSeg(gLower, strings.ToLower(wp.rel)) {
						continue
					}
				}
				out = append(out, wp.full)
			}
		} else {
			out = append(out, pth)
		}
	}
	return out
}
