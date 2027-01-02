# blood-forge agent guide

This is the repo-level guide for choosing, installing and probing blood-forge.
The installable harness skill lives in [skills/blood-forge/SKILL.md](../skills/blood-forge/SKILL.md);
the product contract is [SPEC.md](../SPEC.md).

**Default to Blood.** blood-forge is the product: `blood-forge.exe` (all commands)
and the four ability binaries `blood-forge-{read,write,regex,glob}.exe`. Rust, Go
and Python are benchmark baselines implementing the same contract. Latest
measured per-operation winners are in [reports/BENCHMARKS.md](reports/BENCHMARKS.md)
and the human summary is in [BLOOD-BENCH.md](BLOOD-BENCH.md).

## Selection rules (first match wins)

1. **Explicit preference.** If the caller names an engine or binary, use it.
   Stats never override a stated preference.
2. **Capability outranks speed.** A backreference pattern needs Python.
   A lookahead pattern needs Python or Rust. RE2-safe patterns work in any
   engine; unsupported constructs refuse rc2 naming the construct.
3. **Availability.** Use an engine actually built or installed on this host.
4. **Per-operation winner** from the latest measured report for this
   host/platform. Windows numbers never transfer to another OS or architecture.
5. **Tie-break** within 1.05x: Blood (product), lower spawn cost, then Rust,
   Go, Python.

**Fallback when the Blood binary is missing or fails to run:** Rust, then Go,
then Python. Tell the caller on stderr when you fall back; never substitute
silently mid-operation. Python is the last resort and needs only `python` on
PATH.

## Probe before use

```powershell
python --version; go version; cargo --version; blood -V
rustup target list --installed   # x86_64-pc-windows-gnu is needed for the AGENTS.md Rust build command
Get-ChildItem "$env:LOCALAPPDATA\Programs\blood-forge\bin" -ErrorAction SilentlyContinue
```

Smoke a foreign-cwd read before trusting an install:

```powershell
$probe = Join-Path $env:TEMP "blood-forge-probe.txt"
[IO.File]::WriteAllText($probe, "hello needle`n")
& "$env:LOCALAPPDATA\Programs\blood-forge\bin\blood-forge-read.exe" read $probe --head=1
```

## Install from release assets

Download the six Windows x64 assets from the latest GitHub release, then run
the installer. No Blood toolchain and no PATH edit are required:

```powershell
.\blood-forge-install.exe                              # auto-detect global harnesses
.\blood-forge-install.exe --all                        # all global harness targets
.\blood-forge-install.exe --codex --opencode --muse --t3
.\blood-forge-install.exe --project <dir>              # also manage an AGENTS.md block
.\blood-forge-install.exe --status --json              # read-only installed state
.\blood-forge-install.exe --dry-run                    # preview without writing
.\blood-forge-install.exe --uninstall                  # remove managed files
```

Targets: `--codex`, `--opencode`, `--muse`, `--t3`, `--agents`, `--claude`,
`--all`, `--project <dir>`, `--skill-dir <dir>`. Options: `--home <dir>`,
`--bin-dir <dir>`, `--source <dir>`, `--status`, `--uninstall`, `--dry-run`,
`--force`, `--quiet`, `--json`, `--help`, `--version`. Exit codes: 0 ok,
1 error, 2 usage.

Default (no flags) installs the five tool binaries into
`%LOCALAPPDATA%\Programs\blood-forge\bin` and writes a managed
`SKILL.md` with the absolute binary path embedded into each detected harness
skill dir: Codex `~/.agents/skills` + `~/.codex/skills`, OpenCode
`~/.config/opencode/skills`, Muse `~/.config/muse/skills`, T3
`~/.agents/skills`, Claude `~/.claude/skills`. Managed files carry
`<!-- blood-forge-install:managed -->`; unmanaged files are never overwritten
without `--force`. `--project <dir>` manages an `AGENTS.md` block between
`<!-- blood-forge:begin -->` and `<!-- blood-forge:end -->`.

## Build from the repo

Stock Blood 0.0.30 build (all six binaries into `blood\dist\` by default):

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1
```

Canonical benchmark builds use the patched toolchain (see
[toolchain/README.md](../toolchain/README.md)):

```powershell
pwsh -NoProfile -File toolchain\build-toolchain.ps1
pwsh -NoProfile -File scripts\build-blood-dev.ps1
```

Rust baseline (create `rust\dist` first):

```powershell
cargo build --release --target x86_64-pc-windows-gnu --manifest-path rust\Cargo.toml
New-Item -ItemType Directory -Force rust\dist | Out-Null
Copy-Item rust\target\x86_64-pc-windows-gnu\release\editrs-*.exe rust\dist\ -Force
```

Go baseline (stdlib only):

```powershell
Push-Location go
go build -o dist/edit-read.exe  ./cmd/edit-read
go build -o dist/edit-write.exe ./cmd/edit-write
go build -o dist/edit-regex.exe ./cmd/edit-regex
go build -o dist/edit-glob.exe  ./cmd/edit-glob
Pop-Location
```

Python baseline: no build step. The four `python/edit-*.py` shims and
`python/forgers_pkg/` travel together (stdlib only). Run them as
`python <path>\edit-read.py ...`; the shebang is inert under PowerShell.

Optional all-engine harness copy (hash-verified, idempotent, refuses before
touching the target if a source is missing):

```powershell
pwsh -NoProfile -File scripts\install-to-tools.ps1 -TargetDir "$env:USERPROFILE\.config\muse\_tools\forgers"
```

That directory is a generated consumer: never hand-patch it; fix the repo
engine and re-run the script. The release installer above is the normal
global-harness path and installs the five Blood tools only.

## Invocation grammar

One tool per operation family. A per-ability binary refuses a foreign
command rc2 naming its allowed commands; the unified `blood-forge.exe`
accepts every command. Run `<tool> <cmd> --help` instead of guessing flags.

```powershell
$BF = "$env:LOCALAPPDATA\Programs\blood-forge\bin"

# Product (Blood) - unified or per-ability
& "$BF\blood-forge.exe" read FILE.txt --head=20
& "$BF\blood-forge.exe" check FILE.txt
& "$BF\blood-forge.exe" hash FILE.txt
& "$BF\blood-forge.exe" write FILE.txt --text "hello" --no-backup
& "$BF\blood-forge.exe" write FILE.txt --from payload.txt
& "$BF\blood-forge.exe" append FILE.txt --text "more"
& "$BF\blood-forge.exe" replace FILE.txt OLD NEW --count=1 --dry-run
& "$BF\blood-forge.exe" json-set config.json server.port 8080 --type=int
& "$BF\blood-forge.exe" batch --ops ops.json --dry-run
& "$BF\blood-forge.exe" grep PATTERN FILE.txt
& "$BF\blood-forge.exe" regex FILE.txt OLD NEW --count=1
& "$BF\blood-forge.exe" glob "**/*.txt" --root=DIR

& "$BF\blood-forge-read.exe"  read FILE.txt --head=20
& "$BF\blood-forge-write.exe" replace FILE.txt OLD NEW --count=1 --hash=PREFIX
& "$BF\blood-forge-regex.exe" grep PATTERN FILE.txt
& "$BF\blood-forge-glob.exe"  glob "**/*.txt" --root=DIR
```

Baselines use the same positional grammar: Rust `editrs-*.exe`, Go
`edit-*.exe`, Python `python edit-*.py`. A bare payload positional is
supported for `write`/`append`; `--text` and `--from` are optional
alternatives. Non-ASCII `--text` can mangle through PowerShell; use
`--from FILE` or Python `subprocess` for non-ASCII payloads.

## Contract and refusals (summary; SPEC.md is normative)

- Exit codes are identical in all engines: `0` success/help, `1` check-bad
  or grep/glob no-match, `2` everything else (stderr `{prog}: error: ...`,
  stdout stays clean).
- Stdout is UTF-8 without BOM. Encodings and newline styles are preserved per
  file (UTF-8, UTF-16 with BOM, Latin-1 byte-preserving; new files use LF).
  Files with a NUL byte in the first 8 KB are refused by read/write-style ops
  and skipped by grep.
- Writes are atomic (temp file in the same directory + rename) with a
  `<file>.pre-edit.bak` backup unless `--no-backup`. Guards `--count=N|>=N|any`
  (default exact 1) and `--hash=PREFIX` fail rc2 and leave the target
  byte-identical.
- Lines over 200 chars elide to 200 chars + `...[+N chars]` unless `--full`.
- Regex power is the only intentional asymmetry: Python alone accepts
  backreferences; Python and Rust accept lookahead; Go and Blood refuse
  unsupported constructs rc2 naming the construct.
- There is no `serve` command and no shell execution command; `serve` refuses
  rc2 per SPEC.md.

Full contract: [SPEC.md](../SPEC.md). Current design:
[BLOOD-FORGE-DESIGN.md](BLOOD-FORGE-DESIGN.md). Superseded history:
[history/FORGERS-DESIGN.md](history/FORGERS-DESIGN.md).

## Re-run the benchmarks

```powershell
python evals\bench\run_honest_bench.py --reps 15   # repo root; writes docs\reports\BENCHMARKS.md/.json/.csv
```

Label tables STALE and regenerate after any engine version change, host
change, or 90 days. Never hand-edit generated numbers.