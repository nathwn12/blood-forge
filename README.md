# blood-forge

Ultra-fast, BOM-proof, guarded read/write/regex/glob file tooling **written in Blood** — one frozen contract ([SPEC.md](SPEC.md)), atomic writes, count/hash guards that refuse instead of clobbering. Rust, Go and Python live in this repo as benchmark baselines, not as the product.

---

[Quickstart](#quickstart) · [Install / agent setup](#install--agent-setup) · [Commands](#commands) · [Guarantees](#guarantees) · [Benchmarks](#benchmarks) · [Build](#build) · [Layout](#layout) · [Docs](#docs) · [License](#license)

## Quickstart

Requires the Blood toolchain (`blood 0.0.30` verified; `%LOCALAPPDATA%\Programs\Blood\bin\blood.exe` on Windows, or the Windows x64 zip from [anomalyco/blood releases](https://github.com/anomalyco/blood/releases)). From the repo root:

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1   # builds blood\dist\blood-forge*.exe + smoke
.\blood\dist\blood-forge.exe write hello.txt --text "hello blood-forge"
.\blood\dist\blood-forge.exe replace hello.txt blood-forge tools --count 1
.\blood\dist\blood-forge-read.exe check hello.txt
```

No toolchain handy? The GitHub release ships Windows x64 builds of the five tool binaries (unsigned); plus `blood-forge-install.exe`, a sixth binary that installs the tools and generates agent skill files for you (no PATH needed). Download the release assets and skip the build.

Per-ability binaries (`blood-forge-read.exe`, `-write`, `-regex`, `-glob`) refuse foreign commands rc2; the unified `blood-forge.exe` accepts every command. Repeating the `replace` above refuses rc2 and changes nothing:

```text
blood-forge: error: hello.txt: count guard failed (expected 1, found 0); file untouched
```

## Install / agent setup

From the `v0.2.7` release assets, run the installer (no Blood toolchain and no PATH required):

```powershell
.\blood-forge-install.exe                              # auto-detect global harnesses
.\blood-forge-install.exe --all                        # all global harness targets
.\blood-forge-install.exe --codex --opencode --muse --t3
.\blood-forge-install.exe --project <dir>              # also manage AGENTS.md block
.\blood-forge-install.exe --status                     # show what is installed
.\blood-forge-install.exe --uninstall                  # remove managed files
.\blood-forge-install.exe --dry-run                    # preview without writing
.\blood-forge-install.exe --json                       # machine-readable output
```

Targets: `--codex`, `--opencode`, `--muse`, `--t3`, `--agents`, `--claude`, `--all`, `--project <dir>`, `--skill-dir <dir>`. Other options: `--home <dir>`, `--bin-dir <dir>`, `--source <dir>`, `--force`, `--quiet`, `--help`, `--version`. Exit codes: `0` / `1` / `2`.

Default (no flags) installs the 5 tool binaries into `%LOCALAPPDATA%\Programs\blood-forge\bin` and writes an installable `SKILL.md` into each detected harness skill dir: Codex `~/.agents/skills` + `~/.codex/skills`, OpenCode `~/.config/opencode/skills`, Muse `~/.config/muse/skills`, T3 `~/.agents/skills`, Claude `~/.claude/skills`. Each generated skill embeds the absolute binary path, so adding the bin dir to PATH is optional. Managed files carry `<!-- blood-forge-install:managed -->` and `--project <dir>` manages an `AGENTS.md` block between `<!-- blood-forge:begin -->` and `<!-- blood-forge:end -->`; unmanaged files are never overwritten without `--force`.

## Commands

Minimal reference — [SPEC.md](SPEC.md) is the contract.

- read tool: `read` (head/tail/line windows, `--full` opts out of 200-char elision), `check`, `hash`
- write tool: `write`, `append`, `replace`, `json-set`, `toml-set`, `env-set`, `delete`, `rename`, `strip-bom`, `batch` (JSON ops on stdin/file; validate-all-then-write)
- regex tool: `grep` (literal or regex, `-i`, `--max`, directory recursion), `regex` (regex replace)
- glob tool: `glob`

Two surfaces, one engine: `blood-forge.exe <command> ...` for everything, or the per-ability binary for one ability only.

## Guarantees

- UTF-8 output without BOM; BOM stripped on read. Encoding tiers round-trip per SPEC: UTF-16LE/BE with BOM preserved, Latin-1 byte-preserving, binary (NUL in first 8 KB) refused by read/write and skipped by grep.
- Per-file newline style preserved (CRLF stays CRLF). Writes atomic (temp file in same directory + rename, no leftovers); backup to `<file>.pre-edit.bak` unless `--no-backup`.
- Count guard `--count=N|>=N|any` (default exact 1) and `--hash=<prefix>` guard: any failure exits rc2, target byte-identical.
- Mutations serialize per target file across processes (OS-released lock keyed by path hash); a stale hash guard after a landed edit fails rc2 instead of clobbering.
- `batch` validates every op in memory first (including regex compile) — any failure writes nothing.
- Regex refusals are explicit rc2 naming the construct (backreferences/lookahead unsupported in the Blood RE2-style engine); never a silent literal fallback. Full table: [SPEC.md](SPEC.md).

## Benchmarks

Measured 2027-01-01 (latest run 18:20 UTC), honest CLI-spawn bench (`python evals/bench/run_honest_bench.py --reps 15`, parity checked, errors 0) on the patched Blood toolchain (`blood 0.0.30 #5d27ccc9`: static-CRT link + minimal Windows entry). **Blood wins all 8 operations against Rust, Go and Python** on this run: spawn floor 10.161 ms vs Rust 11.493 / Go 17.335 / Python 45.916, and faster on every read/write/regex/glob op. This run followed the completed round-6 Blood optimizations (direct path lock offsets and absolute-glob suffix walk); the raw tables carry the per-op spread from host load, detailed in [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md). Full table and scorecard: [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md); raw data: [benchmarks.json](benchmarks.json).

| Op | Rust | Go | **Blood** | Python |
|---|---:|---:|---:|---:|
| startup_help | 11.493 | 17.335 | **10.161** | 45.916 |
| read_small | 11.838 | 16.557 | **10.121** | 44.041 |
| read_large | 16.749 | 22.161 | **14.603** | 62.806 |
| write_small | 32.642 | 45.032 | **29.731** | 98.637 |
| write_large | 56.512 | 60.02 | **42.927** | 111.757 |
| regex_search | 140.28 | 150.743 | **80.076** | 170.869 |
| regex_replace | 143.126 | 51.302 | **40.441** | 102.724 |
| glob_tree | 12.928 | 19.686 | **10.943** | 62.171 |

_Median ms per invocation; bold = winner (Blood on all 8 in the committed run). See BLOOD-BENCH.md for spread, parity and the host-load note._

## Build

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1            # product: blood\dist\blood-forge*.exe + blood-forge-install.exe (--release --opt 3 --lto thin)
python evals\blood\run_blood_evals.py                    # SPEC suite vs Blood: 197 pass / 0 fail / 6 skip
python evals\bench\run_honest_bench.py --reps 15        # head-to-head vs baselines (regenerates BENCHMARKS.*)
```

Canonical bench binaries use the patched toolchain (`toolchain/build-toolchain.ps1` + `scripts/build-blood-dev.ps1`); `scripts/build-blood.ps1` remains the released-0.0.30 build (same forge source, slower dynamic-CRT spawn floor). Baselines (for benchmarks/differential testing only — see [baselines/README.md](baselines/README.md)): Rust `cargo build --release --manifest-path rust\Cargo.toml`, Go `go build` in `go\`, Python shims need no build.

## Layout

| Path | What |
|---|---|
| `blood/` | **The product.** `common/read/write/regex/glob/main.blood` + entry launchers (`install.blood` for the installer); builds to `blood/dist/blood-forge*.exe` + `blood-forge-install.exe` |
| `skills/blood-forge/` | Installable harness skill payload (`SKILL.md`/`AGENTS.md` templates with embedded absolute binary path), synced into `blood/install_payload.blood` by `scripts/sync-install-payload.py` |
| `SPEC.md` | Frozen contract (commands, guards, exit codes) — normative |
| `rust/`, `go/`, `python/` | Benchmark baselines (same SPEC contract) |
| `adapters/` | Harness adapters (opencode/muse/codex) over the Python baseline |
| `evals/` | SPEC suites, differential/adversarial runners, honest bench |
| `scripts/` | `build-blood.ps1` (product build+smoke), `install-to-tools.ps1` |

## Docs

- [docs/BLOOD-RESEARCH.md](docs/BLOOD-RESEARCH.md) — latest Blood toolchain/stdlib findings
- [docs/BLOOD-FORGE-DESIGN.md](docs/BLOOD-FORGE-DESIGN.md) — naming/layout decisions and why
- [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md) — measured head-to-head results and gaps
- [BENCHMARKS.md](BENCHMARKS.md) — generated per-op bench detail · [SKILL.md](SKILL.md) — agent usage/install · [FORGERS-DESIGN.md](FORGERS-DESIGN.md) — superseded parity-era design (history)

## License

MIT — see [LICENSE](LICENSE).
