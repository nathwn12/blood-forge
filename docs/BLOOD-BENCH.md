# blood-forge benchmarks - Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T12:47:12+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0 (`errors_zero=True`). Parity: identical on all 7 parity-checked ops (startup_help has no output digest). Toolchain: patched upstream dev `blood 0.0.30 (#85370822, store vintage #2e62482c)` (static-CRT link patch; see rounds 4-5 in [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md) and [`toolchain/`](../toolchain/README.md)).

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | **9.226** | 12.352 | 9.307 | 37.512 | rust |
| read_small | **10.094** | 13.866 | 10.655 | 42.106 | rust |
| read_large | **9.91** | 13.663 | 10.075 | 39.558 | rust |
| write_small | **13.543** | 16.945 | 14.414 | 45.14 | rust |
| write_large | 25.697 | 29.584 | **23.609** | 61.77 | blood |
| regex_search | 114.756 | 136.854 | **73.455** | 187.81 | blood |
| regex_replace | 133.196 | 42.665 | **33.266** | 95.548 | blood |
| glob_tree | **10.525** | 17.692 | 11.847 | 64.97 | rust |

_Median ms per CLI invocation. Full spread (min/max/stdev) and raw runs: `benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Python: **8/8 wins** (every run this round).
- Blood vs Go: **8/8 wins** this run. Run 1 lost `regex_replace` to Go (64.55 vs 52.53; known sandbox-bimodal op, Blood won run 2: 33.27 vs 42.67).
- Blood vs Rust: **3 wins, 5 losses** this run. Wins: write_large (23.609 vs 25.697), regex_search (73.455 vs 114.756), regex_replace (33.266 vs 133.196). Losses: startup_help (9.307 vs 9.226), read_small (10.655 vs 10.094), read_large (10.075 vs 9.91), write_small (14.414 vs 13.543), glob_tree (11.847 vs 10.525) - all five are spawn-floor-bound ops trailing by 0.08-1.32 ms.

- Binary size (round 5, static CRT): Blood per-tool 472576 (glob) / 508416 (read) / 1257984 (regex) / 1316864 (write) bytes (see benchmarks.json pins for hashes).

## Variance note (round 5 - multi-run)

Two honest-bench runs (15 reps) with the round-5 binaries on a quiet host. Medians (blood / rust):

| Run | startup_help | read_small | read_large | write_small | glob_tree | Files committed |
|---|---:|---:|---:|---:|---:|---|
| 1 | 8.5 / 7.942 | 9.681 / 8.407 | 9.172 / 9.32 | 12.068 / 10.883 | 9.763 / 9.497 | no |
| 2 | 9.307 / 9.226 | 10.655 / 10.094 | 10.075 / 9.91 | 14.414 / 13.543 | 11.847 / 10.525 | **yes (table above)** |

Stable across both round-5 runs: Blood wins write_large / regex_search vs every engine; beats Go and Python on 7-8/8 (regex_replace vs Go flips with sandbox load waves); trails Rust on the five spawn-bound ops by 0.08-1.32 ms. `read_large` flipped to Blood in run 1. Run 2 is committed above. Absolute medians in round-5 runs are quiet-host values (Rust startup_help 7.94-9.23 ms vs 12.02 ms under round-4 load); compare within-run orderings.

## What changed in this optimization pass (round 5)

- **write_small stat-collapse (`blood/common.blood`, `blood/write.blood`).** The fresh-dest fast path previously paid five metadata calls (exists + lstat + read_link in `h_write`, a re-stat inside forge `write_atomic`, and the parent-exists check inside `mkdirs_parent`). Now one `Fs.stat` (lstat-shaped; Ok = something there, Err = absent and not a symlink) proves the fresh case under the held per-target lock, and `write_fresh_bytes`/`write_atomic_fresh` try the staged atomic write first, paying `mkdirs_parent` plus one retry only on failure (the retry's error is reported; semantics preserved - temp+rename atomicity per SPEC is unchanged, no direct-write shortcut was taken because SPEC mandates temp+rename). Byte-candidate (`--from`) and `--text` paths both use it. Measured: write_small gap vs Rust narrowed to +0.87/+1.19 ms on quiet-host bench runs (was ~1.7 ms in every round-4 run).
- **Read guard NUL scan (`blood/read.blood`).** `stream_guard_ok` byte loop replaced with `std.bytes.find_byte` (same refusal semantics).
- Round-4 static-CRT toolchain, ws2_32 delay-load and serve DCE unchanged; see git history and BLOOD-OPTIMIZATION.md rounds 1-4.

## Remaining gaps / next ideas (in order)

1. Spawn floor residual (startup_help +0.08..+0.56 ms vs Rust; bare MT Blood probe +0.55..+0.83 ms in round-5 interleaved probes): scrt static-CRT startup (onexit/env/argv init) + Blood entry/rt init. Next lever is the custom minimal entry in the toolchain patch (round 4 estimated the env/argv part <0.1 ms; the exit-teardown part - replacing the `ret` after `fflush` in `push_entry_main_tail` with `ExitProcess` - was not measured). Deferred this round: it needs a compiler seed-build + std-store rebuild cycle in `toolchain/` with TLS/onexit/`_setmode` pioinfo regression risk, against an unmeasured sub-0.3 ms expected gain.
2. read_small work gap (~+0.5-0.7 ms over the floor): guard pread of the first 8 KiB is re-read by the forward window's first chunk. Folding the guard into the first forward chunk (validate the head of the chunk already read; fall back on any guard failure) saves one seek+read; not yet taken (parity-risk vs gain).
3. write_small work gap (~+0.6 ms over the floor): lock-key computation (`win_norm_path` per-segment allocations + sha256), static `bcrypt.dll` import on the write tool (std temp nonce calls `BCryptGenRandom`; delay-loading bcrypt in `blood/package.blood` would defer the map to mid-op - expected ~neutral for write_small total, positive for write `--help`), and std staged-write overhead. SPEC's temp+rename atomicity is not negotiable.
4. glob_tree (+0.27..+1.32 ms vs Rust): spawn-bound; the `**/*.txt` fast path already won round 4 run 3. No further forge-side lever identified short of the floor (item 1).

## Tests run with this bench (2027-01-01, round 5)

- `pwsh -File scripts/build-blood-dev.ps1` - 5 binaries built with patched dev compiler `blood 0.0.30 (#85370822, store vintage #2e62482c)` + smoke via `build-blood.ps1 -SmokeOnly` (per-tool ok).
- `python evals/blood/run_blood_evals.py` (full) - **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip** against the round-5 `blood-forge-*` set.
- `python evals/bench/run_honest_bench.py --reps 15` x2 this round (run 2 committed above) - errors_zero=True, output parity all True every run. Both invoked with `BLOOD_EXE=S:\artifacts\blood-dev-mt\bin\blood.exe` so provenance pins the patched fingerprint.
- Floor probes (round 5): bare MT Blood (Env-arg loop + Tasks.Live + write) trails Rust `read --help` by 0.55-0.83 ms median (101/61-rep interleaved blocks); delay-loading `api-ms-win-core-synch-l1-2-0.dll` (and ws2_32) on the bare probe measured neutral (+0.28/+0.04 ms, within noise) - not taken. `-Wl,/ENTRY:main` in package ld_flags is rejected by upstream's validator (fail-closed), so a custom entry can only ship via the toolchain patch.
- Baselines not rebuilt (Rust/Go dist binaries from 2026-12-30 still timed as-is, SHA-pinned in `benchmarks.json`).
