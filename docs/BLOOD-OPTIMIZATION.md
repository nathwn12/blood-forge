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