# blood-forge benchmarks — Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T12:13:52+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0. Parity: identical on all 7 parity-checked ops (startup_help has no output digest). Toolchain: `blood 0.0.30 (#29ac5249, store vintage #0a10e4f8)` (see round 3 in [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md): upstream-dev-built binaries measured equal within host noise and were not adopted).

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | **8.63** | 11.39 | 9.81 | 34.93 | rust |
| read_small | **8.76** | 12.21 | 10.18 | 35.33 | rust |
| read_large | **9.37** | 12.58 | 11.25 | 36.0 | rust |
| write_small | **11.92** | 15.01 | 14.41 | 40.01 | rust |
| write_large | 27.89 | 32.01 | **26.71** | 61.27 | blood |
| regex_search | 112.91 | 126.8 | **77.12** | 144.86 | blood |
| regex_replace | 144.49 | 89.13 | **84.03** | 100.44 | blood |
| glob_tree | **10.17** | 15.49 | 11.38 | 55.62 | rust |

_Median ms per CLI invocation. Full spread (min/max/stdev) and raw runs: `benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Python: **8/8 wins** (2.3x–4.8x on the small ops).
- Blood vs Go: **8/8 wins.** Closest: regex_replace (84.03 vs 89.13 median this run; Blood min rep 39.24 beats Go min 47.97 — see variance note for the multi-run picture).
- Blood vs Rust: **3 wins, 5 losses.** Wins: write_large (26.71 vs 27.89), regex_search (77.12 vs 112.91, 1.5x), regex_replace (84.03 vs 144.49). Losses: the five startup-dominated small ops trail Rust by a near-constant ~1.2–2.5 ms. Round 3 built the upstream dev toolchain (HEAD 39173b2f, includes PR #14413) and re-measured: the bare-program spawn floor moved by at most ~0.2–0.4 ms and stays ~1.3 ms above Rust `--help` interleaved; no dev-only flag, manifest/stack/backtrace lever, or app-side change moved it (details in BLOOD-OPTIMIZATION.md round 3). The gap is Blood Windows runtime/CRT loader+init cost, not forge code.

- Binary size: Blood per-tool 323,072 (glob) / 359,424 (read) / 1,101,824 (regex) / 1,447,424 (write) bytes (unchanged from round 2; see benchmarks.json pins for hashes); Rust ~0.43–0.77 MB; Go 4,166,144 bytes; Python = interpreter + scripts.

## Variance note (regex_replace — multi-run, round 3)

`regex_replace` is bimodal in the bench sandbox for Blood and Go (fresh scratch dirs + freshly copied 12 MB destinations per rep; host AV/load waves hit the temp-file write+sync segment for both engines). Medians therefore flip in absolute terms between runs while mins stay ordered. Round-3 evidence (15-rep honest bench unless noted):

| Run | Blood median / min | Go median / min | Median winner |
|---|---:|---:|---|
| Pre-fix (round-3 baseline, before grow fix) | 102.63 / 40.14 | 60.87 / 42.19 | go (one flipped run) |
| Post-fix bench run 1 | 41.74 / 37.35 | 44.95 / 40.11 | blood |
| Post-fix bench run 2 (committed above) | 84.03 / 39.24 | 89.13 / 47.97 | blood |
| Post-fix local A/B, 21 reps, same warm dir | 45.06 / 38.98 | 51.35 / 46.08 | blood |

The pre-fix flip triggered the round-3 profile: `apply_regex_lit_tpl_bytes` reserved exactly `n` bytes of output capacity, so the final tail push reallocated and recopied the full 12 MB output (~5 ms measured). Reserving `n + n/16 + 4096` (same fix in `apply_regex_dig`) removed that copy; parity and evals unchanged. Post-fix, Blood beats Go on median and min in every bench/A-B run; absolute medians still swing with host load waves, so compare ratios/mins, not single-run absolutes. Rust `regex_replace` is steady (~128–144 ms) because its time is CPU-bound in the regex VM, masking FS waves.

## What changed in this optimization pass (round 3)

- **Upstream dev toolchain built and measured, not adopted.** Cloned `anomalyco/blood@39173b2f` (includes PR #14413 env-scan fix), bootstrapped with installed 0.0.30 as seed (`blood load --stage-only .` → `blood build blood.drive.main` → `--std-store` → `bdev.main`; dev fingerprint `blood 0.0.30 (#73f1c0f6, store vintage #2e62482c)`). Bare-probe interleaved spawn: dev ≈ 0.2–0.4 ms under 0.0.30, still ≈1.3 ms over Rust. Forge rebuilt with dev (source needs `std.tasks.PoolTasks` → `std.tasks.Tasks.Live`, an unreleased API rename): evals 197/0, honest bench within host noise of 0.0.30 on all 8 ops. Not adopted: porting committed source to the unreleased rename would break builds with the released toolchain for no material gain. Revisit when a release ships the rename (one-line port in 5 stub files).
- **regex_replace output-capacity fix** (`blood/regex.blood`): literal-template and digit-plus byte applies reserve slack capacity so the tail push no longer reallocates+recopies the whole output. Measured ~5 ms/rep locally; see variance note.
- Round-2 work (parallel grep, regex byte path, per-tool DCE, tail/glob fast paths) is unchanged; see git history and BLOOD-OPTIMIZATION.md rounds 1–2.

## Remaining gaps / next ideas (in order)

1. Startup floor (~1.2–2.5 ms vs Rust): dev toolchain, dev-only flags (`--frame-pointer none`, `--trap abort`, `--tune-cpu`, opt0/lto-off), stack reserve, embedded manifest (opt-out is fail-closed in upstream's ld_flags validator; removing it would also drop UTF-8/long-path semantics), `BLOOD_BACKTRACE=0`, and entry-wrapper mimicry all measured — none moves the floor materially. Remaining cost is loader/CRT/runtime-init inside upstream Blood; a fix belongs upstream (or a future release carrying more than PR #14413).
2. General regex VM path (non-literal patterns) still expands the haystack to codepoints in `apply_regex_text`/`re_search`. The bench patterns take the literal/prefix byte paths; a required-prefix byte pre-scan with candidate windows is the next step for grouped/class patterns.
3. `write_large` work margin over Rust is ~1.2 ms median this run; the byte-copy fast path from round 1 carries it. Further gains would need avoiding the lock-file open/range-lock per op, which is SPEC-visible concurrency behavior — not taken.

## Tests run with this bench (2027-01-01, round 3)

- `pwsh -File scripts/build-blood.ps1` — 5 binaries rebuilt with released `blood 0.0.30 (#29ac5249)` after the regex grow fix (deterministic: pre-fix hashes reproduced byte-identically before the fix).
- `python evals/blood/run_blood_evals.py` (full) — **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip** against `blood-forge-*` (also 197/0 against the experimental dev-built set).
- `python evals/bench/run_honest_bench.py --reps 15` ×4 this round (1 pre-fix baseline, 2 post-fix, 1 dev-toolchain) — errors_zero=True, output parity all True every run; committed files are the post-fix run at 2027-01-01T12:13:52Z above.
- Local interleaved A/B (21 reps, fresh 12 MB copies, same dir): regex_replace Blood median 45.06 / Go 51.35 post-fix.
- Baselines not rebuilt (Rust/Go dist binaries from 2026-12-30 still timed as-is, SHA-pinned in `benchmarks.json`).
