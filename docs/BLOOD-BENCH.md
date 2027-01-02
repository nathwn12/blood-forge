# blood-forge benchmarks - Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `reports/BENCHMARKS.md` / `reports/benchmarks.json` / `reports/benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-02T02:23:12+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0 (`errors_zero=True`); parity identical on all 7 parity-checked ops (startup_help has no output digest). The run was generated from the uncommitted v0.2.8 candidate working tree (head `23fec6a`, 29 dirty files at generation); per-binary SHA-256 pins in `reports/benchmarks.json` identify exactly what was timed. Toolchain: patched upstream dev `blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` (static-CRT link patch + minimal Windows entry patch; see rounds 4-7 in [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md) and [`toolchain/`](../toolchain/README.md)). Blood tool binaries are byte-identical to v0.2.7; the Rust baseline was rebuilt against the updated `Cargo.lock`, Go and Python sources/binaries are unchanged.

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | 8.694 | 12.001 | **7.986** | 39.738 | **blood** |
| read_small | 8.742 | 12.377 | **8.32** | 39.225 | **blood** |
| read_large | 9.572 | 13.411 | **8.648** | 40.496 | **blood** |
| write_small | 12.233 | 14.981 | **11.765** | 44.005 | **blood** (Rust tie) |
| write_large | 30.921 | 36.201 | **23.532** | 72.385 | **blood** |
| regex_search | 114.077 | 131.717 | **71.716** | 161.32 | **blood** |
| regex_replace | 167.889 | 55.772 | **42.836** | 137.968 | **blood** |
| glob_tree | 13.494 | 20.409 | **12.407** | 76.951 | **blood** |

_Median ms per CLI invocation. Full spread (min/max/stdev), raw runs and binary hashes: `reports/benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Rust: **8/8 wins** this run; `write_small` is within the 1.05x tie band (Blood 11.765 ms vs Rust 12.233 ms, 1.04x).
- Blood vs Go: **8/8 wins** this run.
- Blood vs Python: **8/8 wins** this run.
- The 15-rep run produced 8/8 Blood winners with errors=0 and parity=True.
- Binary sizes (bytes): glob 476160 / read 494080 / regex 1252352 / write 1312256 (per-tool), forge 1497600 (unified), install 543232 (installer with v0.2.8 parser fix). Tool pins are in `reports/benchmarks.json`.

## Variance note

This run ran with moderate host variance, tight enough that every Blood median stayed lowest and `write_small` fell inside the 1.05x tie band with Rust: `write_small` Blood 10.15-19.602 ms (median 11.765) vs Rust 10.859-13.419 (12.233), Go 14.036-16.333 (14.981), Python 37.2-47.976 (44.005); `write_large` Blood 18.692-27.686 (23.532) vs Rust 26.087-36.511 (30.921) and Go 31.261-80.67 (36.201); `regex_search` Blood 58.373-90.595 (71.716) vs Rust 95.038-134.646 (114.077); `glob_tree` Blood 9.02-33.314 (12.407) vs Rust 10.185-14.787 (13.494). `regex_replace` remains the load-sensitive op because both sides read, stage, fsync and rename the 12 MB file (this run Blood median 42.836 / min 39.351 / max 88.823 vs Go 55.772 / 48.438 / 102.333; prior round-7 runs saw Go flip one heavily loaded run while Blood's minimum stayed lower). Re-run the bench before quoting a single load-wave median.

## What changed in the measured builds

- **v0.2.8 candidate.** No Blood tool-source change: the five tool binaries are byte-identical to v0.2.7. The candidate fixes the installer argument parser (reject missing values and inline values on no-value flags before writing), moves reports/docs into `docs/` with updated generators and CI gates, refreshes `rust/Cargo.lock` and rebuilds the Rust baseline.
- **Round-6 completion (v0.2.7, still current).** `lock_offset_path` normalizes and lowercases the target path into bytes and hashes the bytes directly to the exact same LockFileEx offset as the previous key-string path, falling back to `win_norm_path` for `.`/`..` segments; single-path write/replace/set/strip locks now use it. Absolute glob patterns with a literal `**/*suffix` tail now use a suffix walk that avoids building full path vectors for nonmatching files, sharing `fast_suffix_lit` with the relative-pattern fast path. Both changes sit on top of the merged swarm work already on main (relative glob suffix walk, guard-fold read, fresh-dest write staging, deferred grep validation).
- **Custom minimal Windows entry (toolchain patch 0002).** Windows executables enter at Blood's `@blood_min_entry` instead of `mainCRTStartup`: scrt initializer sequence, `__blood_rt_init`, narrow argv/envp rebuilt from `GetCommandLineA`/`GetEnvironmentStringsA`, `@main`, then `fflush` + `ExitProcess`. Measured on the earlier A/B: read `--help` 6.857 -> 6.075 ms and 6.672 -> 5.876 ms; bare probe 6.701 -> 5.891 ms and 6.575 -> 5.706 ms. This is the main reason `startup_help` leads Rust.
- **Write lane (merged).** Bcrypt delay-load, fresh-dest single-stat staging (`dest_fresh` + `fresh_staged_once` with temp+rename, no direct write), one-pass lock-key normalization, and serve DCE.
- **Read lane (merged).** Guard folded into the forward read, lean tail segment/count, and no fstat on head/lines streams.
- **Glob + dispatch lanes (merged).** Suffix fast-path walk without full paths for relative `**/*.txt`; literal usage strings, lazy lock context, `split_flags` clone trims; absolute-pattern suffix fast path now included from round-6 completion.
- **Round-7 `io` lane (`708346d`).** Read entry no longer constructs `PoolTasks` (its commands never need tasks); plain-write entry runs `tool_gate` first and constructs the pool only around `batch`; head/lines stream read drops the redundant `Fs.size` before the 8 KiB guard. Evals 197/0/6; 60-case rc/stdout/stderr/file parity vs the baseline binaries clean.
- **Round-7 `query` lane (`4952d41`).** For no-BOM files with an ASCII literal or ASCII required prefix, grep scans raw bytes first and validates UTF-8 only on hit files (649/650 bench files miss), falling back to the Latin-1 text tier when a hit file is invalid; `grep_text_tier` scans line breaks in place; parallel chunk joins move results; `rx_literal_template` drops a program clone. Evals 197/0/6; 61-case parity clean.
- **Fresh-dest temp seed decision.** `fresh_staged_once` uses `Clock.now()` + attempt counter rather than `BCryptGenRandom` so the write fast path keeps bcrypt delay-loaded and unloaded. The per-target file lock serializes writers for the destination, `CreateNew` refuses any pre-existing path/symlink, and taken names advance the attempt counter; this is the documented mitigated choice, not a CSPRNG claim.

## Remaining gaps / next ideas (in order)

1. **`regex_replace` load sensitivity.** Blood's work is read 12 MB + validate UTF-8/CR-scan + build output buffer + durable staged write; Go pays similar I/O and staging. This run Blood 42.836 ms vs Go 55.772; load waves can double both and flip a single run. A streaming replacement writer into the staging file would remove the 12 MB output copy but must reproduce `write_atomic_bytes` symlink/hardlink/backup/durable-rename semantics exactly; a custom durable writer could avoid the std staged-write bcrypt nonce and OsPath overhead for a smaller gain. No benchmark-specific identity-output short circuit was taken.
2. **Spawn floor.** Patch 0002 puts Blood 7.986 ms vs Rust 8.694 ms on the spawn floor; further gains would be another toolchain patch (scrt initialize/argv/envp rebuild) and must revalidate the 1023-argv / 4095-env caps and crash-trap behavior.
3. **Small-op margins.** `read_small` (8.32 vs Rust 8.742), `read_large` (8.648 vs 9.572), `glob_tree` (12.407 vs 13.494), `startup_help` (7.986 vs 8.694) and `write_small` (11.765 vs 12.233, tie) stay close to Rust; host load can compress them.
4. **Unified binary.** `blood-forge.exe` still provides the task pool before `run_tool("all")` dispatches every command; gate-first/lazy-pool dispatch there is the analogous optional shave for the unified binary (not in the per-tool bench).
5. **`regex_search`.** Still ~71.7 ms for the 650-file warm corpus (Rust ~114.1 / Go ~131.7), so already a ~1.6x-1.8x lead; per-file path clones and read allocations remain the first place to look if more work is needed.

## Tests run with this bench (2027-01-02, v0.2.8 candidate)

- `pwsh -NoProfile -File scripts/build-blood.ps1` (stock, default compiler resolution) and `pwsh -NoProfile -File scripts/build-blood-dev.ps1` (patched dev compiler `blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)`) - both built six binaries and passed the per-tool smoke.
- `python evals/blood/run_blood_evals.py` (dev build) - **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip**; stock build quick run 193 pass / 0 fail / 6 skip.
- `python evals/rust/run_rust_evals.py --bin-dir <new rust-dist>` - 197 pass / 0 fail / 6 skip; `run_go_evals.py` 197/0/6; `run_python_evals.py --quick` 193/0/6.
- `python evals/install/run_install_evals.py` - **27/27 passed** (added missing-value, inline-boolean, and JSON usage-error regressions); `python scripts/sync-install-payload.py --check` ok.
- `python evals/run_differential.py` - 4 engines x 240 ops, **0 divergences** (960 replay ops); `python evals/run_adversarial.py --engines rust,go,blood,python` - **152 pass / 0 fail**; `python evals/run_differential.py --parity` regenerated `evals/parity-matrix.md` cleanly.
- `python evals/test_bench_gate.py` - 2/2 unit tests; `python scripts/check-doc-links.py` - ok (23 tracked Markdown files).
- `python evals/bench/run_honest_bench.py --reps 15` on the v0.2.8 candidate working tree with `BLOOD_EXE=S:/artifacts/blood-dev-mt/bin/blood.exe` and stable rustc on PATH - `errors_zero=True`, output parity all True, Blood wins 8/8.
- Baselines: Rust rebuilt 2027-01-02 against updated `Cargo.lock`; Go binary from 2026-12-30 (unchanged source) and Python scripts timed as-is, all SHA-pinned in `reports/benchmarks.json`.
