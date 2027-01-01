# Blood research for blood-forge

Date: 2027-01-01. Host toolchain: `blood 0.0.30 (#29ac5249, store vintage #0a10e4f8)` at `%LOCALAPPDATA%\Programs\Blood\bin\blood.exe` (previous blood-forge builds used 0.0.25; see the breaking-change note below). Upstream: https://github.com/anomalyco/blood (default branch `dev`; pre-alpha, no backward compatibility before 1.0).

> **Status note (round 7, 2027-01-01) — supersedes the open questions below.**
> Installed release toolchain: `blood 0.0.30 (#29ac5249, store vintage
> #0a10e4f8)` (the host toolchain above). Canonical bench toolchain:
> patched dev `blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` —
> upstream `anomalyco/blood` @ `39173b2f` + patch 0001 (static CRT) +
> patch 0002 (minimal Windows entry), built by
> `toolchain/build-toolchain.ps1` and used via
> `scripts/build-blood-dev.ps1`. `scripts/build-blood.ps1` still builds
> the same forge source with the released 0.0.30 (dynamic CRT, slower
> spawn floor) and is the documented stock build. Rounds 1-7 in
> [BLOOD-OPTIMIZATION.md](BLOOD-OPTIMIZATION.md) supersede the open
> questions recorded at the end of this file; the findings below are
> the pre-round-7 research snapshot.

## Decisive sources

- Upstream repo + README: https://github.com/anomalyco/blood — "A stupidly fast language for building anything", native + Wasm, incremental checks, property-based testing, structured concurrency.
- In-compiler guides (authoritative for the installed toolchain, used here): `blood guide overview|std|perf|bytes|packages|traps|concurrency`.
- Guide sources in upstream: https://github.com/anomalyco/blood/blob/dev/docs/guide/perf.md , .../bytes.md , .../packages.md , .../traps.md , .../concurrency.md

## Build / package facts that shape blood-forge

- `blood build ENTRY -o OUT --release --opt 3 --lto thin` is the release recipe already used by `scripts/build-blood.ps1`; `--pgo generate/use=...` exists for later tuning. `BLOOD_CPU=native|generic|<name>` picks the target CPU (default x86-64-v3/AVX2 on x86-64).
- One `package.blood` per package; namespaces are identifiers, so the product name `blood-forge` maps to the namespace/package identifier `bloodforge` (a hyphen is not a valid identifier segment; packages guide: name segments start with a letter/`_`). Executable filenames keep the hyphenated product name.
- A member whose name is a dot-prefix of the root entry may `provide { std.sys.Host }`; the existing layout (one package, sub-namespace entries `bloodforge.<tool>.main`) already satisfies this and is kept.
- No deps needed: Blood ships first-party packages (`blood pkg search regex` -> `regex [pure]`; `walk [Env, Fs, ffi]` walks dirs honouring `.gitignore`). blood-forge deliberately keeps its hand-written regex/glob engines (zero dependencies, frozen refusal semantics per SPEC) and records the first-party `regex`/`walk` packages as an evaluated alternative, not an adoption: swapping engines would change refusal behaviour (backreferences, lookahead) that SPEC freezes.

## Stdlib APIs blood-forge uses (blood guide std)

- Text/bytes: `str` is UTF-8 (24-byte, <=23 inline); `[u8]` byte slices via `let b: [u8] = s`; `std.bytes.find_byte/find` scan without allocation; `std.bytes.Bytes` (`push_byte/push_bytes/push_str/push_u64`, `view_of()`, `into_vec()` zero-copy) for hot output — already the pattern in `blood/common.blood` (`sha_hex` via `std.enc.hex_32(std.crypto.sha256(b))`, `std.bytes.validate_utf8`).
- `std.sys.Fs`: `read/read_text/write/write_text/list/exists/make_dir_all`, `open` + `read_at` (used by the streaming binary guard in `blood/read.blood`). `Fs.read_text` fails `Malformed` on non-UTF-8, so encoding tiers (UTF-16/Latin-1/binary) must keep the raw `Vec<u8>` path, as today.
- CLI: `std.sys.Env.arg(i) -> Option<str>` (the `all_args()` loop in `blood/main.blood`); `std.sys.Stdio.eprintln/write_out`; exit codes are the `u8` returned from `main` (0/1/2 per SPEC; traps exit 101).
- Concurrency: `provide { std.tasks.PoolTasks }` in entry mains; `std.tasks.par_map_dynamic/par_for_chunks_mut` exist for later corpus-wide grep/glob parallelism (needs/shareable services apply — see guides). Batch already uses the pool.

## Performance guidance applied / recorded (blood guide perf)

- Measure interleaved, same machine: the honest bench (`evals/bench/run_honest_bench.py`) already does rep-major round-robin with warm reads and fresh copies for mutating ops.
- Avoid hidden clones: borrow via `v[i]`/`get_view`, `let b: [u8] = s` once instead of repeated `s.byte(i)`, `Bytes.push_bytes(d[a..b])` not byte-by-byte, `clear()/truncate(0)` buffer reuse, `Vec.with_capacity`. Known remaining hot spots (measured, see docs/BLOOD-BENCH.md): `write_large` and `regex_replace`.
- `blood profile ENTRY --lines|--alloc|--fn SUBSTR --asm`, `blood bench` (`bench_*` fns), `@budget(...)`, `@overflow(wrap)`, `--opt 3`, `--lto thin`, PGO — available for the optimization pass; not yet applied beyond the existing release flags.
- Overflow checks stay on in release; compare rivals with `rustc -O -C overflow-checks=yes` for parity of semantics.

## Breaking change hit on 0.0.25 -> 0.0.30 (fixed)

`blood/module check` now rejects `.to_owned()` on a `bool` view (`dot_call: no method .to_owned on bool`, hint: views of Copy scalars are already the value). Fixed in `blood/main.blood` `map_has_bool` (`v.to_owned()` -> `v`); `map_get_str` keeps `v.to_owned()` (valid for `view str`). Full rebuild + 197-case Blood suite pass afterwards (docs/BLOOD-BENCH.md). Pin behaviour: `package.blood` has no `toolchain:` pin; upstream warns pre-1.0 Blood changes frequently — recommend adding a pin once a release is cut.

## Traps relevant to this codebase (blood guide traps)

- `utf8_boundary`: `s[a..b]` on `str` traps mid-character — the encoding-tier code slices bytes (`[u8]`), not `str`, keep it that way.
- `bounds_check` on `v[i]`; `Vec.get` clones/`fails NotFound` — prefer views in hot loops.
- No imports: full `std.*` paths everywhere (already the house style).
- Unseeded `Map`/`Set` hash-DoS note: `std.SecureMap` for untrusted keys (future hardening, not a current input surface).

## Open questions recorded, not guessed

- First-party `pkg/regex` semantics vs SPEC refusal table: unmeasured; do not swap without a differential run.
- `blood profile` numbers for `write_large`/`regex_replace` hot functions: next optimization step (see BLOOD-BENCH.md gaps).
