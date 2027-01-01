# blood-forge benchmarks - Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T18:20:01+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0 (`errors_zero=True`, clean working tree). Parity: identical on all 7 parity-checked ops (startup_help has no output digest). Toolchain: patched upstream dev `blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` (static-CRT link patch + minimal Windows entry patch; see rounds 4-7 in [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md) and [`toolchain/`](../toolchain/README.md)). Source HEAD: `eadfde1` (round-6 completion: direct path lock offsets and absolute-glob suffix walk on top of main's merged swarm work).

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | 11.493 | 17.335 | **10.161** | 45.916 | **blood** |
| read_small | 11.838 | 16.557 | **10.121** | 44.041 | **blood** |
| read_large | 16.749 | 22.161 | **14.603** | 62.806 | **blood** |
| write_small | 32.642 | 45.032 | **29.731** | 98.637 | **blood** |
| write_large | 56.512 | 60.02 | **42.927** | 111.757 | **blood** |
| regex_search | 140.28 | 150.743 | **80.076** | 170.869 | **blood** |
| regex_replace | 143.126 | 51.302 | **40.441** | 102.724 | **blood** |
| glob_tree | 12.928 | 19.686 | **10.943** | 62.171 | **blood** |

_Median ms per CLI invocation. Full spread (min/max/stdev), raw runs and binary hashes: `benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Rust: **8/8 wins** this run.
- Blood vs Go: **8/8 wins** this run.
- Blood vs Python: **8/8 wins** this run.
- Three 15-rep runs of the `eadfde1` binaries all produced 8/8 Blood wins; the committed run is the clean-tree run.
- Binary sizes (bytes): glob 476160 / read 494080 / regex 1252352 / write 1312256 (per-tool), forge 1497600 (unified), install 540672. Tool pins are in `benchmarks.json`.

## Variance note

The committed run ran under elevated host load, visibly widening the mutating-op spread while preserving every winner: `write_small` Blood 20.28-129.145 ms (median 29.731) vs Rust 18.701-190.032 (32.642), Go 20.848-100.605 (45.032), Python 57.775-223.802 (98.637); `write_large` Blood 30.81-139.001 (42.927) vs Rust 39.153-206.025 (56.512) and Go 42.352-207.098 (60.02). Other ops had tighter spreads (for example `regex_search` Blood 73.7-151.694, Rust 119.551-189.918; `glob_tree` Blood 9.418-25.556, Rust 10.97-15.575). `regex_replace` remains the load-sensitive op because both sides read, stage, fsync and rename the 12 MB file (this run Blood median 40.441 / min 34.232 vs Go 51.302 / 47.584; prior round-7 runs saw Go flip one loaded run while Blood's minimum stayed lower). Re-run the bench before quoting a single load-wave median.

## What changed in this optimization pass

- **Round-6 completion.** `lock_offset_path` normalizes and lowercases the target path into bytes and hashes the bytes directly to the exact same LockFileEx offset as the previous key-string path, falling back to `win_norm_path` for `.`/`..` segments; single-path write/replace/set/strip locks now use it. Absolute glob patterns with a literal `**/*suffix` tail now use a suffix walk that avoids building full path vectors for nonmatching files, sharing `fast_suffix_lit` with the relative-pattern fast path. Both changes sit on top of the merged swarm work already on main (relative glob suffix walk, guard-fold read, fresh-dest write staging, deferred grep validation).
- **Custom minimal Windows entry (toolchain patch 0002).** Windows executables enter at Blood's `@blood_min_entry` instead of `mainCRTStartup`: scrt initializer sequence, `__blood_rt_init`, narrow argv/envp rebuilt from `GetCommandLineA`/`GetEnvironmentStringsA`, `@main`, then `fflush` + `ExitProcess`. Measured on the earlier A/B: read `--help` 6.857 -> 6.075 ms and 6.672 -> 5.876 ms; bare probe 6.701 -> 5.891 ms and 6.575 -> 5.706 ms. This is the main reason `startup_help` leads Rust.
- **Write lane (merged).** Bcrypt delay-load, fresh-dest single-stat staging (`dest_fresh` + `fresh_staged_once` with temp+rename, no direct write), one-pass lock-key normalization, and serve DCE.
- **Read lane (merged).** Guard folded into the forward read, lean tail segment/count, and no fstat on head/lines streams.
- **Glob + dispatch lanes (merged).** Suffix fast-path walk without full paths for relative `**/*.txt`; literal usage strings, lazy lock context, `split_flags` clone trims; absolute-pattern suffix fast path now included from round-6 completion.
- **Round-7 `io` lane (`708346d`).** Read entry no longer constructs `PoolTasks` (its commands never need tasks); plain-write entry runs `tool_gate` first and constructs the pool only around `batch`; head/lines stream read drops the redundant `Fs.size` before the 8 KiB guard. Evals 197/0/6; 60-case rc/stdout/stderr/file parity vs the baseline binaries clean.
- **Round-7 `query` lane (`4952d41`).** For no-BOM files with an ASCII literal or ASCII required prefix, grep scans raw bytes first and validates UTF-8 only on hit files (649/650 bench files miss), falling back to the Latin-1 text tier when a hit file is invalid; `grep_text_tier` scans line breaks in place; parallel chunk joins move results; `rx_literal_template` drops a program clone. Evals 197/0/6; 61-case parity clean.
- **Fresh-dest temp seed decision.** `fresh_staged_once` uses `Clock.now()` + attempt counter rather than `BCryptGenRandom` so the write fast path keeps bcrypt delay-loaded and unloaded. The per-target file lock serializes writers for the destination, `CreateNew` refuses any pre-existing path/symlink, and taken names advance the attempt counter; this is the documented mitigated choice, not a CSPRNG claim.

## Remaining gaps / next ideas (in order)

1. **`regex_replace` load sensitivity.** Blood's work is read 12 MB + validate UTF-8/CR-scan + build output buffer + durable staged write; Go pays similar I/O and staging. This run Blood 40.441 ms vs Go 51.302; load waves can double both and flip a single run. A streaming replacement writer into the staging file would remove the 12 MB output copy but must reproduce `write_atomic_bytes` symlink/hardlink/backup/durable-rename semantics exactly; a custom durable writer could avoid the std staged-write bcrypt nonce and OsPath overhead for a smaller gain. No benchmark-specific identity-output short circuit was taken.
2. **Spawn floor.** Patch 0002 puts Blood 10.161 ms vs Rust 11.493 ms on the spawn floor; further gains would be another toolchain patch (scrt initialize/argv/envp rebuild) and must revalidate the 1023-argv / 4095-env caps and crash-trap behavior.
3. **Small-op margins.** `read_large` (14.603 vs Rust 16.749), `glob_tree` (10.943 vs 12.928), `read_small` (10.121 vs 11.838), `startup_help` (10.161 vs 11.493), `write_small` (29.731 vs 32.642) and `regex_replace` (40.441 vs Go 51.302) stay within ~1.3-2 ms of the nearest baseline; host load can compress them.
4. **Unified binary.** `blood-forge.exe` still provides the task pool before `run_tool("all")` dispatches every command; gate-first/lazy-pool dispatch there is the analogous optional shave for the unified binary (not in the per-tool bench).
5. **`regex_search`.** Still ~80 ms for the 650-file warm corpus (Rust ~140 / Go ~151), so already a 1.8x-1.9x lead; per-file path clones and read allocations remain the first place to look if more work is needed.

## Tests run with this bench (2027-01-01, round 6 completion)

- `pwsh -NoProfile -File scripts/build-blood-dev.ps1` - six binaries built with patched dev compiler `blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` + smoke via `build-blood.ps1 -SmokeOnly` (per-tool ok).
- `python evals/blood/run_blood_evals.py` (full) - **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip**.
- `python evals/run_differential.py` - 4 engines x 240 ops, **0 divergences** (960 replay ops).
- `python evals/run_adversarial.py` - **152 pass / 0 fail** (damaged, guards, links, concurrency; all four engines).
- `python evals/install/run_install_evals.py` - **24/24 passed**; `python scripts/sync-install-payload.py --check` ok.
- `python evals/bench/run_honest_bench.py --reps 15` on the clean `eadfde1` tree with `BLOOD_EXE=S:\artifacts\blood-dev-mt\bin\blood.exe` and the stable rustc on PATH - `errors_zero=True`, output parity all True, Blood wins 8/8.
- Absolute-glob custom differential (6 absolute `**/*suffix` patterns vs Go and Rust) matched exactly; direct lock-offset parity against `lock_offset_of(lock_key_of(...))` matched on 21 path forms including casing, slashes, `.`/`..`, drive-relative, UNC, root and Unicode.
- Baselines not rebuilt (Rust/Go dist binaries from 2026-12-30 timed as-is, SHA-pinned in `benchmarks.json`).
