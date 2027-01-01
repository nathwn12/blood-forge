# blood-forge benchmarks — Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T11:48:38+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0. Parity: identical on all 7 parity-checked ops (startup_help has no output digest).

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | **8.19** | 11.47 | 9.64 | 33.23 | rust |
| read_small | **8.33** | 11.32 | 10.22 | 34.68 | rust |
| read_large | **9.17** | 12.59 | 10.38 | 35.99 | rust |
| write_small | **12.47** | 15.45 | 14.30 | 39.32 | rust |
| write_large | 27.67 | 31.46 | **25.05** | 60.41 | blood |
| regex_search | 101.92 | 116.38 | **64.96** | 134.89 | blood |
| regex_replace | 131.74 | 66.15 | **61.58** | 99.34 | blood |
| glob_tree | **10.37** | 16.52 | 12.33 | 58.75 | rust |

_Median ms per CLI invocation. Full spread (min/max/stdev) and raw runs: `benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Python: **8/8 wins** (2.4x–4.8x on the small ops; up to 2.4x on write_large).
- Blood vs Go: **8/8 wins.** Closest: regex_replace (61.58 vs 66.15 median; Blood min rep 39.18 also beats Go min 40.99) and write_small (14.30 vs 15.45).
- Blood vs Rust: **3 wins, 5 losses.** Wins: write_large (25.05 vs 27.67 — Blood has now won this op in every bench run of both passes), regex_search (64.96 vs 101.92, 1.57x — chunk-parallel grep over the corpus), regex_replace (61.58 vs 131.74, 2.1x). Losses: the five startup-dominated small ops trail Rust by a near-constant ~1.2–2.0 ms (startup_help 9.64 vs 8.19, read_small 10.22 vs 8.33, read_large 10.38 vs 9.17, write_small 14.30 vs 12.47, glob_tree 12.33 vs 10.37). Per-op work above each engine's own help floor is comparable or better for Blood on read_small/read_large/glob_tree; the gap is the Blood 0.0.30 process-spawn/runtime-init floor. Round-2 probes: a bare 48 KB Blood program (`main` returning 0, no capabilities) spawns at the same ~11 ms median as the full tools in the same timing loop, so the floor is upstream runtime init on Windows, not app code, argv handling, `PoolTasks` provide, or binary size (see BLOOD-OPTIMIZATION.md round 2).

- Binary size: Blood per-tool now 323,072 (glob) / 359,424 (read) / 1,101,824 (regex) / 1,447,424 (write) bytes after per-tool dispatch dead-code elimination (was 1,470,464 for every tool); Rust ~0.43–0.77 MB; Go 4,166,144 bytes; Python = interpreter + scripts.

## Variance note (regex_replace / regex_search)

`regex_replace` remains bimodal in the bench sandbox for Blood and Go (fresh scratch dirs + freshly copied 12 MB destinations per rep; host AV/load waves): this run Blood median 61.58 (min 39.18, max 134.45), Go median 66.15 (min 40.99, max 113.49). Treat the two regex_replace medians as load-sensitive ±, not fixed engine constants; Blood's best rep beats Go's best rep in both regex ops this run. `regex_search` was not bimodal this run (Blood 64.96 median, max 81.34) because the work is now parallel CPU across 650 files rather than single-threaded sandbox-sensitive paths. `write_large` is the stable category: Blood won it in every run of both passes.

## What changed in this optimization pass (round 2)

- `regex_search` (grep): corpus grep is chunk-parallel (`std.tasks` fork/join over file ranges, order-preserving assembly that reproduces the sequential `--max` cap, truncated-note and skipped-binary semantics exactly). 111.37 → **64.96 ms** median vs Rust 101.92 / Go 116.38.
- `regex_replace`: guarded byte-level fast path in `h_regex` for plain-UTF8/no-BOM/CR-free files with literal-template patterns (and matching hash guard): raw bytes → memmem apply → `write_atomic_bytes`, skipping decode-to-str and re-encode copies. Any guard mismatch (BOM, Latin-1, binary, CRLF, count/hash guard failure, compile/plan error) falls back to the existing text path unchanged, so refusal messages and bytes are identical. 112.66 → **61.58 ms** median this run (bimodal sandbox; see variance note).
- Per-tool dispatch (`blood/main.blood`): `tool_gate` + `run_tool_read/write/regex/glob` reference only each tool's handlers, so `--lto thin` strips the other tools' code: read tool 1,470,464 → 359,424 bytes, glob → 323,072, regex → 1,101,824. Warm `--help` median is unchanged (the spawn floor is runtime init, not code size); the win is cold-load/footprint.
- `read_large` (`--tail`): backward byte scan finds the last-N-lines cut directly and decodes only that slice (was: decode the whole final 64 KiB chunk and split every line to keep 5). Chunk assembly pops instead of cloning.
- `glob_tree`: `**/<literal-suffix>` patterns (e.g. `**/*.txt`) match by lowercased basename suffix instead of splitting+lowercasing every relative path into segments.
- Details, dead ends and measurements: [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md).

## Remaining gaps / next ideas (in order)

1. Startup floor (~1.2–2.0 ms vs Rust): measured to be Blood 0.0.30 Windows runtime init (bare 48 KB probe program pays it too). No app-side lever moved it (DCE, strip, `--lto full`, `BLOOD_CPU`, `BLOOD_THREADS`, minimal env, argv/PoolTasks/Host probes — see round 2 in BLOOD-OPTIMIZATION.md). Upstream dev carries a runtime env-scan fix not in 0.0.30; a toolchain upgrade is the remaining lever and needs its own compatibility pass.
2. General regex VM path (non-literal patterns) still expands the haystack to codepoints in `apply_regex_text`/`re_search`. The bench patterns take the literal/prefix byte paths; a required-prefix byte pre-scan with candidate windows is the next step for grouped/class patterns. `regex_search`'s grep path already byte-pre-scans per file.
3. `write_large` work margin over Rust is ~2.6 ms median this run; the byte-copy fast path from round 1 still carries it. Further gains would need avoiding the lock-file open/range-lock per op, which is SPEC-visible concurrency behavior — not taken.

## Tests run with this bench (2027-01-01)

- `pwsh -File scripts/build-blood.ps1` — 5 binaries built (`blood-forge.exe` + 4 per-ability), per-tool smoke OK (help rc0, no-args rc2, foreign/serve/exec refused rc2, read/replace/grep/glob/batch round-trips).
- `python evals/blood/run_blood_evals.py` (full) — **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip** against `blood-forge-*`.
- `python evals/bench/run_honest_bench.py --reps 15` — errors_zero=True, output parity all True (table above).
- Differential battery vs Rust/Go/Python baselines (31 cases: regex_replace BOM/Latin-1/binary/CRLF/hash/count/backup/newline-in-replacement, parallel grep cap/skipped/dir cases over 30 files, tail on CRLF/CR-only/blank-last-line/elision, glob suffix/meta shapes) — Blood matches Rust on rc/stdout/file bytes everywhere except CR-only tail splitting, where Blood matches Go and Python (pre-existing `split_lines` semantics; Rust splits on LF only). Stderr wording differs between engines on guard failures (pre-existing; bench parity is by destination-file hash).
- Baselines not rebuilt in this change (Rust/Go dist binaries from 2026-12-30 still timed as-is, SHA-pinned in `benchmarks.json`).
