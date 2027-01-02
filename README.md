# blood-forge

Ultra-fast, BOM-proof, guarded read/write/regex/glob file tooling **written in Blood** — one frozen contract ([SPEC.md](SPEC.md)), atomic writes, count/hash guards that refuse instead of clobbering. Rust, Go and Python live in this repo as benchmark baselines, not as the product.

---

[Quickstart](#quickstart) · [Install / agent setup](#install--agent-setup) · [Commands](#commands) · [Guarantees](#guarantees) · [Benchmarks](#benchmarks) · [Build and test](#build-and-test) · [Layout](#layout) · [Docs](#docs) · [License](#license)

## Quickstart

Requires the Blood toolchain (`blood 0.0.30` verified; `%LOCALAPPDATA%\Programs\Blood\bin\blood.exe` on Windows by default, or the Windows x64 zip from [anomalyco/blood releases](https://github.com/anomalyco/blood/releases)). From the repo root:

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1   # builds blood\dist\blood-forge*.exe + smoke
.\blood\dist\blood-forge.exe write hello.txt --text "hello blood-forge"
.\blood\dist\blood-forge.exe replace hello.txt blood-forge tools --count 1
.\blood\dist\blood-forge-read.exe check hello.txt
```

No toolchain handy? Each GitHub release ships Windows x64 builds of the five tool binaries (unsigned) plus `blood-forge-install.exe`, a sixth binary that installs the tools and generates agent skill files for you (no PATH needed). Download the assets and skip the build.

Per-ability binaries (`blood-forge-read.exe`, `-write`, `-regex`, `-glob`) refuse foreign commands rc2; the unified `blood-forge.exe` accepts every command. Repeating the `replace` above refuses rc2 and changes nothing:

```text
blood-forge: error: hello.txt: count guard failed (expected 1, found 0); file untouched
```

## Install / agent setup

From the `v0.2.8` release assets, run the installer (no Blood toolchain and no PATH required):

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

The installer is a Blood-native CLI, not a GUI or MCP server. Its embedded skill payload is generated from [skills/blood-forge/](skills/blood-forge/) and checked with `python scripts\sync-install-payload.py --check`.

For repo-level agent guidance (selection rules, probing, building all engines), see [docs/AGENT-GUIDE.md](docs/AGENT-GUIDE.md). The Codex/OpenCode/Muse adapter mirrors live in [adapters/](adapters/).

## Commands

Minimal reference — [SPEC.md](SPEC.md) is the contract.

- read tool: `read` (head/tail/line windows, `--full` opts out of 200-char elision), `check`, `hash`
- write tool: `write`, `append`, `replace`, `json-set` (`set`), `toml-set`, `env-set`, `delete`, `rename`, `strip-bom`, `batch` (JSON ops on stdin/file; validate-all-then-write)
- regex tool: `grep` (literal or regex, `-i`, `--max`, directory recursion), `regex` (regex replace)
- glob tool: `glob`

Two surfaces, one engine: `blood-forge.exe <command> ...` for everything, or the per-ability binary for one ability only. `serve` is retired and refused rc2. There is no shell-execution command.

## Guarantees

- UTF-8 output without BOM; BOM stripped on read. Encoding tiers round-trip per SPEC: UTF-16LE/BE with BOM preserved, Latin-1 byte-preserving, binary (NUL in first 8 KB) refused by read/write and skipped by grep.
- Per-file newline style preserved (CRLF stays CRLF). Writes atomic (temp file in same directory + rename, no leftovers); backup to `<file>.pre-edit.bak` unless `--no-backup`.
- Count guard `--count=N|>=N|any` (default exact 1) and `--hash=<prefix>` guard: any failure exits rc2, target byte-identical.
- Mutations serialize per target file across processes (OS-released lock keyed by path hash); a stale hash guard after a landed edit fails rc2 instead of clobbering.
- `batch` validates every op in memory first (including regex compile) — any failure writes nothing.
- Regex refusals are explicit rc2 naming the construct (backreferences/lookahead unsupported in the Blood RE2-style engine); never a silent literal fallback. Full table: [SPEC.md](SPEC.md).

## Benchmarks

Latest measured run: 2027-01-02 02:23 UTC (v0.2.8 candidate working tree; head `23fec6a`, 29 dirty files at generation, per-binary SHA-256 pins in the report), honest CLI-spawn bench (`python evals/bench/run_honest_bench.py --reps 15`, parity checked, errors 0) on the patched Blood toolchain (`blood 0.0.30 #5d27ccc9`: static-CRT link + minimal Windows entry). **Blood wins all 8 operations against Rust, Go and Python** in this run: spawn floor 7.986 ms vs Rust 8.694 / Go 12.001 / Python 39.738, and lowest median on every read/write/regex/glob op (`write_small` is within the 1.05x tie band with Rust: Blood 11.765 vs Rust 12.233). Blood tool binaries are unchanged from v0.2.7; the Rust baseline was rebuilt against the refreshed `Cargo.lock`. Full tables and scorecard: [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md), [docs/reports/BENCHMARKS.md](docs/reports/BENCHMARKS.md); raw data: [docs/reports/benchmarks.json](docs/reports/benchmarks.json).

| Op | Rust | Go | **Blood** | Python |
|---|---:|---:|---:|---:|
| startup_help | 8.694 | 12.001 | **7.986** | 39.738 |
| read_small | 8.742 | 12.377 | **8.32** | 39.225 |
| read_large | 9.572 | 13.411 | **8.648** | 40.496 |
| write_small | 12.233 | 14.981 | **11.765** | 44.005 |
| write_large | 30.921 | 36.201 | **23.532** | 72.385 |
| regex_search | 114.077 | 131.717 | **71.716** | 161.32 |
| regex_replace | 167.889 | 55.772 | **42.836** | 137.968 |
| glob_tree | 13.494 | 20.409 | **12.407** | 76.951 |

_Median ms per invocation; bold = lowest median (Blood on all 8 in this run; `write_small` ties Rust within 1.05x). See [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md) for spread, parity and the host-load note._

## Build and test

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1            # stock Blood 0.0.30: six binaries into blood\dist\ + smoke
python evals\blood\run_blood_evals.py                    # SPEC suite vs Blood: 197 pass / 0 fail / 6 skip
python evals\install\run_install_evals.py                # installer contract suite: 27/27
python scripts\sync-install-payload.py --check           # embedded skill payload matches skills\blood-forge\
python scripts\check-doc-links.py                         # relative Markdown links resolve
python evals\test_bench_gate.py                          # bench gate unit tests
python evals\bench\run_honest_bench.py --reps 15         # head-to-head vs baselines; writes docs\reports\BENCHMARKS.md/.json/.csv
```

Canonical benchmark binaries use the patched dev toolchain (`pwsh -NoProfile -File toolchain\build-toolchain.ps1`, then `pwsh -NoProfile -File scripts\build-blood-dev.ps1`); `scripts\build-blood.ps1` is the released-0.0.30 build (same forge source, slower dynamic-CRT spawn floor). For benchmark provenance, set `BLOOD_EXE` to the patched compiler when running the bench. Baselines (for benchmarks/differential testing only — see [baselines/README.md](baselines/README.md)): Rust `cargo build --release --target x86_64-pc-windows-gnu --manifest-path rust\Cargo.toml`, Go `go build` in `go\`, Python shims need no build. Local benchmarks use the GNU target above. CI uses the Windows runner’s default MSVC target and runs the per-engine suites, installer checks, adapter smokes, and a differential/adversarial parity job.

## Layout

| Path | What |
|---|---|
| `blood/` | **The product.** `common/read/write/regex/glob/main.blood` + entry launchers (`install.blood` for the installer); builds to `blood/dist/blood-forge*.exe` + `blood-forge-install.exe` |
| `skills/blood-forge/` | Installable harness skill payload (`SKILL.md`/`AGENTS.md` templates with embedded absolute binary path), synced into `blood/install_payload.blood` by `scripts/sync-install-payload.py` |
| `SPEC.md` | Frozen contract (commands, guards, exit codes) — normative |
| `rust/`, `go/`, `python/` | Benchmark baselines (same SPEC contract) |
| `adapters/` | Harness adapters (opencode/muse/codex) over the Python baseline |
| `evals/` | SPEC suites, differential/adversarial runners, installer evals, honest bench |
| `scripts/` | `build-blood.ps1` (product build+smoke), `build-blood-dev.ps1`, `install-to-tools.ps1`, `sync-install-payload.py`, `check-doc-links.py` |
| `toolchain/` | Patched Blood dev toolchain builder and patches for canonical bench builds |
| `docs/` | Design/bench/optimization/research docs, [agent guide](docs/AGENT-GUIDE.md), [generated benchmark reports](docs/reports/), and [superseded history](docs/history/) |
| `.github/workflows/ci.yml` | Windows CI: Blood/rust/go/python suites, installer payload + evals, adapters, parity gates |

## Docs

- [docs/AGENT-GUIDE.md](docs/AGENT-GUIDE.md) — selection rules, install, build, probing for agents
- [docs/BLOOD-FORGE-DESIGN.md](docs/BLOOD-FORGE-DESIGN.md) — naming/layout decisions and why
- [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md) — measured head-to-head results and gaps
- [docs/reports/BENCHMARKS.md](docs/reports/BENCHMARKS.md) — generated per-op bench detail ([raw JSON](docs/reports/benchmarks.json), [CSV](docs/reports/benchmarks.csv))
- [docs/BLOOD-OPTIMIZATION.md](docs/BLOOD-OPTIMIZATION.md) — optimization rounds and measurements · [docs/BLOOD-RESEARCH.md](docs/BLOOD-RESEARCH.md) — toolchain/stdlib findings
- [skills/blood-forge/SKILL.md](skills/blood-forge/SKILL.md) — installable harness skill · [docs/history/FORGERS-DESIGN.md](docs/history/FORGERS-DESIGN.md) — superseded parity-era design (history)

## License

MIT — see [LICENSE](LICENSE).