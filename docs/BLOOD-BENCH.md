# blood-forge benchmarks - Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T14:13:48+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0 (`errors_zero=True`). Parity: identical on all 7 parity-checked ops (startup_help has no output digest). Toolchain: patched upstream dev `blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` (static-CRT link patch + minimal Windows entry patch; see rounds 4-7 in [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md) and [`toolchain/`](../toolchain/README.md)). Source HEAD: `eb36619` (round-7 io/query lanes integrated on the five-lane merged baseline).

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | 10.385 | 14.155 | **9.279** | 42.004 | **blood** |
| read_small | 10.298 | 13.539 | **9.051** | 40.897 | **blood** |
| read_large | 11.122 | 14.737 | **10.426** | 43.74 | **blood** |
| write_small | 14.212 | 17.718 | **12.69** | 48.951 | **blood** |
| write_large | 28.9 | 34.6 | **23.3** | 69.92 | **blood** |
| regex_search | 132.153 | 153.864 | **82.828** | 209.951 | **blood** |
| regex_replace | 149.788 | 102.798 | **95.105** | 142.357 | **blood** |
| glob_tree | 11.189 | 17.132 | **10.135** | 63.586 | **blood** |

_Median ms per CLI invocation. Full spread (min/max/stdev), raw runs and binary hashes: `benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Rust: **8/8 wins** this run.
- Blood vs Go: **8/8 wins** this run.
- Blood vs Python: **8/8 wins** this run.
- Across four consecutive 15-rep runs on the merged round-7 binaries: Blood swept all 8 categories vs all three baselines in runs 1, 2 and 4; run 3 flipped only `regex_replace` to Go under a host load wave (`95.560` vs Go `58.853` ms; Blood's minimum was still lower, `31.344` vs `43.219` ms). Every other category was won by Blood in all four runs.
- Binary sizes (bytes): glob 470016 / read 494080 / regex 1252352 / write 1309184 (per-tool), forge 1487872 (unified). Pins are in `benchmarks.json`.

## Variance note (round 7 - four runs)

Blood/Rust medians for the spawn-bound ops and Blood/Go for the load-sensitive `regex_replace` (ms). The committed table above is run 4.

| Run | startup_help B/R | read_small B/R | read_large B/R | write_small B/R | regex_replace B/Go | glob_tree B/R | Sweep |
|---|---:|---:|---:|---:|---:|---:|---|
| 1 | 8.892 / 10.141 | 9.163 / 10.220 | 9.313 / 10.213 | 12.605 / 13.413 | 33.018 / 45.467 | 12.018 / 12.446 | 8/8 |
| 2 | 9.426 / 10.825 | 9.338 / 10.223 | 10.003 / 10.745 | 13.265 / 14.293 | 81.374 / 143.975 | 10.618 / 11.591 | 8/8 |
| 3 | 8.682 / 9.618 | 9.337 / 10.464 | 10.310 / 11.201 | 14.751 / 15.946 | 95.560 / **58.853** | 10.795 / 12.259 | 7/8 |
| 4 | 9.279 / 10.385 | 9.051 / 10.298 | 10.426 / 11.122 | 12.690 / 14.212 | 95.105 / 102.798 | 10.135 / 11.189 | 8/8 |

`write_large` and `regex_search` were won by Blood in all four runs (run 4: 23.3 vs Rust 28.9 / Go 34.6 ms; 82.828 vs Rust 132.153 / Go 153.864 ms). Absolute medians wave with host load; `regex_replace` is bimodal for every engine because both sides read, stage, fsync and rename the 12 MB file, so trust the ordering across runs and the minimum as well as the median. The committed run is the latest run, not a selected best.

## What changed in this optimization pass

- **Custom minimal Windows entry (toolchain patch 0002).** Windows executables enter at Blood's `@blood_min_entry` instead of `mainCRTStartup`: scrt initializer sequence, `__blood_rt_init`, narrow argv/envp rebuilt from `GetCommandLineA`/`GetEnvironmentStringsA`, `@main`, then `fflush` + `ExitProcess`. Measured on the earlier A/B: read `--help` 6.857 -> 6.075 ms and 6.672 -> 5.876 ms; bare probe 6.701 -> 5.891 ms and 6.575 -> 5.706 ms. This is the main reason `startup_help` now leads Rust by ~1.1 ms instead of trailing it.
- **Write lane (merged).** Bcrypt delay-load, fresh-dest single-stat staging (`dest_fresh` + `fresh_staged_once` with temp+rename, no direct write), one-pass lock-key normalization, and serve DCE keep the write tool at 1309184 bytes.
- **Read lane (merged).** Guard folded into the forward read, lean tail segment/count, and no fstat on head/lines streams; `read_small` / `read_large` now edge Rust.
- **Glob + dispatch lanes (merged).** Suffix fast-path walk without full paths for `**/*.txt`; literal usage strings, lazy lock context, `split_flags` clone trims. `glob_tree` now beats Rust in every run.
- **Round-7 `io` lane (`708346d`).** Read entry no longer constructs `PoolTasks` (its commands never need tasks); plain-write entry runs `tool_gate` first and constructs the pool only around `batch`; head/lines stream read drops the redundant `Fs.size` before the 8 KiB guard. Evals 197/0/6; 60-case rc/stdout/stderr/file parity vs the baseline binaries clean.
- **Round-7 `query` lane (`4952d41`).** For no-BOM files with an ASCII literal or ASCII required prefix, grep scans raw bytes first and validates UTF-8 only on hit files (649/650 bench files miss), falling back to the Latin-1 text tier when a hit file is invalid; `grep_text_tier` scans line breaks in place; parallel chunk joins move results; `rx_literal_template` drops a program clone. Evals 197/0/6; 61-case parity clean.
- **Fresh-dest temp seed decision.** `fresh_staged_once` uses `Clock.now()` + attempt counter rather than `BCryptGenRandom` so the write fast path keeps bcrypt delay-loaded and unloaded. The per-target file lock serializes writers for the destination, `CreateNew` refuses any pre-existing path/symlink, and taken names advance the attempt counter; this is the documented mitigated choice, not a CSPRNG claim.

## Remaining gaps / next ideas (in order)

1. **`regex_replace` load sensitivity.** Blood's work is read 12 MB + validate UTF-8/CR-scan + build output buffer + durable staged write; Go pays similar I/O and staging. Low-mode Blood is faster (min 27.682 ms in run 4 vs Go 59.415; run 3 min 31.344 vs Go 43.219), while host/AV load waves can double both medians and flip a single run to Go. A streaming replacement writer into the staging file would remove the 12 MB output copy but must reproduce `write_atomic_bytes` symlink/hardlink/backup/durable-rename semantics exactly; a custom durable writer could avoid the std staged-write bcrypt nonce and OsPath overhead for a smaller gain. No benchmark-specific identity-output short circuit was taken.
2. **Spawn floor.** Patch 0002 puts Blood ~1.1 ms under Rust on the spawn floor; further gains would be another toolchain patch (scrt initialize/argv/envp rebuild) and must revalidate the 1023-argv / 4095-env caps and crash-trap behavior.
3. **Small-op margins.** `read_large` (10.426 vs Rust 11.122), `glob_tree` (10.135 vs 11.189), `read_small` (9.051 vs 10.298), `startup_help` (9.279 vs 10.385), `write_small` (12.69 vs 14.212) and `regex_replace` (95.105 vs Go 102.798) are within ~0.6-1.5 ms of the nearest baseline in the latest run. They held across all four runs except the noted `regex_replace` flip, but host load can compress them.
4. **Unified binary.** `blood-forge.exe` still provides the task pool before `run_tool("all")` dispatches every command; gate-first/lazy-pool dispatch there is the analogous optional shave for the unified binary (not in the per-tool bench).
5. **`regex_search`.** Still ~83 ms for the 650-file warm corpus (Rust ~132 / Go ~154), so already a 1.6x-1.9x lead; per-file path clones and read allocations remain the first place to look if more work is needed.

## Tests run with this bench (2027-01-01, round 7)

- `pwsh -File scripts/build-blood-dev.ps1` - 5 binaries built with patched dev compiler `blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` + smoke via `build-blood.ps1 -SmokeOnly` (per-tool ok).
- `python evals/blood/run_blood_evals.py` (full) - **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip** against the final `blood-forge-*` set.
- `python evals/bench/run_honest_bench.py --reps 15` x4 this round (run 4 committed above) - `errors_zero=True`, output parity all True every run. All invoked with `BLOOD_EXE=S:\artifacts\blood-dev-mt\bin\blood.exe` so provenance pins the patched fingerprint.
- Lane parity batteries: 60 cases (io) and 61 cases (query), rc/stdout/stderr/file bytes identical to baseline builds; both lanes' eval suites 197/0/6.
- Baselines not rebuilt (Rust/Go dist binaries from 2026-12-30 still timed as-is, SHA-pinned in `benchmarks.json`).
