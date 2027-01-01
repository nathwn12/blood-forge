# blood-forge benchmarks - Blood product vs Rust/Go/Python baselines

Single source of truth: `python evals/bench/run_honest_bench.py` (regenerates `BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv` with per-binary SHA-256 pins). This file is the human summary of the latest run; never hand-edit the generated numbers.

Latest run: 2027-01-01T12:37:26+00:00, host NECESSE (Windows 11, Ryzen 7 5800X), 15 timed reps + 2 warmups per op per engine, CLI process-spawn level, rep-major interleaving, warm-read fixtures, fresh copies for mutating ops, output parity checked per op. Errors: 0. Parity: identical on all 7 parity-checked ops (startup_help has no output digest). Toolchain: patched upstream dev `blood 0.0.30 (#85370822, store vintage #2e62482c)` (static-CRT link patch; see round 4 in [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md) and [`toolchain/`](../toolchain/README.md)). NOTE: this run executed under elevated host load (Rust startup_help median 12.02 ms vs 8.63 ms in the quiet round-3 canonical run), so absolute medians are inflated ~1.4x; within-run interleaved ordering is the valid comparison. Three round-4 bench runs flip the borderline ops (startup_help / read_large / glob_tree) between blood and rust - see variance note.

| Operation | Rust | Go | Blood (product) | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | 12.02 | 16.03 | **11.76** | 47.41 | blood |
| read_small | **13.26** | 17.82 | 14.10 | 52.61 | rust |
| read_large | **12.56** | 16.89 | 13.97 | 51.03 | rust |
| write_small | **14.27** | 18.43 | 15.97 | 48.60 | rust |
| write_large | 34.35 | 42.06 | **31.29** | 82.90 | blood |
| regex_search | 150.00 | 170.41 | **94.10** | 249.26 | blood |
| regex_replace | 162.16 | 93.66 | **53.58** | 128.63 | blood |
| glob_tree | 15.09 | 22.94 | **14.70** | 83.79 | blood |

_Median ms per CLI invocation. Full spread (min/max/stdev) and raw runs: `benchmarks.json`._

## Scorecard (honest, this run)

- Blood vs Python: **8/8 wins**.
- Blood vs Go: **8/8 wins.** Closest: regex_replace (53.58 vs Go 93.66 median; Blood min 39.969 vs Go min 47.87).
- Blood vs Rust: **5 wins, 3 losses** this run. Wins: startup_help (11.76 vs 12.02), write_large (31.29 vs 34.35), regex_search (94.10 vs 150.00), regex_replace (53.58 vs 162.16), glob_tree (14.70 vs 15.09). Losses: read_small (14.10 vs 13.26), read_large (13.97 vs 12.56), write_small (15.97 vs 14.27). Round 4 moved the spawn floor by ~0.65-1.6 ms/tool (static-CRT toolchain patch + ws2_32 delay-load + serve-subtree DCE; details in BLOOD-OPTIMIZATION.md round 4): the five former startup losses are now three losses, two of them within host-load noise across runs (variance note). write_small remains the clearest residual gap (~1.7 ms this run; spawn gap plus lock/stat/write-atomic op overhead).

- Binary size (round 4, static CRT): Blood per-tool 472,576 (glob) / 507,904 (read) / 1,257,984 (regex) / 1,314,816 (write) bytes (see benchmarks.json pins for hashes; released-toolchain MD builds with the same forge changes are 325,120 / 361,472 / ~1.11 MB / 1,161,728); Rust ~0.43-0.77 MB; Go 4,166,144 bytes; Python = interpreter + scripts.

## Variance note (round 4 - multi-run)

Three honest-bench runs (15 reps) were executed with the round-4 binaries under varying host load. Absolute medians swing ~1.4x with load; the borderline spawn-bound ops flip between blood and rust. Medians (blood / rust):

| Run | startup_help | read_small | read_large | write_small | glob_tree | Files committed |
|---|---:|---:|---:|---:|---:|---|
| 1 | 15.93 / 14.01 | 13.39 / 12.78 | 15.49 / 15.24 | 23.42 / 19.18 | 15.68 / 14.19 | no |
| 2 | 12.52 / 13.10 | 12.93 / 12.88 | 12.96 / 13.04 | 18.06 / 16.36 | 16.42 / 15.07 | no |
| 3 | 11.76 / 12.02 | 14.10 / 13.26 | 13.97 / 12.56 | 15.97 / 14.27 | 14.70 / 15.09 | **yes (table above)** |

Stable across all round-4 runs: blood wins write_large / regex_search / regex_replace vs every engine; blood beats Go and Python on all 8 ops in every run; write_small trails Rust in every run. startup_help / read_large / glob_tree are coin-flips at the current floor under load; read_small trails by <1 ms. Run 3 also fixed bench provenance: `BLOOD_EXE` env override in the harness now records the patched-compiler fingerprint (`#85370822`) instead of the installed release.

## What changed in this optimization pass (round 4)

- **Static-CRT toolchain patch (the floor mover).** Upstream dev `link_policy.blood` forced `-fms-runtime-lib=dll` (`/MD`): every spawn mapped UCRT facades + `vcruntime140.dll` + `ws2_32.dll`. Patch `toolchain/patches/0001-static-crt-link-policy.patch` switches to `-fms-runtime-lib=static` with `libcmt`; forged binaries now import only kernel32/synchronization (+bcrypt where used), ws2_32 as delay-import. Interleaved `--help`: MT beats MD by 0.65-1.6 ms/tool; MT read `--help` reaches parity-or-better vs Rust. Rebuild: `toolchain/build-toolchain.ps1` + `scripts/build-blood-dev.ps1` (stages the dev `PoolTasks`->`Tasks.Live` rename; committed source stays released-compatible). Fingerprint `blood 0.0.30 (#85370822, store vintage #2e62482c)` at upstream `39173b2f`.
- **ws2_32 delay-load (`blood/package.blood`).** `ffi.windows` ld_flags `-Wl,/DELAYLOAD:ws2_32.dll` (supported by released 0.0.30 and dev). Verified loaded-module lists drop ws2_32+rpcrt4 at startup; measured gain on real tools only ~0.1-0.2 ms (C probes sized static ws2_32 at ~+0.9 ms, but the cost does not fully transfer to Blood binaries). Kept: principled, harmless. dbghelp needed no action: Blood already LoadLibrarys it dynamically on the crash path (not a static import - the round-4 hypothesis was wrong there). vcruntime140 delay-load measured neutral-to-negative (memcpy-class symbols are called during CRT init) - not taken outside the MT switch, which removes the import entirely.
- **Serve-subtree DCE (`blood/write.blood`).** `do_serve` is unreachable on every binary (tool_gate refuses `serve`; it is in no tool_cmds list). Stubbing its body to `2u8` (gate refusal wording/rc unchanged - the stub never runs) lets LTO drop the serve loop subtree: write binary 1,447,424 -> 1,161,728 bytes (MD) / 1,602,560 -> 1,314,816 (MT).
- **Bench provenance fix (`evals/bench/run_honest_bench.py`).** `BLOOD_EXE` env override for the version probe; without it the harness recorded the installed released fingerprint while timing patched-toolchain binaries.
- Round-3 regex grow fix and all round-1/2 work unchanged; see git history and BLOOD-OPTIMIZATION.md rounds 1-3.

## Remaining gaps / next ideas (in order)

1. write_small (~1.7 ms vs Rust): spawn gap plus op overhead. Clock probes put lock_open+lock_range at ~0.16 ms and the exists/lstat/symlink probes + file_nl/json checks at ~0.17 ms inside h_write; collapsing the three existence probes into one stat and skipping write_atomic's re-stat on the known-fresh fast path are the remaining forge-side shaves (~0.1-0.3 ms) - not yet taken. The rest is the spawn floor (item 2) plus temp+rename costs both engines pay.
2. Spawn floor residual (~0.5 ms bare-program vs Rust): bare MT Blood (`return 0`) still trails Rust `--help`. Ablations: manifest ~0.15 ms (not removed - UTF-8 ACP/long-path semantics), `BLOOD_BACKTRACE=0` ~0.16 ms (not taken - crash-filter semantics), entry-wrapper mimicry ~0. Remaining is scrt static-CRT startup (onexit/env/argv init) + Blood entry/rt init spread thin; a custom minimal entry (argv via GetCommandLineW is already how std reads it) is the next toolchain experiment, with TLS/onexit regression risk.
3. General regex VM path (non-literal patterns) still expands the haystack to codepoints. Bench patterns take the literal/prefix byte paths.

## Tests run with this bench (2027-01-01, round 4)

- `pwsh -File scripts/build-blood-dev.ps1` - 5 binaries built with patched dev compiler `blood 0.0.30 (#85370822, store vintage #2e62482c)` + smoke via `build-blood.ps1 -SmokeOnly` (per-tool ok). Released-toolchain build (`scripts/build-blood.ps1`, MD) also verified with the same forge sources (delayload package + serve stub compile and run under 0.0.30 #29ac5249).
- `python evals/blood/run_blood_evals.py` (full) - **197 pass / 0 fail / 0 xfail / 0 xpass / 6 skip** against the round-4 `blood-forge-*` set.
- `python evals/bench/run_honest_bench.py --reps 15` x3 this round (run 3 committed above) - errors_zero=True, output parity all True every run. Run 3 invoked with `BLOOD_EXE=S:\artifacts\blood-dev-mt\bin\blood.exe` so provenance pins the patched fingerprint.
- PE/module checks: `llvm-readobj --coff-imports` (MT binaries import kernel32/synch/bcrypt only; ws2_32 in delay-import directory), loaded-module enumeration via EnumProcessModulesEx on a stdin-blocked write process (MD delay-load drops ws2_32+rpcrt4; Rust loads 6 modules, Blood-MD 10 -> 8 with delay-load).
- Baselines not rebuilt (Rust/Go dist binaries from 2026-12-30 still timed as-is, SHA-pinned in `benchmarks.json`).
