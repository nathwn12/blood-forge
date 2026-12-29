import os
import sys
from forgers_pkg.common import (_write_stdout)

def _compile_glob_segs(slow):
    import fnmatch
    import re

    out = []
    for s in slow:
        if s == "**":
            out.append(None)
        elif s == "*":
            out.append((0, ""))
        elif "*" not in s and "?" not in s and "[" not in s:
            out.append((1, s))
        elif s.startswith("*.") and "*" not in s[1:] and "?" not in s and "[" not in s:
            out.append((2, s[1:]))
        elif s.endswith("*") and "*" not in s[:-1] and "?" not in s and "[" not in s:
            out.append((3, s[:-1]))
        else:
            out.append((4, re.compile(fnmatch.translate(s))))
    return out


def _glob_match_segs(psegs, tsegs):
    memo = {}

    def seg_ok(m, text):
        k = m[0]
        if k == 0:
            return True
        if k == 1:
            return text == m[1]
        if k == 2:
            return text.endswith(m[1])
        if k == 3:
            return text.startswith(m[1])
        return m[1].match(text) is not None

    def rec(i, j):
        key = (i, j)
        if key in memo:
            return memo[key]
        if i >= len(psegs):
            res = j >= len(tsegs)
        elif psegs[i] is None:
            res = False
            for k in range(j, len(tsegs) + 1):
                if rec(i + 1, k):
                    res = True
                    break
        elif j >= len(tsegs):
            res = False
        elif not seg_ok(psegs[i], tsegs[j]):
            res = False
        else:
            res = rec(i + 1, j + 1)
        memo[key] = res
        return res

    return rec(0, 0)


def _walk_files_rel(base):
    if os.path.basename(os.path.normpath(base)).lower() == ".git":
        return
    stack = [(base, "")]
    while stack:
        d, prefix = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if e.name.lower() != ".git":
                        stack.append((e.path, prefix + e.name + "/"))
                    continue
                if not e.is_file():
                    continue
            except OSError:
                continue
            yield e.path, prefix + e.name


def core_glob(patterns, root="."):
    if patterns is None:
        return []
    if isinstance(patterns, str):
        patterns = [patterns]
    results = set()
    for raw in patterns:
        pat = str(raw).replace("\\", "/")
        if pat == "":
            continue
        is_abs = pat.startswith("/") or (len(pat) >= 2 and pat[0].isalpha() and pat[1] == ":")
        if is_abs:
            segs = pat.split("/")
            gi = None
            for idx, s in enumerate(segs):
                if "*" in s or "?" in s or "[" in s:
                    gi = idx
                    break
            if gi is None:
                prefix = segs[:-1]
                suffix = segs[-1:]
            else:
                prefix = segs[:gi]
                suffix = segs[gi:]
            suffix = [s for s in suffix if s != ""]
            if not suffix:
                continue
            nonempty = [s for s in prefix if s != ""]
            if pat.startswith("//"):
                base = "//" + "/".join(nonempty)
            elif pat.startswith("/"):
                base = "/" + "/".join(nonempty)
            else:
                base = "/".join(nonempty)
                if base.endswith(":"):
                    base += "/"
            if base == "":
                base = "/"
            slow = _compile_glob_segs([s.lower() for s in suffix])
            for full, rel in _walk_files_rel(base):
                tsegs = [s.lower() for s in rel.split("/")]
                if _glob_match_segs(slow, tsegs):
                    results.add(full.replace("\\", "/"))
        else:
            p = pat
            while p.startswith("./"):
                p = p[2:]
            segs = [s for s in p.split("/") if s != "" and s != "."]
            if not segs:
                continue
            ups = 0
            while segs and segs[0] == "..":
                ups += 1
                segs.pop(0)
            if not segs:
                continue
            base = str(root) if root else "."
            if ups:
                base = os.path.normpath(os.path.join(base, *([".."] * ups)))
                prefix_out = "../" * ups
            else:
                prefix_out = ""
            slow = _compile_glob_segs([s.lower() for s in segs])
            for full, rel in _walk_files_rel(base):
                tsegs = [s.lower() for s in rel.split("/")]
                if _glob_match_segs(slow, tsegs):
                    results.add(prefix_out + rel)
    return sorted(results)


def op_glob(args):
    pats = getattr(args, "patterns", None) or []
    root = getattr(args, "root", None) or "."
    results = core_glob(pats, root)
    if not results:
        return 1
    _write_stdout("\n".join(results) + "\n")
    return 0


