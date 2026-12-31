# forgers

Forgers gives developers and agents guarded per-ability file editing against one frozen contract in [SPEC.md](SPEC.md): a count or hash guard failure refuses the edit and leaves the target unchanged.

It provides `read`, `write`, `regex`, and `glob` in four implementations — Rust, Go, Blood, and Python.

---

[Quickstart](#quickstart) · [Engines](#engines) · [Commands](#commands) · [Guarantees](#guarantees) · [Proof](#proof) · [Benchmarks](#benchmarks) · [Install](#install) · [Layout](#layout) · [Evidence index](#evidence-index)

## Quickstart

From a fresh checkout, with Python on `PATH` (verified with Python 3.15.3 in PowerShell 7.7.1 (`pwsh`) on 2026-12-31). Use an unused fixture filename that does not already hold work you need — `write` creates or overwrites it and, on `replace`, leaves a backup beside it.

```powershell
python python/edit-write.py write hello.txt --text "hello forgers"
python python/edit-write.py replace hello.txt forgers tools --count 1
python python/edit-read.py check hello.txt
```

Observed output (all three commands exit 0):

```text
hello.txt: written (13 bytes, no BOM)
hello.txt: 1 replacement(s) applied
hello.txt: bytes=11 bom=false nl=LF json=- sha256=1447d10fb927
```

The final text is `hello tools` (11 bytes, no trailing newline; SHA-256 `1447d10fb927ca6f0b13744581cf7ed877396e6d1487abf2d7fccb810ee347f3`), which is what `check` reports. Repeating the second command then refuses and changes nothing:

```text
editpy-write: error: hello.txt: count guard failed (expected 1, found 0); file untouched
```

That repeat exits 2, with the file bytes unchanged. Rust is the default engine and Python is the no-build fallback — see [Engines](#engines) and [Install](#install).

## Engines

One ability, four engines. Pick the tool by ability first (a tool refuses foreign commands rc2, naming only its own), then the engine by what is built on the host: Rust binaries are the default, the Python shims are the no-build fallback, and Go and Blood are full alternatives. Within an ability the engines share commands, flags, guards, and batch payloads, but they do not differ only in speed: regex construct support differs by engine (see [Regex capability per engine](#regex-capability-per-engine)).

| Ability | Rust (default) | Go | Blood | Python (fallback) |
| --- | --- | --- | --- | --- |
| read | `editrs-read.exe` | `edit-read.exe` | `editblood-read.exe` | `edit-read.py` |
| write | `editrs-write.exe` | `edit-write.exe` | `editblood-write.exe` | `edit-write.py` |
| regex | `editrs-regex.exe` | `edit-regex.exe` | `editblood-regex.exe` | `edit-regex.py` |
| glob | `editrs-glob.exe` | `edit-glob.exe` | `editblood-glob.exe` | `edit-glob.py` |

Built locations: Rust `rust/dist/editrs-*.exe` (staged from the cargo target dir, see [Install](#install)), Go `go/dist/edit-*.exe`, Blood `blood/dist/editblood-*.exe`, Python `python/edit-*.py` over `python/forgers_pkg/`. The install script (below) syncs all 16 tools (the Rust, Go, and Blood executables and the Python shims/package) into one tools directory.

### Commands

Minimal reference — [SPEC.md](SPEC.md) is the contract.

- `read` tool: `read` (head/tail/line windows, lines over 200 chars elide to the first 200 plus a `...[+N chars]` marker, `--full` opts out), `check`, `hash`.
- `write` tool: `write` (`--text`), `append`, `replace`, `json-set`, `toml-set`, `env-set`, `delete`, `rename`, `strip-bom`, `batch` (JSON ops on stdin; one internal op is `regex`).
- `regex` tool: `grep` (literal or regex, `-i`, `--max`, directory recursion), `regex` (regex replace).
- `glob` tool: `glob`.

Example of the ability gate:

```text
$ editrs-read replace a.txt a b
editrs-read: error: argument op: invalid choice: 'replace' (choose from 'read', 'check', 'hash')
```

Errors carry the per-tool prefix (`editpy-write: error: …` style), with one observed exception: Blood `regex`-op errors carry the generic `editblood:` prefix (its `--help` and foreign-command errors do carry the per-tool name). Per-tool `--help` prints usage and exits rc0 on all 16 tools (verified live); no-args exits rc2. Flag, guard, payload, and diff details are frozen in [SPEC.md](SPEC.md); this README is a map, not the contract.

## Guarantees

- UTF-8 output without BOM; BOM stripped on read. Encoding tiers round-trip per SPEC: UTF-16LE/BE with BOM preserved, Latin-1 byte-preserving, binary (NUL in the first 8 KB) refused by read/write and skipped by grep.
- Per-file newline style preserved (CRLF stays CRLF). Writes are atomic per file by default (temp file in the same directory + rename, no leftovers on success or failure), except that a target with more than one hard link is written in place so every linked name sees the new bytes and the inode is preserved (SPEC v4). Backup to `<file>.pre-edit.bak` unless the op sets `backup:false` / `--no-backup`.
- Count guard `--count=N|>=N|any` (default exact 1) and `--hash=<prefix>` guard: any guard failure exits nonzero (rc2) and leaves the target byte-identical. Batch diagnostics name the failing op/index; a standalone refusal names the file and the guard only.
- Mutations serialize per target file across processes (OS-released lock keyed by path hash): disjoint edits both land; a stale hash guard after a landed edit fails rc2 instead of clobbering.
- `batch` validates every op in memory first (including regex compile), and any validation failure writes nothing. That is validation before per-file writes, not a promise of rollback if a process dies during the write phase. Batch diffs are `git apply`-clean for LF, CRLF, and no-trailing-newline shapes when diff lines are not elided; diff lines over 200 chars elide by default, so use `full:true` (payload) or `--full` (CLI) for a fully applyable diff (SPEC v3/v4).

### Batch paths: no confinement, by design

SPEC defines **no batch path confinement** (verified: no confinement/sandbox/traversal rule in SPEC.md). Batch op paths resolve **verbatim** — relative `../` escapes and absolute paths outside the working tree are accepted exactly as written. The guarantee batch does make is all-or-nothing at validation: a mixed batch (one valid op + one failing op, on either side of any directory boundary) writes nothing at all. Sandbox confinement of batch paths is **not implemented** and would be a SPEC change, not an engine fix.

### Regex capability per engine

From SPEC (Engine limits, v6):

| Construct | Python | Go (RE2) | Rust (hand engine) | Blood (RE2 subset) |
| --- | --- | --- | --- | --- |
| Pattern backreferences (`\1`, `\k<name>`) | supported | refuse rc2 | refuse rc2 | refuse rc2 |
| Lookahead / lookbehind | supported | refuse rc2 | supported (true semantics) | refuse rc2 |
| Atomic groups / possessive quantifiers | supported | refuse rc2 | refuse rc2 | refuse rc2 |
| REPL group refs (`\1`..`\9`, `\g<name>`) | supported | supported (manual expansion) | supported (capture-tracking) | supported (capture-tracking) |

Refusals exit rc2 naming the construct (`unsupported regex construct: NAME`) with the file untouched — never a silent literal fallback.

## Proof

Numbers below are the verification status reported in [SPEC.md](SPEC.md) for the 2026-12-29 run. Reproduce them with the public runners in [evals/README.md](evals/README.md) (build table, differential runner, and adversarial runner sections); this README does not link run records that are not in this repo.

| Suite | Result | Source |
| --- | --- | --- |
| Per-home shared suite, each engine (rust / go / blood / python) | 197 pass / 0 fail / 0 xfail / 6 skip, per engine | [evals/parity-matrix.md](evals/parity-matrix.md) |
| Differential, seed 20261229, full (240 ops/engine) | TOTAL ops=960, divergences=0 | [SPEC.md](SPEC.md) verification status; runner in [evals/README.md](evals/README.md) |
| Differential, `--quick` (60 ops/engine) | TOTAL ops=240, divergences=0 | [SPEC.md](SPEC.md) verification status; runner in [evals/README.md](evals/README.md) |
| Adversarial, full (38 cases × 4 engines) | TOTAL pass=152, fail=0 | [SPEC.md](SPEC.md) verification status; runner in [evals/README.md](evals/README.md) |
| Adversarial, `--quick` (rust+python) | TOTAL pass=76, fail=0 | [SPEC.md](SPEC.md) verification status; runner in [evals/README.md](evals/README.md) |

The 6 skips per engine are the retired `serve_*` cases (SPEC §8). The differential runner replays one seeded op sequence against an independent in-Python SPEC oracle (`evals/oracle.py` never calls an engine) and compares full tree digests, exit codes, and read-only stdout after every op. The adversarial suite covers a damaged-files corpus (truncated UTF-16, BOM-only, NUL at the 8192 boundary ±1, Latin-1/invalid mixes, malformed JSON/TOML/env), guard refusals with byte-identical targets, symlink/hardlink semantics, and concurrency stress. Runner commands and flags: [evals/README.md](evals/README.md).

## Benchmarks

One reproduce command from the repo root:

```powershell
python evals/bench/run_honest_bench.py
```

Run provenance (from [BENCHMARKS.md](BENCHMARKS.md), generated from `benchmarks.json`; the SHA-256 `eaa3cb3ffbbb86ea46dd455da02adfedb0dcf16c11033d924c442140e64b69a9` is of the Git blob bytes at `HEAD:benchmarks.json`, via `git show HEAD:benchmarks.json` — a working-tree checkout can differ under line-ending conversion): host NECESSE, Windows-11-10.0.26300-SP0, AMD Ryzen 7 5800X, 2026-12-30T05:50:36+00:00, 9 timed reps + 2 warmups per op per engine, real CLI process spawn per timed run, engines interleaved rep-by-rep, errors zero. Fixtures (seed 20261227, under `$env:TEMP` scratch, warm-read before timing): small.txt 71B; large.txt 12066761B / 200001 lines; corpus 650 files / 15112847B. BENCHMARKS.md pins every binary by SHA-256 (its Git HEAD alone does not pin the timed code; the working tree was dirty at build time). Regenerate with the command above — never hand-edit the generated numbers. The older 2026-12-29 `evals/bench/` run is superseded by this one (see [Evidence index](#evidence-index)). These are numbers from this Windows run only; per BENCHMARKS.md Freshness, Windows numbers never transfer to another OS or architecture, and the table goes stale on engine version change, host change, or 90 days.

Output parity in this run is bounded: for seven of the eight ops, BENCHMARKS.md checked that the first timed run's stdout (or destination-file hash for writes) was byte-identical across engines. `startup_help` parity is recorded as `None` — help output was not checked for parity. Tie band: within 1.05x of the best median counts as a tie.

Headline medians (ms, from BENCHMARKS.md):

| Operation | Rust | Go | Blood | Python | Winner |
| --- | ---: | ---: | ---: | ---: | --- |
| `startup_help` (spawn floor, `--help` rc0) | 5.921 | 7.998 | 6.611 | 28.518 | Rust |
| `read_small` | 6.02 | 8.32 | 7.173 | 29.123 | Rust |
| `read_large` | 6.328 | 9.247 | 7.691 | 28.992 | Rust |
| `write_small` | 9.821 | 12.23 | 11.667 | 34.143 | Rust |
| `write_large` | 22.349 | 26.327 | 45.588 | 53.144 | Rust |
| `regex_search` (650-file corpus) | 101.365 | 117.077 | 112.442 | 125.598 | Rust |
| `regex_replace` (count=1, large.txt copy) | 147.203 | 75.702 | 157.9 | 143.134 | Go |
| `glob_tree` (650-file corpus) | 7.573 | 12.741 | 9.317 | 48.358 | Rust |

Rust wins 7 of the 8 operations. Go wins only `regex_replace`. Blood wins none, and Python wins none.

### Honest losses

Full generated results, spreads, and per-op losses: [BENCHMARKS.md](BENCHMARKS.md#honest-losses) (24 loss bullets in the generated list). What they say, bounded to this Windows run:

- **Python loses every operation, and wins on capability only.** Python's `startup_help` median is 28.518 ms against Rust's 5.921 ms (4.82x) — the median for a complete Python read-tool `--help` process (spawn plus help), not a measured interpreter-only startup time. Small ops sit close to that `--help` median (for example `read_small` 29.123 vs 6.02 ms, `glob_tree` 48.358 vs 7.573 ms), which suggests startup may dominate them; that is a hypothesis, because this run does not isolate interpreter startup. Likewise, differences beyond the `--help` medians on the larger ops may be work throughput rather than startup alone — also a hypothesis in this run, not an isolated measurement. Python's edge is regex capability — it is the only engine that accepts pattern backreferences, and one of two (with Rust) that accept lookahead (see the capability table above) — but the timed regex ops deliberately use patterns every engine accepts with identical semantics, so that capability advantage is excluded from the speed comparison.
- **Go wins `regex_replace` outright.** Go 75.702 ms; Rust 147.203 ms (loses 1.94x), Blood 157.9 ms (loses 2.09x), Python 143.134 ms (loses 1.89x). If your workload is regex-replace over huge files, Go is the engine to beat. Note the wide spreads on this op in the raw data (e.g. Go min–max 44.745–155.692 ms): treat the exact ratio as noisy, the winner as consistent with prior runs.
- **Blood wins nothing in this run.** It never beats the best engine; its closest results are `regex_search` (112.442 vs Rust 101.365 ms, 1.11x), `startup_help` (6.611 vs Rust 5.921 ms, 1.12x), and `read_large` (7.691 vs 6.328 ms, 1.22x), and it trails furthest on `regex_replace` (2.09x behind Go) and `write_large` (45.588 vs Rust 22.349 ms, 2.04x).

### Where forgers is not faster

- Small one-shot ops via the Python shims: a complete Python read-tool `--help` process took a 28.518 ms median in this run (spawn plus help; interpreter-only startup was not isolated). Use the Rust (or Go/Blood) binaries for latency-sensitive loops; keep Python as the no-build fallback.
- `regex_replace` on Rust/Blood/Python (above): the hand/VM/interpreter regex paths lose 1.89x–2.09x to Go's RE2 median.

## Install

Build Rust (the default) and stage its binaries:

```powershell
cargo build --release --target x86_64-pc-windows-gnu --manifest-path rust/Cargo.toml
New-Item -ItemType Directory -Force rust/dist | Out-Null
Copy-Item rust/target/x86_64-pc-windows-gnu/release/editrs-*.exe rust/dist/ -Force
```

Go and Blood builds and their prerequisites (Go 1.27+ on `PATH`, `scripts/build-blood.ps1` for Blood) are in the build table in [evals/README.md](evals/README.md). Python needs no build step. A full sync needs all of them present and is separate from first use: the Quickstart above runs from a fresh checkout without it. Run one of these alternatives (verified with PowerShell 7.7.1 (`pwsh`) on 2026-12-31), not both — either the default target or an explicit target directory:

```powershell
pwsh -NoProfile -File scripts/install-to-tools.ps1
pwsh -NoProfile -File scripts/install-to-tools.ps1 -TargetDir "C:\Tools\forgers"
```

On a complete checkout, the script syncs 23 files: the 4 Rust executables from `rust/dist/`, the 4 Go executables from `go/dist/`, the 4 Blood executables from `blood/dist/`, the 4 Python shims from `python/edit-*.py`, and the 7 `python/forgers_pkg/*.py` modules present in that checkout. It defaults to `~/.config/muse/_tools` (override with `-TargetDir`). It preflights the explicit executables and shims and the package files it discovers before touching the target: any missing or empty discovered source (sole exception: the legitimately empty `forgers_pkg/__init__.py`) refuses with exit 1 and the target untouched. The preflight cannot detect an individually absent package module, because the installer enumerates the existing `python/forgers_pkg/*.py` files rather than a fixed module list, so an absent module is simply not synced — and an existing installed copy can mask that absence if you run the installed tools instead of the repo ones. After copying it prints a per-file SHA-256 source==dest table and exits 1 on any mismatch. Reruns are idempotent.

## Layout

```text
forgers/
|-- rust/       # editrs-{read,write,regex,glob}: src/lib.rs gate + src/bin/ thin mains
|-- go/         # edit-{read,write,regex,glob}: cmd/ thin mains, internal/forger/ modules
|-- blood/      # editblood-{read,write,regex,glob}: edit-{ability}.blood entries
|-- python/     # edit-{read,write,regex,glob}.py shims over forgers_pkg/
|-- evals/      # testing ground: shared fixtures, per-home suites, differential/adversarial, bench
|-- scripts/    # install-to-tools.ps1, build-blood.ps1
|-- results/    # historical sweeps (see Evidence — not current numbers)
`-- SPEC.md     # the contract all 16 tools implement
```

## What's retired

- **Soft-reset (2026-12-27).** Forgers used to be one binary per language exposing every command. That shape is retired: each ability is now a separate tool with its own CLI surface, its own eval suite, and its own bench. The daemon (`serve`) surface went with the monolith.
- **One-binary monoliths** (`editrs.exe`, `editgo.exe`, `editblood.exe`, `edit.py`): deleted; replaced by the 16 per-ability tools.
- **`serve` daemon + `exec`/`run` op** (SPEC §8): a one-binary surface with no per-tool home. Dropped from all homes; the 6 `serve_*` eval cases SKIP per home.
- **`scripts/smoke-parity.py`** drove one binary with all commands; per-home runners in `evals/` replace it.

## Evidence index

- [SPEC.md](SPEC.md) — the frozen contract (header carries the verification status quoted in [Proof](#proof))
- [evals/README.md](evals/README.md) — runners, flags, oracle independence, how to add cases, and the engine build table
- [evals/parity-matrix.md](evals/parity-matrix.md) — generated per-engine × per-ability counts (do not hand-edit)
- [BENCHMARKS.md](BENCHMARKS.md) + `benchmarks.json` / `benchmarks.csv` — current honest benchmark tables and raw JSON (2026-12-30 run); `evals/bench/summary.md` + `evals/bench/results.json` are the superseded 2026-12-29 run

Superseded figures: the 2026-12-27 per-home results (193–197 pass with SPEC-cited xfails) and the 2026-12-29 `evals/bench/` run (final rerun `results.json` sha256 `1ea8086d…`, 14:31 UTC) are superseded by the 2026-12-30 honest run in [BENCHMARKS.md](BENCHMARKS.md) quoted above. Historical artifacts remain in-tree under `results/` and `evals/<home>/` — do not quote them as current.

## License

No LICENSE file in this repo yet.
