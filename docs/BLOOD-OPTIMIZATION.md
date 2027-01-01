# Blood optimization log — 2027-01-01 pass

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
