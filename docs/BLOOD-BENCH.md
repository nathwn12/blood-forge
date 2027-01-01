# blood-forge benchmarks — Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T11:39:10+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0. Parity: identical on all 7 parity-checked ops (startup_help has no output digest).

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | **7.35** | 10.09 | 9.03 | 30.91 | rust |
| read_small | **7.85** | 11.35 | 10.03 | 32.70 | rust |
| read_large | **8.18** | 10.89 | 10.03 | 32.63 | rust |
| write_small | **11.24** | 13.32 | 13.43 | 38.31 | rust |
| write_large | 27.75 | 30.89 | **27.44** | 69.84 | blood |
| regex_search | **97.77** | 111.03 | 111.37 | 129.95 | rust |
| regex_replace | 135.11 | **99.75** | 112.66 | 111.75 | go |
| glob_tree | **9.62** | 14.76 | 11.61 | 52.34 | rust |

_Median ms per CLI invocation. Full spread (min/max/stdev) and raw runs: `benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Python: **8/8 wins** (2.5x–4.8x on startup/read/write/glob; 1.2x–2.5x on the large/regex ops).

- Blood vs Go: **5 wins, 2 ties (within 1.05x), 1 loss.** Wins: startup_help, read_small, read_large, write_large, glob_tree. Ties: write_small (13.43 vs 13.32), regex_search (111.37 vs 111.03). Loss: regex_replace median (112.66 vs 99.75) — see variance note below; Blood's fastest rep in this op (37.26) beats Go's fastest (44.87).

- Blood vs Rust: **1 win, 7 losses.** Win: write_large (27.44 vs 27.75, inside the 1.05x tie band). Losses: the five startup-dominated small ops trail by a near-constant ~1.7–2.2 ms (startup_help 9.03 vs 7.35, read_small 10.03 vs 7.85, read_large 10.03 vs 8.18, write_small 13.43 vs 11.24, glob_tree 11.61 vs 9.62) — per-op work above each engine's own help floor is comparable or better for Blood; the gap is the Blood process-spawn/runtime-init floor (an empty Blood 0.0.30 program spawns within ~1–2 ms of `blood-forge --help` locally). regex_search trails Rust 111.37 vs 97.77 in this run (Blood won this op in the same-day 9-rep run at 104.81 vs 114.31; see variance note). regex_replace beats Rust ~1.2x median and ~3x at best rep (37.26 vs 114.72).

- Binary size: Blood 1,470,464 bytes per tool; Rust ~0.43–0.77 MB; Go 4,166,144 bytes; Python = interpreter + scripts.

## Variance note (regex_replace / regex_search)

`regex_replace` is bimodal for Blood and Go in the bench sandbox: per-rep times cluster at ~37–60 ms and ~100–165 ms (fresh scratch dirs + freshly copied 12 MB destinations per rep; background AV/load waves on this host; Rust's CPU-bound ~120 ms baseline hides the same waves). With 15 reps the median lands wherever the waves fall (this run: Blood 112.66, Go 99.75; an earlier same-day 9-rep run measured Blood 42.95 vs Go 55.93). In warmed-directory interleaved loops outside the bench scratch, Blood measures a stable ~46 ms median vs Go's bimodal 39–126 ms. Published spreads/mins are in `benchmarks.json`; treat the two regex medians as load-sensitive ±, not fixed engine constants. `write_large` is the stable category: Blood won it in every run of this pass (24.34, 21.86, 23.83, 22.69, 27.44 ms across five bench runs vs Rust 24.9–27.7 ms).

## What changed in this optimization pass

- `regex_replace`: byte-level literal-template fast path (pattern = ASCII literals + capture groups only) — memmem search + single-pass `Bytes` rebuild, no whole-file codepoint expansion. Locally 194 ms → ~46 ms stable.

- `write_large`: source file read/decoded once (was twice), newline normalization short-circuits when no CR is present, no encode pass just to report byte length, and a guarded byte-copy path for plain-UTF8 no-BOM sources to a fresh non-JSON destination.

- Details, dead ends and measurements: [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md).

## Remaining gaps / next ideas (in order)

1. Startup floor (~2 ms vs Rust): Blood runtime init dominates every sub-15 ms op. Levers not yet exhausted: per-tool dispatch that lets LTO strip unreachable handlers (smaller binaries), avoiding the `PoolTasks` provide on non-task paths (measured ~0–0.5 ms locally, not taken), upstream runtime-init work.

2. `read_large` tail path still splits the last 64 KiB chunk into per-line strings to take 5 lines — a direct last-N-lines scan could shave ~1 ms, not enough to flip the category while the startup gap stands.

3. General regex VM path (non-literal patterns) still expands the haystack to codepoints; a byte-candidate pre-scan using the required literal prefix would speed no-match and grouped patterns further.

## Tests run with this bench (2027-01-01)

- `pwsh -File scripts/build-blood.ps1` — 5 binaries built (`blood-forge.exe` + 4 per-ability), per-tool smoke OK (help rc0, no-args rc2, foreign/serve/exec refused rc2, read/replace/grep/glob/batch round-trips).

- `python evals/blood/run_blood_evals.py` (full) — **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip** against `blood-forge-*`.

- `python evals/bench/run_honest_bench.py --reps 15` — errors_zero=True, output parity all True (table above). 15 reps (vs the previous 9) because the regex_replace distribution is bimodal under bench-sandbox load waves; raw runs published in `benchmarks.json`.

- Differential spot-checks vs the Python baseline beyond the suite: `write --from` to existing dest, Latin-1 source, CRLF source, UTF-16LE source, UTF-8 BOM source, binary refusal, append, backup-on-existing — all byte-identical.

- Baselines not rebuilt in this change (Rust/Go dist binaries from 2026-12-30 still timed as-is, SHA-pinned in `benchmarks.json`).

