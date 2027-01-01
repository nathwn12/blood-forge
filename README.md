# blood-forge

Ultra-fast, BOM-proof, guarded read/write/regex/glob file tooling **written in Blood** — one frozen contract ([SPEC.md](SPEC.md)), atomic writes, count/hash guards that refuse instead of clobbering. Rust, Go and Python live in this repo as benchmark baselines, not as the product.

---

[Quickstart](#quickstart) · [Commands](#commands) · [Guarantees](#guarantees) · [Benchmarks](#benchmarks) · [Build](#build) · [Layout](#layout) · [Docs](#docs)

## Quickstart

Requires the Blood toolchain (`blood 0.0.30` verified; `%LOCALAPPDATA%\Programs\Blood\bin\blood.exe` on Windows). From the repo root:

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1   # builds blood\dist\blood-forge*.exe + smoke
.\blood\dist\blood-forge.exe write hello.txt --text "hello blood-forge"
.\blood\dist\blood-forge.exe replace hello.txt blood-forge tools --count 1
.\blood\dist\blood-forge-read.exe check hello.txt
```

Per-ability binaries (`blood-forge-read.exe`, `-write`, `-regex`, `-glob`) refuse foreign commands rc2; the unified `blood-forge.exe` accepts every command. Repeating the `replace` above refuses rc2 and changes nothing:

```text
blood-forge: error: hello.txt: count guard failed (expected 1, found 0); file untouched
```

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

Measured 2027-01-01, honest CLI-spawn bench (`python evals/bench/run_honest_bench.py --reps 15`, parity checked, errors 0). Blood beats Python 8/8 and Go 8/8, wins `write_large`, `regex_search` and `regex_replace` against every engine, and trails Rust only on the five startup-dominated small ops (~1.2–2.0 ms process-spawn floor — the Blood 0.0.30 runtime-init floor, not app code). The regex_replace median is load-sensitive in the bench sandbox — see the variance note in [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md). Full table and scorecard: [docs/BLOOD-BENCH.md](docs/BLOOD-BENCH.md); raw data: [benchmarks.json](benchmarks.json).

| Op | Rust | Go | **Blood** | Python |
|---|---:|---:|---:|---:|
| read_small | 8.33 | 11.32 | **10.22** | 34.68 |
| write_large | 27.67 | 31.46 | **25.05** | 60.41 |
| regex_search | 101.92 | 116.38 | **64.96** | 134.89 |
| glob_tree | 10.37 | 16.52 | **12.33** | 58.75 |

_Median ms per invocation; bold = the product column, not the winner. See BLOOD-BENCH.md for all 8 ops._

## Build

```powershell
pwsh -NoProfile -File scripts\build-blood.ps1            # product: blood\dist\blood-forge*.exe (--release --opt 3 --lto thin)
python evals\blood\run_blood_evals.py                    # SPEC suite vs Blood: 197 pass / 0 fail / 6 skip
python evals\bench\run_honest_bench.py                   # head-to-head vs baselines (regenerates BENCHMARKS.*)
```

Baselines (for benchmarks/differential testing only — see [baselines/README.md](baselines/README.md)): Rust `cargo build --release --manifest-path rust\Cargo.toml`, Go `go build` in `go\`, Python shims need no build.

## Layout

| Path | What |
|---|---|
| `blood/` | **The product.** `common/read/write/regex/glob/main.blood` + entry launchers; builds to `blood/dist/blood-forge*.exe` |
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
