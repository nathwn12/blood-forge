# Blood optimization log — 2027-01-01 pass

## Current state (round 6 completion, 2027-01-01)

Supersedes the round-1 and round-7 results retained in the dated log below.
Latest committed honest bench (run 2027-01-01T18:20:01+00:00, head
`eadfde1`, 15 reps, `python evals/bench/run_honest_bench.py --reps 15`):
**Blood wins all 8 ops** vs Rust/Go/Python — startup_help 10.161,
read_small 10.121, read_large 14.603, write_small 29.731, write_large
42.927, regex_search 80.076, regex_replace 40.441, glob_tree 10.943 ms
(errors=0, parity True on all 7 parity-checked ops; committed run had
elevated host-load spread on the write ops, see [BLOOD-BENCH.md](BLOOD-BENCH.md)
and `reports/benchmarks.json`). Eval gate:
`python evals/blood/run_blood_evals.py` -> 197 pass / 0 fail /
0 xfail / 0 xpass / 6 skip. Canonical bench toolchain: patched dev
`blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` via
`toolchain/build-toolchain.ps1` + `scripts/build-blood-dev.ps1`.
Full medians, spread and pin hashes: [BLOOD-BENCH.md](BLOOD-BENCH.md)
and [`BENCHMARKS.md`](reports/BENCHMARKS.md); raw data:
[`benchmarks.json`](reports/benchmarks.json). The dated round entries that
follow are kept intact as history; the earlier round-7 four-run variance
note is historical, not the current committed run.

Goal: win every category vs Rust/Go/Python baselines in `docs/BLOOD-BENCH.md`. Result (canonical 15-rep run, 2027-01-01T11:39Z): Blood wins `write_large` outright (in every bench run of this pass); beats Python 8/8; vs Go 5 wins + 2 ties + 1 loss (regex_replace median under bimodal bench-sandbox load — Blood's best rep beats Go's best); trails Rust by ~2 ms on the five startup-dominated small ops. An earlier same-day 9-rep run measured wins on `regex_search` and `regex_replace` too; the regex medians flip between runs under host load waves (see BENCH variance note) while `write_large` and the small-op ordering are stable. All numbers below are local measurements on NECESSE (Ryzen 7 5800X) unless marked as the honest bench. Semantics gate after every code change: `python evals/blood/run_blood_evals.py` stayed **197 pass / 0 fail / 6 skip**; bench parity stayed byte-identical on all ops.

## Profiling first

Local baselines (Python `subprocess` timing, 12,066,761-byte LF fixture mirroring the bench large.txt):

- `regex_replace` (bench pattern, 1 match at EOF): ~194 ms median. A no-match literal-group regex took ~198 ms and a no-group literal regex ~187 ms, while literal `replace` (byte path) took ~54 ms — so ~140 ms sat in the regex expand-to-codepoints path, not in load/write.
- `write_large`: ~68 ms (PowerShell timing; ~58 ms by Python timing). Raw 12 MB read+write in Python measured ~9 ms, so most of the time was Blood-side copies.
- Startup: empty Blood 0.0.30 program (`return 0u8`) spawns within ~0–1.5 ms of `blood-forge --help` in the same timing loop; Rust `--help` is ~2 ms below both. `PoolTasks` provide measured ~0–0.5 ms (lazy/cheap) — not the lever.
- `blood profile` on Windows reports `profiler_unavailable` for CPU sampling, so breakdowns below used temporary `err_line` clock probes in a staged copy (never in the repo source).

Clock-probe breakdown of `write --from large.txt` (12 MB, fresh dest), before fixes:

- `op_text` (read source + UTF-8 decode): ~9.5 ms — but called **twice** per write (once in `h_write` for the report length, once in `apply_to_state`).
- Cache clone + apply segment: ~27 ms. Each `str.clone()` of the 12 MB text cost ~4.6 ms, and the write path cloned it ~4 times: cache assignment, `op_text` return, `strip_feff`, `to_file_nl` (two full `replace` passes even when the text is LF-clean).
- `write_atomic`: ~6 ms. Fine.

Also caught during profiling: my first local fixture was CRLF (Windows text-mode write), which made `to_file_nl` take its slow path; the bench fixture is LF. All comparisons below use the LF fixture.

## Landed optimizations

### 1. regex_replace — literal-template byte fast path (`blood/regex.blood`)

Patterns whose compiled program is only ASCII `Ch` instructions and `Save` group markers (plus final `Match`) are fixed literals with capture ranges. New `rx_literal_template` + `apply_regex_lit_tpl` detect that shape and run the whole replace at byte level: `std.bytes.find` (memmem) for the literal, capture slices by byte offset, single-pass `Bytes` rebuild with `grow(n)`. No `chars_of` over the haystack, no per-codepoint output pushes, no per-match `Vec<u32>` building. Group 0 (`\g<0>`) and named groups are handled; anything else (classes, alternation, quantifiers, fold, non-ASCII) falls through to the existing VM, and the earlier digit-plus fast path still takes precedence.

Local: 194 ms → ~46 ms stable median in warmed-directory interleaved loops (literal-replace floor ~44 ms). Honest bench is bimodal for Blood and Go (fresh scratch dirs, freshly copied 12 MB dests, host AV/load waves): 42.95 ms median in one 9-rep run (beating Go 55.93, Rust 135.71), 112.66 ms median in the canonical 15-rep run vs Go 99.75 (Blood min rep 37.26 beats Go min 44.87; Rust min 114.72). Either way Blood beats Rust ~3x at best rep and the pre-pass 334.72 ms baseline is gone.

### 2. write_large — one read, no gratuitous copies (`blood/write.blood`, `blood/common.blood`)

- `Op.cached_text`: `h_write` reads/decodes the source once and hands it to `apply_to_state` by move instead of re-reading. (This also makes the reported source length and the written bytes come from the same read.)
- `op_text_file_nl`/`file_nl_of`: strip-FEFF + newline-normalize without clones when the text is already LF-clean and `crlf` is false (single `find_byte` scan).
- Report length no longer re-encodes the whole text (`encode_text` → byte length) on the UTF-8 path, in both `h_write` and `core_file_op`.
- Guarded byte-copy fast path in `h_write`: for `write --from` with no hash guard, `--no-backup`, non-JSON dest, dest truly absent (not exists / no lstat / not a symlink), and source bytes that are BOM-free, valid UTF-8 and CR-free — write the raw bytes via `Fs.write_atomic`/`write_durable` after `mkdirs_parent`, skipping the decode-copy entirely. Every other case (CRLF, Latin-1, UTF-16, BOM, JSON dest, existing/symlinked dest, hash guard, backup) falls back to the existing text path unchanged.

Local interleaved vs Rust: 55.7 ms → ~20–28 ms (Rust ~23–28 ms same loops). Honest bench: Blood won `write_large` in every run of this pass — 24.34, 21.86, 23.83, 22.69 and (canonical 15-rep) **27.44 ms** vs Rust 27.75 / Go 30.89, up from 73.00 ms pre-pass.

### 3. `to_file_nl` identity shortcut (`blood/common.blood`)

When `crlf` is false and the fragment contains no CR byte, return it unchanged instead of two allocating `replace` passes. Benefits every caller that normalizes small fragments too.

## Experiments that lost (measured, not kept)

- `--lto full`: read-tool `--help` 11.36 ms vs 10.75 ms (`--lto thin`), same-round interleaved. Neutral-to-worse.
- `BLOOD_CPU=native`: `--help` 12.06 ms, `read_small` 13.19 ms — worse than generic `x86-64-v3` default in the same loop.
- `--opt s` / `--opt z`: smaller binaries (1.07 MB / 0.91 MB) but slower help/read (14.33/13.81 ms and 13.68/15.44 ms vs 12.90/12.79 ms for `--opt 3`). Rejected.
- `--pgo generate` + `llvm-profdata merge` + `--pgo use=merged.profdata` (trained on help/read/hash/check over small+large): help 11.37 vs 10.57 ms, read_tail 12.32 vs 11.71 ms, hash_large equal. No gain at this binary size; rejected.
- `str.contains("\r")` as the CR test in `file_nl_of`: no faster than `find_byte` on the byte view; the 16 ms seen in probes was the CRLF fixture taking the conversion path, not the scan. Kept `find_byte`.
- Parallel `regex_replace`: the bench case has exactly one match at EOF; the cost was haystack expansion, not match search. Parallelism would not help and single-file replace semantics (leftmost, non-overlapping) make chunking risky. Not attempted beyond the byte path.

## Remaining gaps

- Startup floor: ~2 ms vs Rust on every small op (help 9.42 vs 6.97 in the bench). Empty-program probes show this is Blood 0.0.30 runtime/init, not app code; no build flag moved it. Next candidates: per-tool dispatch shapes that let LTO strip unreachable handlers, or upstream runtime-init reductions.
- `read_large --tail` splits the whole final 64 KiB chunk into line strings to keep 5; a direct last-N scan is a ~1 ms shave that cannot flip the category while the startup gap stands.
- General (non-literal) regex patterns still expand the haystack to `Vec<u32>`. A required-prefix byte pre-scan (find candidate offsets with `std.bytes.find`, convert only candidate windows) is the natural next step for the VM path; `regex_search` already wins via its literal-prefix pre-scan.

## Round 2 — 2027-01-01 (same day)

Goal: win all 8 categories vs Rust/Go/Python. Result (canonical 15-rep run, 2027-01-01T11:48Z): Blood wins `write_large`, `regex_search` (64.96 vs Rust 101.92 / Go 116.38) and `regex_replace` (61.58 vs Go 66.15 / Rust 131.74); beats Go 8/8 and Python 8/8; trails Rust by ~1.2–2.0 ms on the five startup-dominated small ops. Semantics gate after every change: `python evals/blood/run_blood_evals.py` stayed **197 pass / 0 fail / 6 skip**; bench parity stayed byte-identical on all ops; a 31-case differential battery vs the Rust/Go/Python baselines matched on rc/stdout/file bytes except one pre-existing difference (below).

Local A/B harness (bench fixtures/protocol, interleaved rounds, 15 reps) before changes: startup_help blood 10.02/rust 8.25/go 12.50; regex_search 109.70/95.78/88.67; regex_replace 53.66/127.82/49.58; glob_tree 12.74/10.02/15.73. After changes (same harness, host drift noted — compare within-run only): regex_search 65.12/102.21/90.80; regex_replace 49.26/135.63/50.98; write_large 26.46/29.25/33.34.

### Landed optimizations (round 2)

1. **Parallel corpus grep (`blood/glob.blood`, `blood/read.blood`, `blood/write.blood`, `blood/main.blood`)** — `core_grep` was rewritten around a per-file worker (`grep_one_file`: read → sniff → literal byte scan / required-prefix byte prescan / text tier → matched-line fragment, match count, skipped-binary flag, or first decode error). With ≥24 files and `Tasks.width() > 1`, files are split into ≤16 chunks run under `scope`/`fork` (same idiom as batch `parallel_write`); results are joined in file order and assembled with the exact sequential semantics: `--max` cap cuts mid-fragment by line (`split_lines` on the fragment, first `cap-count` lines kept, `truncated` set iff a further match exists), binary-skipped files are collected in order even past the cap, and the first decode error in file order fails the op. Small inputs and width-1 run the same worker sequentially. `h_grep`, `execute_op`/`handle_parsed`/`handle_line`/`worker_loop`/`route_line`/`reader_loop` and `run_cli_plain` gained `std.tasks.Tasks` in `needs` (all entries already `provide { std.tasks.PoolTasks }`). Bench `regex_search`: 111.37 → 64.96 ms median. Differential-checked: `--max=2`, `--max=0`, default cap, skipped-binary listing, and directory recursion over 30 files all byte-identical to Rust/Go/Python.

2. **regex_replace byte fast path (`blood/regex.blood`, `blood/common.blood`)** — `apply_regex_lit_tpl` was split into `apply_regex_lit_tpl_bytes` (bytes in, `Bytes` out, same count-guard failure) plus a str wrapper. New `try_regex_replace_bytes` in `h_regex` (after the lock, skipped for `--dry-run`) takes the path only when every guard proves equivalence with the text path: no CR in pattern/replacement (so `to_file_nl` is identity), no BOM of any kind, no NUL in the first 8 KiB, valid UTF-8, no CR anywhere in the file (so `dominant_crlf` is false), hash-prefix guard (if any) matches the raw bytes' SHA-256, pattern compiles to a literal template, replacement plan parses, count spec parses, and the byte apply passes its count guard. It then writes via new `write_atomic_bytes` (same stat/symlink/backup/hardlink/durable-vs-atomic tail as `write_atomic`, minus the encode step). Any mismatch returns `.None` **before any write** and the existing text path runs unchanged — refusal wording/bytes are therefore identical by construction. This skips the decode-to-`str` copy and the re-encode of the 12 MB fixture. Bench `regex_replace` median 112.66 → 61.58 ms this run (still bimodal in the sandbox; Blood min rep 39.18 beats Go min 40.99).

3. **Per-tool dispatch / dead-code elimination (`blood/main.blood`, stubs)** — all five binaries were 1,470,464 bytes because every stub called the shared `run_tool`, which references every handler. The gate logic moved verbatim into `tool_gate` (returns 255 = proceed), `run_tool` (forge/all) keeps the old routing, and new `run_tool_read/write/regex/glob` + `run_cli_read/write/regex/glob` reference only their own handlers (`cli_rest` shared tail-slicing). Sizes after `--lto thin`: read 359,424, glob 323,072, regex 1,101,824, write 1,447,424, forge 1,495,040 bytes. Warm `--help` medians did **not** move (see dead ends) — the win is footprint/cold-load, not the warm spawn floor.

4. **`read --tail` backward cut (`blood/read.blood`)** — `stream_tail_inner` now scans the assembled chunk bytes backward from the end (skipping one trailing break, CRLF counted once) to find the start of the Nth-from-last line, decodes only `av[cut..]`, and keeps the existing split/take/elide tail logic on that slice. Chunk assembly pops chunk `Vec`s instead of cloning each 64 KiB segment. Differential-checked on CRLF, no-trailing-newline, trailing-blank-line, empty, single-line, elision and `--full` cases. One pre-existing cross-engine difference was confirmed unchanged: CR-only line endings — Blood (like Go/Python) splits on `\r`, Rust splits on LF only (`one\rtwo\rthree\r` with `--tail=2` → Blood `two\nthree\n`, Rust whole-file). The eval suite (Python-oracle) passes this as-is.

5. **Glob `**/<suffix>` fast path (`blood/glob.blood`)** — in the relative-pattern branch of `core_glob`, a two-segment pattern whose first segment is `**` and whose second is `*` + literal (no `*?[]` in the literal) matches by lowercased basename suffix (`ascii_lower(base_name(rel)).ends_with(lit)`) instead of `split("/")` + `lower_strs` segment allocation per file. Equivalent to `glob_segs_rec` for this shape (basename segment vs `*<lit>`), case-insensitivity preserved. Differential-checked: `**/*.txt`, `**/*`, `**/*.t?t` (meta → slow path), `a/**/*.txt`, `**/*txt`.

### Experiments that lost (measured, not kept) — round 2

- **Strip**: `llvm-strip --strip-all` on `blood-forge-read.exe` — size unchanged (1,470,464), no debug sections exist (`.text` 0x142ef6 is real code). Interleaved `--help` median 11.23 stripped vs 10.42 original. No-op; not added to the build.
- **Startup floor probes**: a bare 48 KB Blood program (`pub fn main() -> u8 { 0u8 }`, no `needs`, no `provide`) spawns at median 11.12 ms vs Rust `--help` 9.47 ms in the same interleaved loop — the same floor as the full tools. Variants with `std.sys.Host` provide, `PoolTasks` provide, and an `Env.arg` collect loop are all within noise of bare. Conclusion: the ~1.5–2 ms Blood-vs-Rust spawn gap on this host is Blood 0.0.30 Windows runtime/CRT init, not app code, argv allocation, provider scope, `PoolTasks`, or binary size. (Upstream dev has a runtime env-knob scan fix, PR #14413, not in 0.0.30; a minimal-env launch shaved ~0.5 ms off *every* engine including Rust, i.e. OS process-creation cost, not an app lever.)
- **Per-tool DCE (above)** shrank binaries 4x but did not move warm `--help` medians (10.82 vs 10.82 interleaved on the read tool) — kept for footprint only.
- **`--lto full`** on the DCE'd read tool: 342,016 bytes, `--help` median 10.62 vs 10.69 (`--lto thin`) interleaved — neutral. **`BLOOD_CPU=generic`**: median 10.64 — neutral. **`BLOOD_THREADS=1`**: median 11.41 — worse/noise. None taken; build stays `--release --opt 3 --lto thin` (round 1 already rejected `--opt s/z`, `--pgo`, `BLOOD_CPU=native`).
- **argv/help fast path**: `std.sys.Env.arg_bytes(u64) -> Option<Bytes>` does exist in 0.0.30 (compile probe), but the lever is empty: `--help` never reaches `split_flags`/Map construction (`tool_gate` returns first), and in one interleaved 41-round loop the bare 48 KB probe measured 8.70 ms median vs 8.81 ms for `blood-forge-read --help` and 9.20 ms for the forge binary — all argv decode + gate + usage-build + print work together are ~0.1 ms. Not restructured for that.
- **Parallel `regex_replace`**: still a single-file op; the bench match sits at EOF and the byte path already removes the decode/encode copies. The remaining time is read + fsync (`--no-fsync` not passed by the bench) + write, which is sandbox-bimodal for every engine. Not parallelized.
- **General VM byte pre-scan for `apply_regex_text`**: unchanged this round. The bench replace pattern is a literal template and takes the byte path; grouped/class patterns still expand the haystack to codepoints. Recorded as the next lever (candidate-window prescan in `find_cap_pre`), not attempted blind.

### Remaining gaps (round 2)

- Startup floor: ~1.2–2.0 ms vs Rust on the five small ops — upstream Blood 0.0.30 runtime init on Windows (evidence above). Remaining lever is a toolchain upgrade past 0.0.30 (dev carries the env-scan fix and a `PoolTasks`→`Tasks.Live` rename), which needs its own breaking-change pass; out of scope for this round.
- `regex_replace` vs Go is a sandbox-bimodal coin flip at the median (Blood won this run's median and min); the stable statement is Blood ≈ Go ≪ Rust on this op.
- Write tool is still 1.45 MB: `write.blood` + batch + serve are genuinely reachable from it. The `serve` op remains gate-refused on every binary including `blood-forge.exe` (pre-existing: `tool_cmds` has no `serve` entry; verified unchanged this round).

## Round 3 — upstream dev toolchain attack on the startup floor + regex_replace stability (2027-01-01)

Goal: beat Rust on all 8 ops (Blood already beat Go/Python 8/8 after round 2; losses were the five startup-floor ops by ~1.3–2.0 ms). This round built Blood from upstream dev source, measured the spawn floor and every documented lever, and profiled `regex_replace` after a bench run flipped to Go.

### Dev toolchain bootstrap (worked first try on Windows)

Cloned `https://github.com/anomalyco/blood.git` at `39173b2f35a9a2afc9846763cb263cc5e610d84d` into `S:\artifacts\blood-dev` with `-c core.autocrlf=false -c core.eol=lf -c core.symlinks=false` (per upstream `docs/windows-bootstrap.md`). Direct seed build with installed 0.0.30 worked — no IR/WSL2 detour needed:

```powershell
blood load --stage-only .
blood build blood.drive.main -o .\blood-dev.exe
.\blood-dev.exe build --std-store .\std-store
$env:BLOOD_STD_STORE = (Resolve-Path .\std-store).Path
.\blood-dev.exe build bdev.main -o .\bdev.exe
```

Fingerprints: installed `blood 0.0.30 (#29ac5249, store vintage #0a10e4f8)`; dev-built `blood 0.0.30 (#73f1c0f6, store vintage #2e62482c)` (same version number, different source/store hashes — the tree includes PR #14413 `717ac943c perf(rt): stop env scan at the first mismatching byte`, which only accelerates scans over huge non-matching env entries).

### Spawn-floor measurements (interleaved, same loop, this host)

Bare 48 KB probe (`pub fn main() -> u8 { 0u8 }`, no needs/provide), 51 reps, median ms:

| Binary | Median |
|---|---:|
| Rust `editrs-read --help` | 10.92 |
| Bare, dev toolchain | 12.40 |
| Bare, 0.0.30 | 12.59 |

Second interleaved run (41 reps, with flag variants): Rust 9.57, bare-dev 10.90, bare-0.0.30 11.29, `--frame-pointer none` 11.65, `--trap abort` 11.26, `--tune-cpu=znver3` 11.24, `--opt 0 --lto off` 11.49. Dev is ~0.2–0.4 ms under 0.0.30 (within ~2× noise) and stays ~1.3 ms over Rust. Env-heavy test (60 extra `BLOOD_*` vars, sequential — indicative only): the PR #14413 scan saves <1 ms there and ~0 ms at normal env sizes.

Full-forge dev bench (5 binaries rebuilt with dev; one honest-bench run): startup_help 11.47 vs 0.0.30-same-day 11.19; read_small 10.12 vs 10.36; read_large 10.72 vs 10.47; write_small 14.00 vs 14.10; write_large 25.75 vs 27.11; regex_search 69.10 vs 67.58; regex_replace 80.16 vs 44.57 (both engines inflated by a load wave: Go 85.90 vs 47.53 same runs; ratio ≈0.93 both ways); glob_tree 11.99 vs 12.34. Within host noise — no material dev gain on any op.

### Experiments that lost (measured, not kept) — round 3 floor hunt

- **Dev-only build flags**: `--frame-pointer none`, `--trap abort`, `--tune-cpu=znver3`, `--opt 0 --lto off` on the bare probe — all within noise of (or worse than) dev default. CS-PGO not tried: it profiles codegen hot paths, not process spawn.
- **Manifest**: Blood embeds a UTF-8/long-path manifest (`.rsrc`); Rust has none. C hello with/without embedded manifest: 10.30 vs 9.86 ms median (51 reps, noisy mins) — at most ~0.2–0.4 ms, not the gap. Removing it via package `ffi` ld_flags is deliberately fail-closed in upstream's validator, and it would drop UTF-8 ACP + long-path semantics — not an honest forge lever.
- **Stack reserve** (Blood 8 MB vs Rust 2 MB): C hello linked `/STACK:8388608` vs default — identical medians (9.16 vs 9.22).
- **`BLOOD_BACKTRACE=0`** (skips `__blood_rt_init` thread-init + exception-filter install): ±0.1 ms. IR inspection confirms that init is getenv + `rt_thread_init` + `SetUnhandledExceptionFilter`, and Blood's entry wrapper (SetErrorMode/SetThreadStackGuarantee/3×`_setmode`/fflush) costs ~0 ms (C mimic binary: 9.31 vs plain C 9.41). Bare Blood PE has no TLS callbacks; imports are the usual UCRT facades + VCRUNTIME140.
- **Conclusion**: the residual ~1.3 ms is loader/CRT/runtime-init cost inside upstream Blood on Windows, spread over many small items (DLL facades, TLS template, CRT initializers, FLS registration, exit teardown). No single forge-controllable lever reaches it; PR #14413 was the only startup fix in the v0.0.30→dev delta besides a module-pin addition.

### Why the dev toolchain was not adopted

Dev renamed `std.tasks.PoolTasks` → `std.tasks.Tasks.Live` (layer). Forge stubs (5 files) fail to load under dev until renamed; renamed stubs then fail under released 0.0.30 (`unknown layer std.tasks.Tasks.Live`). Porting committed source now would make blood-forge unbuildable with the only released toolchain, for zero measured material gain. The dev-built set (built from a staged rename) passed evals 197/0 and benched equal, so the port itself is proven trivial: when a release ships `Tasks.Live`, rename the 5 stub `provide` lines. There is no toolchain pin for unreleased HEAD in `package.blood`; `scripts/build-blood.ps1 -BloodExe` already accepts an alternate compiler path for experiments.

### regex_replace vs Go — profile, root cause, fix

A post-round-2 honest-bench run flipped the median to Go (Blood 102.63 / Go 60.87; mins 40.14 / 42.19) under sandbox load waves, so the byte path was clock-probed in a staged copy (segments, 12 MB fixture, C: temp dir): read 8–10 ms, UTF-8/CR validate 1.1–1.7 ms, compile ~0.05 ms, SIMD find ~0.4–1.0 ms, in-loop prefix copy 3.8–5.1 ms (first-touch page faults on the fresh output arena), then a final ~5 ms inside `apply_regex_lit_tpl_bytes` after the loop. Root cause: `out.grow(n)` reserved exactly input size; the last tail push exceeded capacity by a few bytes and forced a full 12 MB realloc+copy at the very end. Write+sync segment measured 16–106 ms across reps (AV/load waves) for Blood — Go's temp+sync write has the same exposure.

Fix (landed): reserve slack in both byte applies — `out.grow(n + n / 16u64 + 4096u64)` in `apply_regex_lit_tpl_bytes` and `apply_regex_dig` (`blood/regex.blood`). Reservation is lazy (grow probe ~0.02 ms); output bytes, count-guard failures, and refusal messages are unchanged. Post-fix evidence: local interleaved A/B (21 reps, fresh copies, same dir) Blood median 45.06 / Go 51.35 (mins 38.98 / 46.08); honest bench run 1 Blood 41.74 vs Go 44.95; run 2 Blood 84.03 vs Go 89.13 (both in a load wave). Blood now beats Go on regex_replace median+min in every post-fix run; absolute medians still wave with host load, so the stable claim is the ordering, not a fixed ms value. Evals stayed **197 pass / 0 fail / 6 skip**; bench parity stayed byte-identical on all ops in every run.

Not pursued: streaming the replacement to the temp file instead of building the output buffer (would save the ~4 ms copy but must replicate `write_atomic_bytes` stat/symlink/hardlink/backup/durable-rename semantics exactly — parity risk disproportionate to the remaining margin), and std `Fs.read` internals (upstream).

## Round 4 - PE import-table attack: static-CRT toolchain patch + ws2_32 delay-load + serve DCE (2027-01-01)

Goal: beat Rust on all 8 ops by eliminating Blood's per-spawn loader/CRT/import overhead (round 3 ended 3W/5L vs Rust; losses were the five startup-bound ops by 1.2-2.5 ms). Hypothesis from the coordinator: Blood statically imports dbghelp.dll + ws2_32.dll + vcruntime140.dll, costing ~1-2 ms/spawn. Verdict: **half right**. dbghelp is NOT a static import in Blood (crash runtime LoadLibrarys it dynamically; dev `crash_trace_tests` asserts no `-ldbghelp`). Blood statically imports WS2_32 (4 ordinal symbols: closesocket/ioctlsocket/setsockopt/WSAGetLastError - no WSAStartup; retained via std net/poll code) and VCRUNTIME140 (__C_specific_handler, __current_exception(_context), memcmp/memcpy/memmove/memset). Rust imports neither (kernel32/ntdll/bcryptprimitives + UCRT facades). The floor mover was static CRT, not delay-load alone.

### Quantification (C probes, clang MSVC target, interleaved python spawn timing)

Probes differing by one import (call kept live via a magic-arg branch), 201 reps, medians (quiet-ish host):

| Probe | Median | Delta vs plain MD |
|---|---:|---:|
| plain /MD (UCRT facades + vcruntime) | 9.67 | - |
| + static ws2_32.dll | 10.57 | +0.90 ms |
| + static dbghelp.dll | 12.61 | +2.94 ms |
| + both static | 12.66 | +2.99 ms |
| both delay-loaded (/DELAYLOAD + delayimp.lib) | 9.83 | ~0 |
| plain /MT (static CRT, kernel32 only) | 9.07 | -0.60 ms |
| vcruntime140 delay-load only | ~neutral (12.05 vs 11.59 in an inflated run) | memcpy-class symbols fire during CRT init |

Blood tool sizes at round-4 start (MD): glob 323,072 / read 359,424 / regex 1,101,824 / write 1,447,424 / forge 1,495,040 bytes - write/forge bloated by the unreachable serve subtree (below).

### Experiment 1: ws2_32 (and vcruntime140) delay-load via package.blood

Upstream dev (and released 0.0.30 - verified) admits `-Wl,/DELAYLOAD:<dll>` in `ffi.windows.ld_flags` (links delayimp.lib automatically). Staged builds of read/glob with `["-Wl,/DELAYLOAD:ws2_32.dll"]` (variant `ws`) and `+ vcruntime140.dll` (variant `wsvc`): PE gained a real delay-import directory (Ldr top-level module check via EnumProcessModulesEx on a stdin-blocked write process: MD loads ws2_32+rpcrt4 among 10 modules; delay variant loads 8, neither ws2_32 nor rpcrt4). **But spawn did not move**: 201-rep interleaved `--help` cur 10.54/10.77 vs ws 10.56/10.84 vs wsvc 10.81/11.23 (rust 9.30/9.39). The C-probe ws2 cost (+0.9 ms) does not transfer to Blood binaries (~+0.1-0.2 ms realized). Kept the ws2_32 delay-load in `blood/package.blood` (principled, harmless, works on both toolchains); vcruntime140 delay-load rejected (neutral-to-negative measured, CRT init calls into it early in MD mode).

### Experiment 2: static-CRT toolchain patch (adopted)

Dev `compiler/drive_core/link_policy.blood` forces `-fms-runtime-lib=dll` + `/NODEFAULTLIB:libcmt` and links `-lmsvcrt -lucrt -lvcruntime`. Patch (shipped as `toolchain/patches/0001-static-crt-link-policy.patch`): `-fms-runtime-lib=static`, drop NODEFAULTLIB, system libs become kernel32/synchronization/bcrypt/ws2_32/libcmt/legacy_stdio_definitions. Rebuilt compiler (`blood-dev-mt.exe`, fingerprint `blood 0.0.30 (#85370822, store vintage #2e62482c)` at upstream `39173b2f`) + fresh std-store (fingerprint-bound; rebuild required), forge rebuilt with staged `PoolTasks`->`Tasks.Live` rename.

Resulting MT binaries import only KERNEL32 + api-ms-win-core-synch (+ bcrypt where used); WS2_32 sits in the delay-import directory; no VCRUNTIME140/UCRT facades. Sizes grow (glob 472,576 / read 507,904 / regex 1,257,984 / write 1,602,560 pre-stub) but interleaved `--help` (151 reps, two runs) MT beats MD by glob 0.63-0.89 ms, read 1.19-1.65 ms, write 0.31-0.64 ms; MT read `--help` reaches parity-or-better vs Rust in the final 151-rep run (11.95 vs 12.09). A later 151-rep A/B (loaded host) confirmed MT < MD on every tool (read -1.55, write -1.56, glob -0.95) - per-tool MD was also built with the same forge changes and lost everywhere, so no mixed-toolchain ship.

Reproducibility: `toolchain/build-toolchain.ps1` (clone pinned commit -> apply patches -> seed-build compiler -> fresh std-store -> `bin\blood.exe` shim) + `scripts/build-blood-dev.ps1` (stage + rename + build + smoke). Committed forge source still builds with released 0.0.30 (verified MD builds with the round-4 forge changes).

### Experiment 3: serve-subtree DCE (adopted, forge source)

`do_serve` (write.blood) is unreachable on every binary: `tool_gate` refuses `serve` (in no `tool_cmds` list; verified for per-tool and forge binaries - refusal wording/rc = gate's, unchanged). Its body is stubbed to `2u8` with a comment; LTO then drops the reader/worker-loop subtree. Write binary: MD 1,447,424 -> 1,161,728; MT 1,602,560 -> 1,314,816 (-288 KB both). Glob size unchanged (serve already DCE'd there). Evals 197/0 and smoke serve-refused rc=2 preserved.

### Ablations of the MT residual floor (measured, not taken)

- Bare MT program (`pub fn main() -> u8 { 0u8 }`, 195 KB) interleaved vs Rust glob `--help`: still +~0.55 ms (inflated run: bare 13.70 vs rust 13.15; mt_glob 13.87, so app help path ≈ +0.17 ms). Residual is scrt static-CRT startup (onexit-table init, narrow env/argv config, _initterm over XIA/XCA) + Blood entry wrapper (SetErrorMode/SetThreadStackGuarantee/3x_setmode) + `__blood_rt_init` global ctor (getenv check + stack guarantee + SetUnhandledExceptionFilter) + exit teardown, spread thin - no single ≥0.3 ms item found.
- `BLOOD_BACKTRACE=0` on mt_glob: -0.16 ms (13.71 vs 13.87). Not taken: disables crash filter/backtraces (semantics).
- Manifest strip (zeroed .rsrc resource directory on a copy of mt_glob): -0.15 ms, within noise. Not taken: embedded manifest carries UTF-8 ACP + long-path semantics Blood relies on.
- TLS: Blood/MT binaries have a .tls directory with an (empty-looking) callback array; Rust has 2 real TLS callbacks. No TLS-callback cost asymmetry to exploit. No Guard CF in either (DllCharacteristics = NX only both).
- Custom minimal entry (skip scrt narrow-env/argv init; std already reads argv via GetCommandLineW): estimated <0.1 ms (env copy is small); deferred due to TLS/onexit/security-cookie regression risk vs the remaining gap.
- write_small forge path clock probes (staged `err_line` timestamps in h_write): lock_open+lock_range+key ≈ 0.16 ms median; existence probes (exists/lstat/read_link) + file_nl_of + check_json_path ≈ 0.17 ms; write_atomic segment (stat + temp+rename) similar order. Collapsing probes to one stat + skipping write_atomic re-stat is a ~0.1-0.3 ms remaining shave - identified, not yet taken (parity-risk disproportionate this round; listed in BLOOD-BENCH.md remaining gaps).

### Bench outcome (3 runs, honest harness, 15 reps; committed = run 3)

Run 3 (errors 0, parity all True): Blood wins startup_help (11.76 vs Rust 12.02), write_large (31.29 vs 34.35), regex_search (94.10 vs 150.00), regex_replace (53.58 vs 162.16), glob_tree (14.70 vs 15.09); loses read_small (14.10 vs 13.26), read_large (13.97 vs 12.56), write_small (15.97 vs 14.27). Vs Go/Python: 8/8 every run. Across runs 1-3 the borderline ops flip with host load (run 1: help/read_large losses; run 2: help/read_large wins, glob loss; run 3: glob win) - MT puts Blood at parity-or-better on help/read/glob modulo load noise, still behind on write_small in every run. Absolute medians in all round-4 runs are inflated ~1.4x by host load (Rust startup_help 12.0-14.0 vs quiet round-3 8.63); compare within-run orderings.

Evals: **197 pass / 0 fail / 6 skip** on the final MT set (also smoke per-tool ok via build-blood-dev). Bench provenance fixed this round: harness `BLOOD_EXE` env override records the patched fingerprint (#85370822) - runs 1-2 initially mis-recorded the installed release fingerprint; run 3 (committed) used the override.

Remaining gap to 8/8 vs Rust: write_small (~1.7 ms: spawn residual + lock/stat/atomic op overhead) and load-noise parity on read_small/read_large/glob. Next levers in order: (1) write_small stat-collapse fast path, (2) custom minimal CRT entry in the toolchain patch, (3) upstream adopting static-CRT linking (then delete toolchain/).


## Round 5 - write stat-collapse + read guard scan; spawn floor stands (2027-01-01)

Goal: win the last three ops vs Rust (read_small, read_large, write_small) and hold all 8 across runs. Result after two honest 15-rep bench runs on a quiet host (run 2 committed): Blood vs Rust 3W/5L both runs; vs Go 7W/1L then 8/8; vs Python 8/8 both. Wins: write_large, regex_search, regex_replace (run 2 also vs Go). Losses are the five spawn-bound ops by 0.08-1.32 ms. Evals **197 pass / 0 fail / 6 skip**; bench parity byte-identical, errors 0, both runs.

### Landed

1. **write_small stat-collapse** (`blood/common.blood` `dest_fresh`/`write_fresh_bytes`/`write_atomic_fresh`, `blood/write.blood` `h_write`): the fresh-dest path paid exists+lstat+read_link, a re-stat in forge `write_atomic`, and `mkdirs_parent`'s parent-exists probe. One lstat-shaped `Fs.stat` now proves absent-and-not-symlink under the held per-target lock (state cannot change meanwhile), and the staged write is attempted first with `mkdirs_parent`+retry only on failure. SPEC atomicity (temp+rename) untouched - a direct single-open write was considered and rejected on SPEC grounds ("Writes are atomic: temp file in the same directory + rename over target"), same staging Rust/Go use. write_small gap vs Rust: +1.19 ms (run 1), +0.87 ms (run 2), vs ~1.7 ms in every round-4 run.
2. **Read guard scan** (`blood/read.blood`): NUL byte loop -> `std.bytes.find_byte`, identical guard refusals.

Local interleaved A/B (31 reps, pre-bench): gaps blood-rust startup_help +0.29, read_small +0.68, read_large +0.54, write_small +0.76 ms - i.e. read/write work gaps of ~0.25-0.47 ms over the shared floor gap.

### Experiments that lost / were deferred (measured, not kept) - round 5

- **Delay-load `api-ms-win-core-synch-l1-2-0.dll`** (bare probe, package ld_flags; also combined with ws2_32): 101-rep interleaved medians vs bare MT baseline +0.28 ms / +0.04 ms - neutral. Not taken (loader already resolves the apiset cheaply; same pattern as round-4 vcruntime140).
- **`/ENTRY:main` via package ld_flags**: rejected by upstream's fail-closed ld_flags validator ("is not allowed in 'ld_flags'"). A custom minimal entry therefore requires a toolchain patch (0002) with compiler seed-build + std-store rebuild.
- **Custom minimal entry / ExitProcess tail**: not attempted this round. Round-4 ablation put the env/argv-copy part at <0.1 ms; the exit side (`push_entry_main_tail` ends `fflush` + `ret i32 ec` - patching to `ExitProcess(ec)` would skip scrt `exit` teardown) is unmeasured. Deferred: rebuild cycle + TLS/onexit/`_setmode` pioinfo init must be revalidated (envp reconstruction is the risky part - `std.rt.env_at` reads only the `@__blood_environ` store from scrt's envp), against an expected sub-0.3 ms gain that cannot by itself flip read_small (+0.56..+1.27) or glob_tree (+0.27..+1.32).
- **Bare-probe floor** (round 5, 101/61-rep interleaved): bare MT Blood trails Rust `read --help` by 0.55-0.83 ms median; the real read tool's `--help` trails by only 0.08-0.56 ms in bench runs (bare probe's Env loop + Tasks.Live provide is its own overhead; app help path ≈ floor).

### Write-path syscall count (bench write_small, honest accounting)

Blood after collapse: lock open (CreateFile spans.lock) + LockFileEx + sha256/norm key compute + 1 stat (dest_fresh) + std staged write (temp_seed nonce - BCryptGenRandom via statically-imported bcrypt.dll on the write tool - + CreateNew temp + WriteFile + close + rename) ≈ 8 syscalls + 1 crypto RNG call. Rust: 3 stats (exists/symlink_metadata/parent) + multi-link probe (open fails fast on absent dest) + temp create/write/rename + LockFileEx on a once-opened global handle. SPEC lock+atomic semantics are identical; the residual gap is floor (~0.5 ms) + lock-key/nonce/staged-write overhead (~0.1-0.3 ms), not missing semantics.

### Remaining gaps (round 5 close)

- The five spawn-bound losses are one gap (the ~0.5 ms bare floor) plus small per-op work residuals (read guard re-read, lock-key allocations, bcrypt import). Closing them needs the custom-entry toolchain patch (item 1 in BLOOD-BENCH.md remaining gaps) or an upstream release moving the floor; forge-side shaves left are each <0.2 ms and cannot flip the category alone.
- All other ops hold across both round-5 runs and every round-4 run vs Go/Python; `read_large` flipped to Blood in run 1 (9.17 vs 9.32) and trails by 0.17 ms in run 2 - load noise at the floor.

## Round 6 - custom minimal Windows entry (toolchain patch 0002, swarm lane `entry`)

Goal: take the round-5-deferred custom-entry lever and measure it honestly. Result: **landed** as `toolchain/patches/0002-minimal-windows-entry.patch` (on top of `0001`). Windows executables now enter at Blood-emitted `@blood_min_entry` (`/ENTRY:blood_min_entry`) instead of `mainCRTStartup`. The entry runs the scrt initializer sequence the static CRT requires (`__scrt_initialize_crt` + `__scrt_initialize_onexit_tables` + `_initterm_e` over `.CRT$XI`, which also initializes the security cookie/stdio), calls `__blood_rt_init` directly (the only `.CRT$XCU` global ctor Blood emits - verified by grep over `compiler/`), reconstructs narrow argv/envp in static buffers from `GetCommandLineA`/`GetEnvironmentStringsA` with full MSVC backslash/quote rules (caps: 1023 stored argv slots, 4095 env entries - beyond-cap entries are dropped, not crashed on), calls `@main`, then `fflush(NULL)` + `ExitProcess(rc)`. No scrt argv/env/locale construction, no `exit()` teardown (atexit/onexit handlers registered by CRT init do not run; Blood emits none). `0002` also adds static `-llibucrt`/`-llibvcruntime` to the Windows system libs: with no startup object pulled, their default-library directives never fire, and `-lucrt`/`-lvcruntime` link the *dynamic* import libs instead (measured: facade imports return). GUI-subsystem executables keep the explicit subsystem; `HostExport` keeps `mainCRTStartup`.

### Quantification (C probes first, then Blood A/B)

C probes (clang MSVC target, interleaved python spawn timing, 101 reps): plain MT `main` 8.64 ms vs custom-entry (argv+env parse only) 7.33 ms (-1.30) and custom-entry + CRT calls 7.84 ms (-0.80) - but those CRT calls silently linked the *dynamic* ucrt import lib. With static `libucrt`/`libvcruntime`, a naive custom entry crashes (0xC0000005): `malloc` works lazily, `getenv` crashes (no environ), `_initterm(__xi_a,__xi_z)` called directly crashes (bad range as referenced from a non-CRT TU), `printf` crashes after scrt init alone. The working sequence (markers localize each step): `__scrt_initialize_crt` + `__scrt_initialize_onexit_tables` fixes `getenv`; adding `_initterm_e` over `.CRT$XI` fixes `printf`/`_setmode`/stdio; `.CRT$XC` ctors run via `_initterm` after scrt init. That full sequence in C: 7.23 ms vs plain MT 8.08 ms in the same loop (-0.85).

Blood A/B (101-rep interleaved medians, two runs, MT `0001`-only vs MT+`0002`): read `--help` 6.857 -> 6.075 (-0.78) and 6.672 -> 5.876 (-0.80); bare probe 6.701 -> 5.891 (-0.81) and 6.575 -> 5.706 (-0.87). Rust empty probe in the same loops: 7.33 / 7.06 ms - patched Blood now beats the Rust spawn floor by ~1.2-1.4 ms on `--help`. PE checks: subsystem CUI, imports kernel32 + api-ms-win-core-synch (+ bcrypt on write, ws2_32 delay-import unchanged) - no CRT facades.

### Semantics evidence (all on the patched tool set)

- Smoke (`scripts/build-blood.ps1 -SmokeOnly`): per-tool `--help` rc0, no-args/serve/exec rc2, batch round-trip - all ok.
- Evals: **197 pass / 0 fail / 6 skip** (`--blood-dir` = patched set).
- Focused parity vs the `0001`-only MT builds (13 cases: help, read head/tail/check/hash, write small/large, grep, regex replace, glob tree, rc2 refusals): stdout/stderr/rc/file bytes identical (dest-dir names normalized).
- Trap/backtrace: bare divide-by-zero probe prints identical `blood trap: division_by_zero ... backtrace:` frames and rc 101 under both entries (`__blood_rt_init` direct call preserves the crash filter).
- Quoted path with spaces (`space dir\\f.txt`) reads identically patched vs current.

### Dead ends / risks recorded

- **Direct `_initterm(__xi_a, __xi_z)` from a custom entry crashes** (0xC0000005 before any output) - the section bounds only resolve correctly inside the scrt objects; hence `__scrt_initialize_crt` + `_initterm_e` (both worked; `_initterm` over xi also worked after scrt init, `_initterm_e` is the canonical scrt call).
- **Skipping xi entirely** crashes at `_setmode`/stdio first use in the static CRT (dynamic-ucrt probes misleadingly passed - `ucrtbase.dll` self-initializes at loader time).
- **Skipping scrt init but calling Blood code paths anyway** is not viable: `@main` wrapper calls `_setmode` x3 and the fail-exit path calls `printf`/`fflush`/`_dup2`.
- **Internal scrt symbols** (`__scrt_initialize_crt`, `__scrt_initialize_onexit_tables`, `__xi_a/__xi_z`, `_initterm_e`) are MSVC-version-specific, not public API. The patch is pinned to the toolchain's MSVC/SDK set and must be revalidated on toolchain bumps; if upstream ever links static CRT itself, delete `toolchain/` as before.
- Caps (1023 argv / 4095 env) and the 32 KiB command-line buffer are the entry's hard limits; forge/compiler-class CLIs sit orders of magnitude below them. Programs built with the patched compiler also get the entry (including a future self-hosted `blood.exe` rebuild) - the compiler binary itself is seed-built with the *released* compiler, so it keeps the normal CRT entry today.
- `0001` patch file normalized CRLF -> LF plus `toolchain/patches/.gitattributes` (`*.patch eol=lf`): plain `git apply` of the CRLF patch failed against the LF upstream tree on this host; both patches now apply cleanly in order on pristine `39173b2f` (verified).



## Round 7 - merged five-lane baseline verified + parallel io/query refinement (2027-01-01)

Goal: resume the paused merged tree, confirm the five earlier swarm lanes actually win all 8 honest-bench categories, then run two parallel lanes for a further boost.

### Baseline check at `2c296d8` (five prior lanes merged)

Rebuilt with the patched dev toolchain via `scripts/build-blood-dev.ps1` (`blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)`), evals `197 pass / 0 fail / 6 skip`, one serialized 15-rep honest bench: Blood won **all 8** vs Rust/Go/Python on the first run of the merged tree (startup_help 7.731 / read_small 8.755 / read_large 7.637 / write_small 10.606 / write_large 17.958 / regex_search 58.58 / regex_replace 29.551 / glob_tree 9.276 ms; Rust 9.405 / 9.532 / 8.108 / 11.904 / 24.408 / 98.553 / 124.405 / 11.317; Go 13.224 / 12.969 / 10.687 / 14.336 / 27.916 / 111.344 / 38.724 / 16.597). The merged lanes were entry `b7804ac` (toolchain patch 0002 minimal Windows entry), dispatch `64d29ab`, read `d3bd16f`, glob `2410e63`, write `b804489`; merges `2ddfa34`, `a3032f4`, `c95e056`, `fda62ca`, `2c296d8`.

### Two parallel lanes from `2c296d8`

Provisioned manually with `swarm.mjs start ... main io,query` (two disjoint write scopes; no `delegate_task isolation:"worktree"`), both on `opencode-go/muse-ember-1.1#high`.

- **`swarm/io` @ `708346d`** (`bloodforge-read.blood`, `bloodforge-write.blood`, `main.blood`, `read.blood`): read entry no longer provides `PoolTasks` (read/check/hash never need tasks); write stub gates first and provides the pool only around `batch`, with `run_write_plain` for the rest; head/lines stream read drops the redundant `Fs.size` before the already-bounded 8 KiB guard. Evals 197/0/6; 60-case baseline-vs-new rc/stdout/stderr/file parity battery 0 diffs.
- **`swarm/query` @ `4952d41`** (`glob.blood`, `regex.blood`): deferred UTF-8 validation in `grep_one_file` for no-BOM files with an ASCII literal/required prefix (validate only hit files; miss raw bytes implies miss in both UTF-8 and Latin-1 tiers; invalid hit falls back to the Latin-1 text tier), `grep_text_tier` line iteration without `split_lines` allocations, move joins, and `rx_literal_template` drops `rx.prog.clone()`. Evals 197/0/6; 61-case parity battery byte-identical. Its short 3-rep grep A/B was load-inflated and flat (old 85.8 / new 87.1 ms) because `validate_utf8` is SIMD-cheap and hidden under parallel grep; the work reduction was kept and judged by the canonical serialized bench.
- Rejected: glob dedup clone removal (Blood's `for` borrows, clone required); elide_line clone removal (out of lane scope / near-zero); regex_replace streaming/temp redesign (parity risk; see remaining gaps).

Integrated as `d99dea4` (io merge) and `eb36619` (query merge). Rebuilt + smoke per-tool ok; evals 197/0/6.

### Historical post-integration honest bench (4 x 15 reps, serialized, quiet-ish host)

Runs 1, 2 and 4 swept all 8 vs Rust/Go/Python; run 3 flipped only `regex_replace` to Go under a host load wave. Historical generated output at the round-7 commit = run 4 (all 8 Blood winners; errors 0; parity all True every run); superseded by the round-6 completion run in [`BENCHMARKS.md`](reports/BENCHMARKS.md), [`benchmarks.json`](reports/benchmarks.json) and [BLOOD-BENCH.md](BLOOD-BENCH.md):

| Op | Rust | Go | Blood | Python | Winner |
|---|---:|---:|---:|---:|---|
| startup_help | 10.385 | 14.155 | 9.279 | 42.004 | blood |
| read_small | 10.298 | 13.539 | 9.051 | 40.897 | blood |
| read_large | 11.122 | 14.737 | 10.426 | 43.74 | blood |
| write_small | 14.212 | 17.718 | 12.69 | 48.951 | blood |
| write_large | 28.9 | 34.6 | 23.3 | 69.92 | blood |
| regex_search | 132.153 | 153.864 | 82.828 | 209.951 | blood |
| regex_replace | 149.788 | 102.798 | 95.105 | 142.357 | blood |
| glob_tree | 11.189 | 17.132 | 10.135 | 63.586 | blood |

`regex_replace` is bimodal for every engine because both sides read 12 MB + stage/fsync/rename; run 3 medians were Blood 95.560 vs Go 58.853 while Blood's minimum was still lower (31.344 vs 43.219). Runs 1/2/4 Blood medians: run 1 33.018 vs Go 45.467; run 2 81.374 vs Go 143.975; run 4 95.105 vs Go 102.798. Every other category was won in all four runs. Full spread, hashes and raw runs are in `reports/benchmarks.json`; human summary in `docs/BLOOD-BENCH.md`.

Remaining gaps: `regex_replace` load sensitivity (output buffer copy + std durable write; streaming/temp rewrite deferred for parity); spawn floor now Blood-minus-Rust ~1.1 ms from patch 0002; small-op margins 0.6-1.5 ms; unified `blood-forge.exe` still constructs the pool for `run_tool("all")`; `regex_search` per-file allocations. Fresh-dest staging keeps `Clock.now()+attempt` seed (non-CSPRNG, mitigated by per-target lock + CreateNew + retry) rather than paying bcrypt on the fast path.
