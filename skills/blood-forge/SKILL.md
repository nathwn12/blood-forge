---
name: blood-forge
description: Guarded, atomic file edits with encoding and newline preservation. Use for read, write, replace, batch, grep/regex, and glob instead of built-in file tools when you need byte-exact writes, --count/--hash guards, BOM/UTF-8/UTF-16/Latin-1 handling, CRLF/LF preservation, or per-ability binaries that refuse foreign commands.
---

# blood-forge

<!-- blood-forge-install:managed -->

Guarded, atomic file tools for agents. Prefer `blood-forge.exe` (unified, all
commands) for guarded file edits; use a per-ability binary when its refusal
of foreign commands is useful reinforcement. Both paths are byte-identical
in semantics within each ability; see [SPEC.md](https://github.com/nathwn12/blood-forge/blob/main/SPEC.md),
[BENCHMARKS.md](https://github.com/nathwn12/blood-forge/blob/main/docs/reports/BENCHMARKS.md) and
[BLOOD-BENCH.md](https://github.com/nathwn12/blood-forge/blob/main/docs/BLOOD-BENCH.md) in the blood-forge repo.

Installed binaries (installer substitutes the bin dir for `__BF_BIN_DIR__`):

```powershell
$BF = "__BF_BIN_DIR__"
```

## Quickstart (PowerShell)

```powershell
# Unified binary: every command
& "$BF\blood-forge.exe" read FILE --head=20
& "$BF\blood-forge.exe" replace FILE OLD NEW --count=1
& "$BF\blood-forge.exe" grep PATTERN FILE...
& "$BF\blood-forge.exe" glob "*.txt" --root=DIR

# Per-ability binaries (refuse foreign commands, rc2)
& "$BF\blood-forge-read.exe" read FILE --head=20
& "$BF\blood-forge-read.exe" hash FILE...
& "$BF\blood-forge-write.exe" replace FILE OLD NEW --count=1 --hash=abc123
& "$BF\blood-forge-write.exe" batch --ops ops.json --no-backup
& "$BF\blood-forge-regex.exe" grep PATTERN FILE... [-i] [--max=N]
& "$BF\blood-forge-regex.exe" regex FILE PATTERN REPLACEMENT --count=1
& "$BF\blood-forge-glob.exe" glob PATTERN... --root=DIR
```

Abilities and commands:

| Binary | Commands |
|---|---|
| `blood-forge-read.exe` | `read`, `check`, `hash` |
| `blood-forge-write.exe` | `write`, `append`, `replace`, `json-set` (`set`), `toml-set`, `env-set`, `batch`, `delete`, `rename`, `strip-bom` |
| `blood-forge-regex.exe` | `grep`, `regex` |
| `blood-forge-glob.exe` | `glob` |
| `blood-forge.exe` | all of the above |

## Guards (the point of the tool)

- `--count=N` / `--count=">=N"` / `--count=any`: exact (default 1), at-least,
  or any number of replacements must match, or the op refuses and the file
  stays byte-identical.
- `--hash=PREFIX`: refuse unless the file SHA-256 starts with PREFIX.
- Encoding and newline preservation: BOM/UTF-8/UTF-16/Latin-1 and CRLF/LF
  style are preserved per file; output is UTF-8 without BOM.
- Writes are atomic (temp file in the same directory + rename); a backup
  copy `<file>.pre-edit.bak` is made before overwriting unless `--no-backup`.
- `--dry-run` previews a write-batch/replace without touching files.

```powershell
& "$BF\blood-forge.exe" replace config.txt "old-mode" "new-mode" --count=1 --hash=9f2c
& "$BF\blood-forge.exe" batch --ops ops.json --dry-run
```

## Refusals and exit codes

- `0` success/help; `1` `check` failure or `grep`/`glob` no-match; `2`
  everything else (guard mismatch, missing file, binary file refusal,
  unknown flag/command, foreign command on a per-ability binary,
  unsupported regex construct).
- Per-ability refusal: `blood-forge-read.exe replace ...` refuses rc2 naming
  the allowed commands; use `blood-forge.exe` or the owning ability binary.
- No `serve`: there is no server/daemon surface; `serve` is refused rc2.
- No shell execution through the tool: edits are file operations only.
- RE2 limits: patterns run on an RE2-safe engine - no backreferences and no
  lookahead/lookbehind; unsupported constructs refuse rc2 naming the
  construct instead of matching wrongly.
- Binary guard: files with a NUL byte in the first 8 KB are refused by
  read/replace-style ops and skipped by grep.

## Rules for agents

1. Prefer `blood-forge.exe` for guarded edits; pick the per-ability binary
   when you want foreign commands refused rc2.
2. Always guard a replace with `--count` (default exact 1) and add `--hash`
   when the file was read this session and must not have drifted.
3. On any nonzero exit, stop and report the stderr message; do not retry
   the same edit with a built-in tool behind the guard's back.
