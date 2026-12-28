# forgers

Guarded file editing as **individual per-ability tools** — `read`, `write`, `regex`, `glob` — implemented four times (Rust, Go, Blood, Python) against one frozen contract ([SPEC.md](SPEC.md)). Same commands, flags, guards, batch payloads, and diffs in every engine; engines differ only in speed, and each ability ships as its own binary/script.

> **Soft-reset (2026-12-27).** Forgers used to be one binary per language exposing every command. That shape is retired: each ability is now a separate tool with its own CLI surface, its own eval suite, and its own bench. The daemon (`serve`) surface went with the monolith — see [What's retired](#whats-retired).

## The four tools

| Tool | Rust | Go | Blood | Python | Commands |
| --- | --- | --- | --- | --- | --- |
| read | `editrs-read` | `edit-read` | `editblood-read` | `editpy-read` | `read` (head/tail/lines, elision/`--full`), `check`, `hash` |
| write | `editrs-write` | `edit-write` | `editblood-write` | `editpy-write` | `replace`, `set`/`json-set`, `toml-set`, `env-set`, `write`, `append`, `delete`, `rename`, `strip-bom`, `batch` |
| regex | `editrs-regex` | `edit-regex` | `editblood-regex` | `editpy-regex` | `grep` (literal/regex, `-i`, `--max`, dir recurse), `regex` replace |
| glob | `editrs-glob` | `edit-glob` | `editblood-glob` | `editpy-glob` | `glob` |

Each tool exposes **only its own ability**. A foreign command is refused rc2 naming the tool's own commands:

```
$ editrs-read replace a.txt a b
editrs-read: error: argument op: invalid choice: 'replace' (choose from 'read', 'check', 'hash')
```

Errors carry the per-tool prefix (`editpy-write: error: …`). `--help` prints per-tool usage, rc0. `batch` (write tool) still accepts an internal `regex` op, and `grep` (regex tool) still recurses directories — SPEC completeness is per-ability, not per-subcommand.

## Quickstart

Build all four homes (pick any; all implement the same SPEC):

```powershell
# Rust (default engine)
cd rust; cargo build --release --target x86_64-pc-windows-gnu
# -> target\x86_64-pc-windows-gnu\release\editrs-{read,write,regex,glob}.exe

# Go
cd go; go build -o dist/edit-read.exe ./cmd/edit-read   # repeat per tool, or: go build ./cmd/...

# Blood (builds all 4 to blood\dist\, refuses to touch tracked paths)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-blood.ps1

# Python (no build step)
python python\edit-read.py read hello.txt
```

Optional Whizzler build (Rust, from `rust/`): `whizzler build --release --target x86_64-pc-windows-msvc`
Whizzler is a drop-in cargo replacement (same `Cargo.toml`/`Cargo.lock`); revert per-build with `--codegen llvm` or plain `cargo`.

```powershell
editrs-write replace hello.txt hello HELLO --count 1
# hello.txt: 1 replacement(s) applied
editrs-read check hello.txt
# hello.txt: bytes=11 bom=false nl=LF json=- sha256=a6ff7376c7df
editrs-regex grep 'ne+dle' src/
editrs-glob '**/*.txt'
```

From the repo root, Python entries work from any cwd: `python Q:\…\python\edit-read.py read <abs-file>`.

## Layout

```
forgers/
|-- rust/       # editrs-{read,write,regex,glob}: src\lib.rs gate + src\bin\ thin mains,
|               #   modules common/read/write/regex/glob.rs, Cargo [[bin]] x4
|-- go/         # edit-{read,write,regex,glob}: cmd\ thin mains, internal\forger\ modules
|-- blood/      # editblood-{read,write,regex,glob}: edit-{ability}.blood entries
|               #   (namespace editblood.<tool>) over common/read/write/regex/glob.blood
|-- python/     # editpy-{read,write,regex,glob}: edit-{ability}.py entries over
|               #   forgers_pkg\{common,read,write,regex,glob,cli}.py
|-- evals/      # reusable testing ground (below): shared fixtures + per-home suites/benches
|-- scripts/    # build-blood.ps1 (4-tool scratch build); smoke-parity.py (retired with monolith, see below)
|-- results/    # hailmary sweeps (before/after evidence), gauntlet, race runners
`-- SPEC.md     # the contract all 16 tools implement
```

Module map per home: `common` (encoding sniff/decode/encode, locks, guards, count-spec, hash) is shared plumbing; `read`/`write`/`regex`/`glob` hold the ability; a thin entry file gates the CLI per tool. Splits were verbatim moves (AST/line-multiset verified per home) — no logic changed en route.

## Guarantees (SPEC, all tools)

- UTF-8 output without BOM; BOM stripped on read; UTF-16/Latin-1 round-trips per SPEC tiers; binary files (NUL in first 8 KB) refused by read/write, skipped by grep.
- Per-file newline style preserved (CRLF stays CRLF); writes atomic (temp + rename, no leftovers); backup to `<file>.pre-edit.bak` unless `--no-backup`.
- Count guard `--count=N|>=N|any` (default exact 1) and `--hash=<prefix>` guard: failure → nonzero exit, target byte-identical, error names the op/index.
- `batch` is all-or-nothing: every op validates in memory first; any failure writes nothing. Diffs are `git apply`-clean (LF, CRLF, and no-trailing-newline shapes), `--dry-run` diffs without writing.
- Mutations serialize per target file across processes (OS-released lock keyed by path hash, `%TEMP%\forgers-locks`): disjoint edits both land, stale guards fail rc2 instead of clobbering.

## Evals — verify it yourself

`evals/` is a from-scratch testing ground (not borrowed from the old gauntlet): a seeded deterministic fixture generator (41 fixtures: CRLF/LF, BOM tiers, Latin-1, binary, JSON/JSONC/TOML/.env, unicode/space names, a 200k-line file) frozen in `evals/manifest.json`, and per-home runners whose expected values derive from SPEC.md — never from an engine's own output (no golden-master debt).

```powershell
python evals/gen_fixtures.py            # fixtures -> %TEMP%\forgers-evals-fixtures
python evals/run_evals.py               # shared suite vs any rebuilt monolith-era binaries (legacy)
python evals/go/run_go_evals.py         # per-home suites (--tool read|write|regex|glob, --quick)
python evals/rust/run_rust_evals.py
python evals/python/run_python_evals.py
python evals/blood/run_blood_evals.py
```

Fresh per-home results (2026-12-27, full runs):

| Home | Tools | Pass | Xfail (SPEC-cited) | Skip | Cases |
| --- | --- | ---: | ---: | ---: | ---: |
| Go | `edit-*` | 197 | 0 | 6 | 203 |
| Rust | `editrs-*` | 193 | 4 | 6 | 203 |
| Python | `editpy-*` | 196 | 1 | 6 | 203 |
| Blood | `editblood-*` | 196 | 1 | 6 | 203 |

The 6 skips per home are the retired `serve_*` cases (SPEC §8). Known xfails, all inherited from the monolith era and tracked in the runners: Rust — `jsonset_bad_type` accepts `--type=bogus`, `tomlset_missing_file_refused` + `envset_missing_file_refused` create instead of refusing rc2, `envset_existing` drops a trailing comment; Python + Blood — `batch` writes `.pre-edit.bak` despite `--no-backup` (SPEC v6.2).

## Benchmarks

Homes were built and benched **sequentially** (one home at a time, fixtures warm-read before timing, medians, errors = 0) so no bench ever fought another for CPU. Full per-case JSON: `evals/<home>/bench-<home>.json`.

### Per-tool bench (11 cases × 7 rounds, ms, 2026-12-27)

Winner per case across all 16 tools:

| Case | Winner | ms | Case | Winner | ms |
| --- | --- | ---: | --- | ---: | ---: |
| read_head_small | Rust read | 8.4 | glob_tree_starstar | Rust glob | 8.5 |
| replace_small | Rust write | 11.3 | read_tail_huge | Rust read | 10.2 |
| append_small | Rust write | 10.9 | grep_literal_medium | Blood regex | 10.0 |
| read_mid_medium | Rust read | 8.8 | grep_regex_medium | Rust regex | 9.5 |
| hash_medium | Rust read | 10.4 | grep_huge | Blood regex | 15.4 |
| | | | regex_replace_huge | **Go regex** | **36.6** |

Geomean over the 11 cases (includes the 200k-line `regex_replace_huge`, where Go is 2.0× Python and 3.4× Rust): Rust 13.25 ms · Go 13.82 ms · Blood 13.95 ms · Python 46.16 ms. Wins: Rust 8/11, Blood 2/11, Go 1/11, Python 0/11. Python's per-tool cold cost is interpreter startup (~30 ms floor); it remains the no-build fallback.

Per-tool tables (median ms):

| Case | Rust | Go | Blood | Python |
| --- | ---: | ---: | ---: | ---: |
| read_head_small | 8.4 | 11.3 | 10.3 | 37.1 |
| replace_small | 11.3 | 13.5 | 12.3 | 39.2 |
| append_small | 10.9 | 13.0 | 12.4 | 38.2 |
| read_mid_medium | 8.8 | 11.4 | 9.8 | 36.6 |
| grep_literal_medium | 12.0 | 11.1 | 10.0 | 50.7 |
| grep_regex_medium | 9.5 | 11.5 | 10.2 | 51.0 |
| hash_medium | 10.4 | 11.2 | 10.5 | 39.5 |
| glob_tree_starstar | 8.5 | 11.6 | 9.7 | 48.1 |
| read_tail_huge | 10.2 | 11.9 | 10.7 | 38.3 |
| grep_huge | 19.0 | 21.6 | 15.4 | 70.7 |
| regex_replace_huge | 124.6 | 36.6 | 145.2 | 75.1 |

Reproduce: `python evals/<home>/bench_<home>.py --json evals/<home>/bench-<home>.json` (home = go|rust|python|blood).

### Before → after: monolith → modulized (same protocol)

The 29-category hailmary sweep ([results/hailmary/bench.py](results/hailmary/bench.py)) was re-run after the phase-1 split with the identical sequential-block, warm-fixture protocol — [hunt-final.json](results/hailmary/hunt-final.json) (monoliths, 2026-12-26) vs [modulized.json](results/hailmary/modulized.json) (split modules, 2026-12-27), errors = 0 both:

| Engine | Geomean before | Geomean after | Speedup | Time reduction | Category wins (of 29) |
| --- | ---: | ---: | ---: | ---: | --- |
| Rust | 9.80 ms | 9.60 ms | 1.02× | −2.1% | 16 → 17 |
| Blood | 10.79 ms | 10.34 ms | 1.04× | −4.2% | 10 → 11 |
| Go | 12.13 ms | 11.83 ms | 1.03× | −2.5% | 2 → 0 |
| Python | 31.48 ms | 24.39 ms | 1.29× | −22.5% | 1 → 1 |

Read this honestly: the split was verbatim, so ≈1.0× is the expected result — modulization cost nothing measurable (all deltas within day-to-day host noise except Python's). The payoff is structural: per-ability tools, per-tool evals, and modules that can now be tuned one at a time. Speed work is next, per module, measured on the per-home benches above.

## What's retired

- **One-binary monoliths** (`editrs.exe`, `editgo.exe`, `editblood.exe`, `edit.py`): deleted; replaced by the 16 per-ability tools.
- **`serve` daemon + `exec`/`run` op** (SPEC §8): a one-binary surface with no per-tool home. Dropped from all homes; the 6 `serve_*` eval cases SKIP per home. Server-specific code remains in-tree unreachable (noted per home) pending a deliberate daemon-tool decision.
- **`scripts/smoke-parity.py`** drove one binary with all commands; after the split it produces 18 expected cross-tool refusals (Blood home verified). Per-home runners in `evals/` replace it; the script is kept for the legacy record.

## Method and caveats

- Sequential blocks per category/home; fixtures warm-read before every timed run (first-touch OS filter cost ~170 ms on this host is identical for every contender and excluded). Medians shown; absolute ms are host-specific (single Windows host), ratios are the finding.
- Before/after sweeps ran on different days under the same protocol; treat ≤5% deltas as noise, the Python −22.5% as the only real movement.
- Per-home benches: 11 cases × 7 rounds, fired once each, alone, after correctness green.

## Evidence

- [evals/README.md](evals/README.md) — testing-ground design, case inventory, how to add cases
- [results/hailmary/hunt-final.json](results/hailmary/hunt-final.json) / [modulized.json](results/hailmary/modulized.json) — before/after 29-category sweeps
- [evals/go/bench-go.json](evals/go/bench-go.json), [evals/rust/bench-rust.json](evals/rust/bench-rust.json), [evals/python/bench-python.json](evals/python/bench-python.json), [evals/blood/bench-blood.json](evals/blood/bench-blood.json) — per-tool bench JSON
- [SPEC.md](SPEC.md) — the frozen contract (v7: encoding, git-diff shapes, locking, v6 ops)
- [results/default-summary.md](results/default-summary.md) — pre-reset default-engine evidence (historical)