# blood-forge benchmarks — Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T11:19:25Z, host NECESSE (Windows 11, Ryzen 7 5800X), 9 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0. Parity: identical on all 8 ops.

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | 10.17 | 14.14 | 12.79 | 40.57 | rust |
| read_small | 9.85 | 13.94 | 13.07 | 41.69 | rust |
| read_large | 11.81 | 16.25 | 15.12 | 45.48 | rust |
| write_small | 13.24 | 17.39 | 16.72 | 46.40 | rust |
| write_large | 35.27 | 41.22 | 73.00 | 75.89 | rust |
| regex_search | 174.84 | 231.22 | **162.26** | 218.88 | **blood** |
| regex_replace | 256.21 | 116.44 | 334.72 | 205.96 | go |
| glob_tree | 12.51 | 21.18 | 16.65 | 73.45 | rust |

_Median ms per CLI invocation. Full spread (min/max/stdev) and raw runs: `benchmarks.json`._

## Scorecard (honest)

- Blood vs Python: **8/8 wins** (3.2x–4.8x on startup/read/write/glob; 1.35x regex_search; 1.04x write_large).
- Blood vs Go: **6/8 wins** (startup_help, read_small, read_large, write_small, regex_search, glob_tree). Losses: `write_large` (73.00 vs 41.22) and `regex_replace` (334.72 vs 116.44).
- Blood vs Rust: **1/8 wins** (`regex_search` 162.26 vs 174.84). Rust leads startup/read/write/glob by 1.2x–2.1x.
- Binary size: Blood 1,452,544 bytes per tool (all five identical size class under Blood 0.0.30); Rust ~0.43–0.77 MB; Go 4,166,144 bytes; Python = interpreter + scripts.

## Known gaps / next optimization targets (in order)

1. `regex_replace` — Blood slowest (334.72 ms vs Go 116.44). Profile the hand VM (`blood profile bloodforge.regex.main --lines` equivalent via a small driver) and the replace path's capture expansion / string rebuilds.
2. `write_large` — 73.00 ms vs Rust 35.27 (2.1x). Likely whole-file decode/encode + backup/temp copy path; profile with `blood profile --alloc`.
3. Startup floor — 12.79 ms vs Rust 10.17: mostly runtime/process spawn; PGO (`--pgo generate/use`) is the documented lever if it matters.

## Tests run with this bench (2027-01-01)

- `pwsh -File scripts/build-blood.ps1` — 5 binaries built (`blood-forge.exe` + 4 per-ability), per-tool smoke OK (help rc0, no-args rc2, foreign/serve/exec refused rc2, read/replace/grep/glob/batch round-trips).
- `python evals/blood/run_blood_evals.py` (full) — **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip** against `blood-forge-*`.
- `python evals/bench/run_honest_bench.py` — errors_zero=True, output parity all True (table above).
- Baselines not rebuilt in this change (Rust/Go dist binaries from 2026-12-30 still timed as-is, SHA-pinned in `benchmarks.json`).
