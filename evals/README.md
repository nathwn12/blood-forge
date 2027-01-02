# blood-forge evals

A self-contained, deterministic test ground for the Blood product and its three baseline engines, organised by ability: **read / write / regex / glob** (plus a cross-cutting suite: check, hash, retired serve). Engines are per-ability tools - Blood (product) `blood-forge-{read,write,regex,glob}.exe` (plus the unified `blood-forge.exe`, which accepts every command), Rust (baseline) `editrs-{read,write,regex,glob}.exe`, Go (baseline) `edit-{read,write,regex,glob}.exe`, Python (baseline) `edit-{read,write,regex,glob}.py`. Clone the repo, build the engines you want, run.

**Ground truth is [../SPEC.md](../SPEC.md), not the engines.** Every case traces to a SPEC rule. Expected values are computed independently in plain Python (string ops, hashlib, json) or taken from the frozen fixture manifest — never from an engine's own output at author time. So a case failure means "engine disagrees with SPEC (or harness bug)", never "engine disagrees with itself".

> **Golden-master debt: none.** No engine output is frozen as expected. The only checked-in expected data is manifest.json: sha256 + byte count per *input fixture* (content is handwritten/seeded in gen_fixtures.py), which verifies fixture generation, not engine behaviour. The differential oracle (`oracle.py`) likewise computes expectations from SPEC and never calls an engine. The per-engine regex expectations (backreferences, lookahead, atomic groups) come straight from SPEC.md's documented engine limits, not from freezing a build's output.

## Build the engines

From the repo root:

| Engine | Build | Binaries the evals look for |
| --- | --- | --- |
| Blood (product, default) | `scripts/build-blood.ps1` (builds the unified `blood/dist/blood-forge.exe` and the per-ability tools into `blood/dist/`, refuses tracked paths) | `blood/dist/blood-forge-{read,write,regex,glob}.exe` (per-ability) and `blood/dist/blood-forge.exe` (unified) |
| Rust (baseline) | `cargo build --release --target x86_64-pc-windows-gnu --manifest-path rust/Cargo.toml`, then stage `rust/target/x86_64-pc-windows-gnu/release/editrs-*.exe` into `rust/dist/` | `rust/dist/editrs-{read,write,regex,glob}.exe` |
| Python (baseline) | *no build step (stdlib only)* | `python/edit-{read,write,regex,glob}.py` (run via sys.executable) |
| Go (baseline) | `cd go; go build -o dist/edit-read.exe ./cmd/edit-read && go build -o dist/edit-write.exe ./cmd/edit-write && go build -o dist/edit-regex.exe ./cmd/edit-regex && go build -o dist/edit-glob.exe ./cmd/edit-glob` (Go 1.27+; put go.exe on PATH) | `go/dist/edit-{read,write,regex,glob}.exe` |

Engines you have not built are reported as MISSING with the build command above and **skipped, not failed**. Only if *no* engine is available does a runner exit nonzero.

## Generate fixtures

    cd evals
    python gen_fixtures.py            # tree -> %TEMP%\forgers-evals-fixtures, refreshes manifest.json
    python gen_fixtures.py --out DIR       # tree -> DIR instead of the %TEMP% default
    python gen_fixtures.py --manifest PATH # write/read the manifest at PATH (default: evals/manifest.json); --check loads it too
    python gen_fixtures.py --check    # verify a tree matches manifest.json (exit 1 on drift)
    python gen_fixtures.py --no-huge  # skip text/huge.txt (200,001 lines); manifest NOT refreshed

The generator is seeded (SEED = 20261227) and idempotent: run it twice and manifest.json is byte-identical. Fixture bulk is **never committed** — only manifest.json (hashes + sizes) is checked in. The default target is %TEMP%\forgers-evals-fixtures, outside the repo; pass --out DIR to put it elsewhere. The runners auto-generate into their fixtures dir if the tree is missing.

Coverage includes: LF & CRLF, no-trailing-newline, empty, 1-line, UTF-8 BOM, UTF-16LE/BE BOM, Latin-1, binary (NUL in first 8KB, and NUL only *after* 8KB), >200-char lines (elision boundary at exactly 200/201), valid/invalid JSON, JSONC (comments + trailing commas), TOML, .env, a glob tree (hidden files, .git, **, classes, case variants, spaces/unicode names), regex-rich text, a 5,000-line medium.txt, and the 200,001-line huge.txt.
## Run the shared suite (per-home runners)

One shared CASES list lives in `run_evals.py`; each home has a thin runner that executes it against that engine's per-ability tools:

    python evals/rust/run_rust_evals.py
    python evals/go/run_go_evals.py
    python evals/python/run_python_evals.py
    python evals/blood/run_blood_evals.py

The shared runner (`python run_evals.py`, from evals/) also accepts: `--engine rust` (comma list works: `--engine rust,go`), `--ability read|write|regex|glob|cross`, `--list` (list cases and exit), `--json report.json`, `--keep-work`, `--work DIR`, `--fixtures DIR`.

**`--quick` semantics (shared suite):** skips the heavy cases (the 200k-line reads/grep, marked heavy in `--list`); it also avoids generating huge.txt when nothing heavy is selected. Exit code is nonzero **iff** there are failures (fail or unexpected xpass).

Each case runs against a **copy** of the fixtures in a scratch dir (%TEMP%\forgers-evals-work-<pid>\, deleted afterwards unless --keep-work); originals are never mutated. Every assertion checks the exit code, the stdout shape, and the resulting file bytes. Output ends with per-engine × per-ability totals (pass/fail/xfail/skip) and failure details.

Current counts are generated, not hand-kept here: see [parity-matrix.md](parity-matrix.md). The 6 skips per engine are the retired `serve_*` cases (SPEC section 8). There are currently no xfails: the former SPEC-cited xfails (rust jsonset/tomlset/envset fixes, python+blood batch `--no-backup`/`--no-fsync`) were fixed and their markers removed; regenerate the counts with `python evals/run_differential.py --parity`.

## Differential runner (seeded, oracle-checked)

    python evals/run_differential.py                       # full: 240 seeded ops per engine
    python evals/run_differential.py --quick               # 60 ops instead of 240 (all abilities still present)
    python evals/run_differential.py --seed 20261229       # default seed, printed every run
    python evals/run_differential.py --engines rust,go     # subset; missing engines skipped and quoted
    python evals/run_differential.py --parity              # regenerate parity-matrix.md (below)

How it works: `oracle.py` generates one seeded op sequence against an in-Python model of the SPEC contract (plain hashlib/json/re/string ops — **the oracle never calls an engine**, so expectations cannot leak engine behaviour). The same sequence is replayed through each engine's tools; after every op the full tree digest (relpath -> sha256), the exit code, and (for read-only ops) the exact normalized stdout must match the oracle. Any mismatch is a divergence and fails the run. Op kinds cover write/append/replace (incl. count-fail, hash-guard, CRLF variants), regex, json-set, toml-set, env-set, delete, rename, batch, read windows, grep, glob, hash, check.

Tracked records: [parity-matrix.md](parity-matrix.md), `evals/manifest.json`, [../docs/reports/BENCHMARKS.md](../docs/reports/BENCHMARKS.md) and [../docs/BLOOD-BENCH.md](../docs/BLOOD-BENCH.md). Regenerate the matrix with `python evals/run_differential.py --parity`; this README does not copy result numbers.

## Adversarial runner (damaged corpus, guards, links, concurrency)

    python evals/run_adversarial.py                        # all sections × all engines
    python evals/run_adversarial.py --quick                # rust+python only (all sections still run)
    python evals/run_adversarial.py --engines rust         # explicit engine subset
    python evals/run_adversarial.py --section guards       # damaged|guards|links|concurrency

Case groups (per engine):

- **damaged** — truncated UTF-16, UTF-8/UTF-16 BOM-only, NUL at 8191/8192/8193, Latin-1 and invalid-UTF-8 mixes, early-NUL binary, unclosed/trailing-comma JSON and JSONC, array-root JSON, malformed TOML/env, env newline value, no-trailing-newline diff shapes, UTF-16 BOM round-trip. Each case passes with correct bytes or refuses cleanly; every refusal asserts sha256 before == after.
- **guards** — count exact/`>=` mismatch rc2, hash mismatch rc2, hash-prefix-ok control, binary grep skip, rename onto existing rc2 (both files untouched), batch atomicity (mixed valid+invalid batch writes nothing on either side), batch paths verbatim (SPEC defines no batch confinement; paths are used as given).
- **links** — symlink target edited with link preserved, backup beside target (not beside link), dangling symlink refused, hardlink in-place write (nlink and inode preserved).
- **concurrency** — parallel disjoint edits all land with exact bytes; same-file disjoint pair serializes (both rc0, both applied); stale `--hash` after a landed edit fails rc2 with the landed bytes unchanged.

Tracked records: [parity-matrix.md](parity-matrix.md) and [../docs/reports/BENCHMARKS.md](../docs/reports/BENCHMARKS.md); regenerate with `python evals/run_differential.py --parity` and `python evals/run_adversarial.py --quick`.
## Parity matrix (generated — do not hand-edit)

    python evals/run_differential.py --parity

Runs the four per-home suites against the single shared CASES list and writes [parity-matrix.md](parity-matrix.md): one table, engine × ability, pass/fail/xfail/skip per cell. Counts in the matrix and this README are pointers to that generated file; regenerate it whenever the shared suite changes.

## Bench

    python evals/bench/run_honest_bench.py --reps 15            # canonical honest bench; writes docs/reports/BENCHMARKS.md/.json/.csv
    python evals/bench_all.py                                   # legacy per-home bench + bench/results.json
    python evals/bench/run_bench.py --render-only               # regenerate bench/summary.md from existing bench/results.json
    python bench_evals.py                                       # legacy shared-fixture bench (median ms)
    python bench_evals.py --quick                               # 3 rounds, no large (200k-line) cases
    python evals/rust/bench_rust.py --json evals/rust/bench-rust.json   # per-home benches (go/python/blood likewise)

**`--quick` semantics (bench):** `bench_all.py --quick` cuts to 3 rounds with the small corpus/hash/huge workloads everywhere (the full run described in results.json used the default 5 rounds and `quick=false`); the legacy `bench_evals.py --quick` likewise cuts rounds and drops large cases. `--render-only` runs no timing at all: it re-renders `bench/summary.md` from the checked-in `bench/results.json` (byte-identical when nothing changed).

Results locations: raw JSON in `bench/results.json`; generated Markdown tables (main table, cold spawn, honest losses) in `bench/summary.md` — medians are copied from the JSON mechanically by the renderer, never hand-typed into docs; per-home JSONs in `evals/<home>/bench-<home>.json`. Tracked records: [../docs/reports/BENCHMARKS.md](../docs/reports/BENCHMARKS.md), [../docs/reports/benchmarks.json](../docs/reports/benchmarks.json) and [../docs/BLOOD-BENCH.md](../docs/BLOOD-BENCH.md); regenerate with `python evals/bench/run_honest_bench.py --reps 15` (canonical timing runs are maintainer-only - see `docs/BLOOD-BENCH.md`).

Protocol: fixtures are **warm-read before timing** — read and discarded — because on this host a freshly written file costs ~170 ms per 1.9 MB on first read (OS filter scan), identical for every engine. Without warming you would measure the filter, not the wrappers. Workloads run strictly sequentially (one contender at a time) so no bench fights another for CPU; mutating cases get a fresh copy per round, untimed. External baselines (PowerShell cmdlets, Python stdlib snippets) run the same fixtures under the same protocol, and cold spawn is measured separately, never mixed into workload medians.

## Reading a failure

- FAIL engine ability/case: ... — details show got-vs-want (truncated). Decide: harness bug (fix the case), or engine bug vs SPEC. If the engine clearly violates SPEC, mark the case xfail for that engine (below) rather than weakening the expectation to match the wrong output.
- XFAIL — a known, SPEC-cited engine divergence. Counted separately; the suite still exits 0. If an xfail starts passing, it reports XPASS and fails the run so the marker gets removed.
- SKIP — environment limitation (e.g. symlink creation not permitted).

Per-engine expectations that are *not* xfails (SPEC-documented limits): pattern backreferences (python only), lookahead (python+rust), atomic groups (python only). Full matrix in [parity-matrix.md](parity-matrix.md) and SPEC.md engine-limits lines.

## Add a case

1. Pick the ability (read, write, regex, glob, cross) and a stable snake_case name; add the SPEC rule it traces to as a comment.
2. Register it with the @case(...) decorator in run_evals.py. Work only inside the case dir t.d (via t.write / t.copy_fx / t.copy_tree); assert with t.expect_rc, t.expect_bytes, t.expect_read, or plain check(...) against values you computed in Python.
3. Compute expectations independently — e.g. build the expected bytes with string/list ops, parse JSON back, recompute the sha256. Do not paste an engine's output in as the expectation.
4. Mark 200k-line cases heavy=True so --quick can skip them.
5. If an engine violates SPEC on your new case, add xfail={"engine": "SPEC section ...: what it does instead"} — do not bend the expectation. Then regenerate parity-matrix.md (`python evals/run_differential.py --parity`).
6. New *fixture content* goes in gen_fixtures.py (seeded/deterministic), then regenerate manifest.json and commit it with the change.

## Files

| File | Purpose |
| --- | --- |
| gen_fixtures.py | Deterministic fixture generator + --check verifier + --manifest override |
| manifest.json | Frozen sha256 + byte count per fixture (checked in) |
| run_evals.py | Shared CASES list + runner (engines/abilities/flags) |
| oracle.py | Independent SPEC oracle for the differential runner (never calls engines) |
| run_differential.py | Seeded differential replay + --parity matrix generation |
| run_adversarial.py | Damaged corpus, guards, links, concurrency |
| parity-matrix.md | Generated engine × ability counts (do not hand-edit) |
| bench/run_honest_bench.py | Canonical honest bench entry point (writes docs/reports/BENCHMARKS.md/.json/.csv) |
| bench_all.py | Legacy per-home bench entry point (bench/results.json + per-home JSONs) |
| bench/run_bench.py | Bench core + summary.md renderer (--render-only) |
| bench/results.json / bench/summary.md | Generated bench results (do not hand-edit summary) |
| bench_evals.py | Legacy shared-fixture median-ms bench |
| rust/ go/ python/ blood/ | Per-home runners (run_<home>_evals.py) and benches (bench_<home>.py) |
| README.md | This file |