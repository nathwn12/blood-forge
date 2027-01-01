---
name: forgers
description: Guarded, atomic file read/write/regex/glob tools, Blood product with Rust/Go/Python baselines under one frozen CLI contract. Use instead of built-in file tools when you need byte-exact writes, guard checks (--count/--hash), encoding/newline preservation, or cross-engine parity. Default engine is Blood unless you state a preference or need Python-only regex constructs.
---

# forgers — Blood product first

**Use Blood by default.** Measured 2027-01-01 on the NECESSE host
(Reproduce: `python evals/bench/run_honest_bench.py --reps 15`; canonical bench binaries are built with the patched dev toolchain, see [toolchain/README.md](toolchain/README.md); full table in
[BENCHMARKS.md](BENCHMARKS.md) and [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md)):

| Operation | Default | Median | Runner-up |
|---|---|---|---|
| startup (spawn floor) | Blood | 10.161 ms | Rust 11.493 ms |
| read small / large | Blood | 10.121 / 14.603 ms | Rust 11.838 / 16.749 ms |
| write small / large | Blood | 29.731 / 42.927 ms | Rust 32.642 / 56.512 ms |
| grep (regex over 650-file tree) | Blood | 80.076 ms | Rust 140.28 ms |
| glob (`**/*.txt`, 650 files) | Blood | 10.943 ms | Rust 12.928 ms |
| regex replace (count=1, 12 MB copy) | Blood | 40.441 ms | Go 51.302 ms / Rust 143.126 ms |

Blood won all 8 operations in the committed clean-tree 15-rep run after the
round-6 optimizations (and in two earlier 15-rep runs of the same binaries).
The committed run had wide host-load spread on the write ops (detailed in
[BENCHMARKS.md](BENCHMARKS.md) and [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md));
`regex_replace` reads/stages/fsyncs the 12 MB copy on both sides, so re-run
the bench before quoting a single load-wave median. Python pays a ~44 ms spawn
floor and wins nothing on speed, but it is the only engine for backreference
patterns (and one of two for lookahead).

Small ops are startup-dominated (Blood `read_small` 10.121 ms vs its 10.161 ms
spawn floor); large ops show true throughput (Blood `write_large` 42.927 ms vs
Python 111.757 ms).

## Selection rules (in order — first match wins)

1. **Explicit preference always wins.** If the user/agent names an engine or
   binary, use it. Stats never override a stated preference.
2. **Capability outranks speed.** Pattern needs a backreference → Python only.
   Needs lookahead → Python or Rust. RE2-safe patterns → any engine can run;
   unsupported constructs refuse rc2 naming the construct, in every engine.
3. **Availability.** Use only an engine actually built/installed and
   smoke-tested on this host.
4. **Per-op winner** from the latest sealed benchmark on this host/platform
   (table above; Windows numbers never transfer to another OS/arch).
5. **Tie-break** (within 1.05x): Blood (product), then lower spawn cost, then
   Rust, Go, Python.

**Fallback when the default is missing** (binary absent or fails to run):
Rust → Go → Python. Tell the caller on stderr when you fall back; never
substitute silently mid-operation. Python is always the last resort: it needs
only `python` on PATH.

## Probe before use (30 seconds)

```powershell
python --version; go version; cargo --version; blood -V
rustup target list --installed   # must list x86_64-pc-windows-gnu for the Rust build below
Test-Path "$env:USERPROFILE\.config\muse\_tools\forgers\blood-forge-read.exe"
```

Then one foreign-cwd smoke read from `$env:TEMP` before trusting an install:

```powershell
$probe = Join-Path $env:TEMP "forgers-probe.txt"
[IO.File]::WriteAllText($probe, "hello needle`n")
& "$env:USERPROFILE\.config\muse\_tools\forgers\blood-forge-read.exe" read $probe --head=1
```

## Install into coding harnesses (0.2.1)

`blood-forge-install.exe` (the 6th binary in 0.2.1) installs the 5 Blood tool binaries into `%LOCALAPPDATA%\Programs\blood-forge\bin` and writes an installable `SKILL.md` with the absolute binary path embedded into each detected harness skill dir — PATH is optional, and the Blood toolchain is not needed to run the installer:

```powershell
.\blood-forge-install.exe                              # auto-detect global harnesses
.\blood-forge-install.exe --all                        # all global harness targets
.\blood-forge-install.exe --codex --opencode --muse --t3
.\blood-forge-install.exe --project <dir>              # also manage AGENTS.md block
.\blood-forge-install.exe --status --dry-run --json
.\blood-forge-install.exe --uninstall
```

Targets: `--codex`, `--opencode`, `--muse`, `--t3`, `--agents`, `--claude`, `--all`, `--project <dir>`, `--skill-dir <dir>`. Options: `--home <dir>`, `--bin-dir <dir>`, `--source <dir>`, `--status`, `--uninstall`, `--dry-run`, `--force`, `--quiet`, `--json`, `--help`, `--version` (exit codes 0/1/2). Skill dirs: Codex `~/.agents/skills` + `~/.codex/skills`, OpenCode `~/.config/opencode/skills`, Muse `~/.config/muse/skills`, T3 `~/.agents/skills`, Claude `~/.claude/skills`. Managed files carry `<!-- blood-forge-install:managed -->`; unmanaged files are never overwritten without `--force`. `--project <dir>` manages an `AGENTS.md` block between `<!-- blood-forge:begin -->` and `<!-- blood-forge:end -->`.

## Self-install (repo root = this repo)

Rust (toolchain: cargo):

```powershell
cargo build --release --target x86_64-pc-windows-gnu --manifest-path rust\Cargo.toml
New-Item -ItemType Directory -Force rust\dist | Out-Null
Copy-Item rust\target\x86_64-pc-windows-gnu\release\editrs-*.exe rust\dist\ -Force
```

Create `rust\dist` first: in a clean tree it does not exist, and copying
several exes to a missing `rust\dist\` writes a single file named `dist`
instead of a directory — the installer then refuses all four Rust exes as
missing. (Go and Blood create their `dist` dirs themselves.)

Go (toolchain: go):

```powershell
Push-Location go
go build -o dist/edit-read.exe  ./cmd/edit-read
go build -o dist/edit-write.exe ./cmd/edit-write
go build -o dist/edit-regex.exe ./cmd/edit-regex
go build -o dist/edit-glob.exe  ./cmd/edit-glob
Pop-Location
```

Blood (toolchain: blood; builds via scratch staging only, never by hand):

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1
```

Python: no build step. The four shims `python\edit-*.py` and the package
`python\forgers_pkg\` must travel together (each shim puts its own directory
on `sys.path`). Run them as `python <path>\edit-read.py ...` — the shebang
is inert under PowerShell.

Install every built engine into the harness home (hash-verified, idempotent,
refuses before touching the target if a source is missing):

```powershell
pwsh -NoProfile -File scripts\install-to-tools.ps1 -TargetDir "$env:USERPROFILE\.config\muse\_tools\forgers"
```

Harness home after install: `C:\Users\nathan\.config\muse\_tools\forgers\`
holds the product and baseline tools (`blood-forge-*`, `editrs-*`, `edit-*`, `edit-*.py` +
`forgers_pkg\`). That copy is generated by the script only — never hand-patch
it; fix the repo engine and re-run the installer.

Verify the install from a foreign cwd — every engine must run
read/write/regex/glob with rc0:

```powershell
$F = "$env:USERPROFILE\.config\muse\_tools\forgers"
$names = @("blood-forge.exe","blood-forge-read.exe","blood-forge-write.exe","blood-forge-regex.exe","blood-forge-glob.exe","editrs-read.exe","editrs-write.exe","editrs-regex.exe","editrs-glob.exe","edit-read.exe","edit-write.exe","edit-regex.exe","edit-glob.exe","edit-read.py","edit-write.py","edit-regex.py","edit-glob.py","forgers_pkg\__init__.py")
$missing = @($names | Where-Object { -not (Test-Path -LiteralPath (Join-Path $F $_)) })
if ($missing) { throw "missing from harness home: $($missing -join ', ')" }
$work = Join-Path $env:TEMP "forgers-smoke-$PID"
New-Item -ItemType Directory -Force $work | Out-Null
$seed = Join-Path $work "seed.txt"
[IO.File]::WriteAllText($seed, "hello needle`nsecond line`n")
Push-Location $work
& "$F\editrs-read.exe" read $seed --head=1
& "$F\editrs-write.exe" write $seed --text "changed needle" --no-backup
& "$F\editrs-regex.exe" grep needle $seed
& "$F\editrs-glob.exe" glob "*.txt" "--root=$work"
[IO.File]::WriteAllText($seed, "hello needle`nsecond line`n")
Copy-Item $seed $work\go.txt -Force
& "$F\edit-read.exe" read $work\go.txt --head=1
& "$F\edit-write.exe" write $work\go.txt --text "changed needle" --no-backup
& "$F\edit-regex.exe" grep needle $work\go.txt
& "$F\edit-glob.exe" glob "*.txt" "--root=$work"
[IO.File]::WriteAllText($seed, "hello needle`nsecond line`n")
Copy-Item $seed $work\blood.txt -Force
& "$F\blood-forge-read.exe" read $work\blood.txt --head=1
& "$F\blood-forge-write.exe" write $work\blood.txt --text "changed needle" --no-backup
& "$F\blood-forge-regex.exe" grep needle $work\blood.txt
& "$F\blood-forge-glob.exe" glob "*.txt" "--root=$work"
[IO.File]::WriteAllText($seed, "hello needle`nsecond line`n")
Copy-Item $seed $work\py.txt -Force
python "$F\edit-read.py" read $work\py.txt --head=1
python "$F\edit-write.py" write $work\py.txt --text "changed needle" --no-backup
python "$F\edit-regex.py" grep needle $work\py.txt
python "$F\edit-glob.py" glob "*.txt" "--root=$work"
Pop-Location
```

## Invocation (same grammar in every engine)

One tool per operation family. A foreign op fails rc2 naming the tool's own
command set. Required positional arguments are parsed left to right and taken
verbatim; `--text` and `--from` are optional alternatives for write/append
payloads (see SPEC.md argument grammar).

```powershell
$F = "$env:USERPROFILE\.config\muse\_tools\forgers"

# Rust (baseline)
& "$F\editrs-read.exe"  read FILE.txt --head=20          # also --tail=N / --lines=A-B / --full
& "$F\editrs-read.exe"  check FILE.txt                   # bytes/bom/nl/json/sha256
& "$F\editrs-read.exe"  hash FILE.txt                    # <sha256>  <path>
& "$F\editrs-write.exe" write FILE.txt --text "hello" --no-backup
& "$F\editrs-write.exe" write FILE.txt --from payload.txt
& "$F\editrs-write.exe" append FILE.txt --text "more"
& "$F\editrs-write.exe" replace FILE.txt OLD NEW --count=1 --dry-run
& "$F\editrs-write.exe" set config.json server.port 8080 --type=int
& "$F\editrs-regex.exe" grep PATTERN FILE.txt            # prints path:line:text
& "$F\editrs-regex.exe" regex FILE.txt OLD NEW --count=1 # FILE first, unlike grep
& "$F\editrs-glob.exe"  glob "**/*.txt" --root=DIR

# Go — identical grammar, edit-*.exe
& "$F\edit-read.exe"  read FILE.txt --head=20
& "$F\edit-write.exe" write FILE.txt --from payload.txt
& "$F\edit-regex.exe" grep PATTERN FILE.txt
& "$F\edit-glob.exe"  glob "**/*.txt"

# Blood (product, default) — identical grammar, blood-forge-*.exe
& "$F\blood-forge-read.exe"  read FILE.txt --head=20
& "$F\blood-forge-write.exe" write FILE.txt --from payload.txt
& "$F\blood-forge-regex.exe" grep PATTERN FILE.txt
& "$F\blood-forge-glob.exe"  glob "**/*.txt"

# Python — identical grammar, python prefix required
python "$F\edit-read.py"  read FILE.txt --head=20
python "$F\edit-write.py" write FILE.txt --from payload.txt
python "$F\edit-regex.py" grep PATTERN FILE.txt
python "$F\edit-glob.py"  glob "**/*.txt"
```

Any tool, any subcommand: `<tool> <cmd> --help` exits 0 with the grammar.
Run that instead of guessing flags.

## Parity contract (summary — SPEC.md is normative)

- Exit codes identical in all engines: `0` success/help, `1` check-bad /
  grep no-match / glob no-match, `2` everything else (stderr
  `{prog}: error: ...`, stdout stays clean).
- Stdout is UTF-8 without BOM. Newlines and encodings are preserved per file
  (UTF-16 with BOM, UTF-8, Latin-1 byte-preserving); new files use LF.
  Binary files (NUL in first 8 KB) refuse rc2; `grep` skips them.
- Writes are atomic (temp file + rename) with a `<file>.pre-edit.bak` backup
  unless `--no-backup`. Guards `--count=N|>=N|any` (default exact 1) and
  `--hash=PREFIX` fail rc2 and leave the target byte-identical.
- Lines over 200 chars elide to 200 chars + `...[+N chars]` unless `--full`.
- The one intentional asymmetry is regex power, not semantics: Python alone
  accepts backreferences; Python+Rust accept lookahead; Go/Blood (RE2)
  refuse rc2 naming the construct. An expected refusal is a parity pass.
- PowerShell gotcha: non-ASCII `--text` can mangle. Use `--from FILE` for
  non-ASCII payloads (or call the exe via Python `subprocess`).

Full contract: [SPEC.md](SPEC.md). Design rationale and rejected alternatives:
[docs/BLOOD-FORGE-DESIGN.md](docs/BLOOD-FORGE-DESIGN.md) (current; [FORGERS-DESIGN.md](FORGERS-DESIGN.md) is superseded history).

## Re-run the benchmarks

```powershell
python evals\bench\run_honest_bench.py --reps 15   # repo root; writes BENCHMARKS.md/.json/.csv
```

Label the table STALE and regenerate after any engine version change, host
change, or 90 days. Never hand-edit the generated numbers.
