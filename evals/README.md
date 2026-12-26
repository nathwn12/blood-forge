# forgers evals

A self-contained, deterministic test ground for the four forger engines
(**Rust** editrs.exe, **Python** edit.py, **Go** editgo.exe, **Blood**
editblood.exe), organised by ability: **read / write / regex / glob**
(plus a cross-cutting suite: check, hash, serve, flag rules, one
concurrency smoke). Clone the repo, build the engines you want, run.

**Ground truth is [../SPEC.md](../SPEC.md), not the engines.** Every case
traces to a SPEC rule. Expected values are computed independently in plain
Python (string ops, hashlib, json) or taken from the frozen fixture
manifest — never from an engine's own output at author time. So a case
failure means "engine disagrees with SPEC (or harness bug)", never
"engine disagrees with itself".

> **Golden-master debt: none.** No engine output is frozen as expected.
> The only checked-in expected data is manifest.json: sha256 + byte count
> per *input fixture* (content is handwritten/seeded in gen_fixtures.py),
> which verifies fixture generation, not engine behaviour. The per-engine
> regex expectations (backreferences, lookahead, atomic groups) and Blood
> --help rc2 come straight from SPEC.md's documented engine limits, not
> from freezing a build's output.

## Build the engines

From the repo root (forgers/):

| Engine | Build | Binary the evals look for |
| --- | --- | --- |
| Rust (default) | `cd rust && cargo build --release --target x86_64-pc-windows-gnu` | `rust/target/x86_64-pc-windows-gnu/release/editrs.exe` |
| Python (fallback) | *no build step (stdlib only)* | `python/edit.py` (run via sys.executable) |
| Go | `cd go && go build -o editgo.exe .` (Go 1.27+; put go.exe on PATH) | `go/editgo.exe` |
| Blood | `scripts/build-blood.ps1`, or `blood build editblood.main -o editblood.exe --release --opt 3 --lto thin` | `blood/editblood.exe` |

Engines you have not built are reported as MISSING with the build command
above and **skipped, not failed**. Only if *no* engine is available does the
runner exit nonzero (2).

## Generate fixtures

    cd evals
    python gen_fixtures.py            # tree -> %TEMP%\forgers-evals-fixtures, refreshes manifest.json
    python gen_fixtures.py --check    # verify a tree matches manifest.json (exit 1 on drift)
    python gen_fixtures.py --no-huge  # skip text/huge.txt (200,001 lines); manifest NOT refreshed

The generator is seeded (SEED = 20261227) and idempotent: run it twice and
manifest.json is byte-identical. Fixture bulk is **never committed** — only
manifest.json (hashes + sizes, ~41 files) is checked in. The default
target is %TEMP%\forgers-evals-fixtures, outside the repo; pass --out DIR
to put it elsewhere. run_evals.py / bench_evals.py auto-generate into
--fixtures (default: the same temp dir) if the tree is missing.

Coverage includes: LF & CRLF, no-trailing-newline, empty, 1-line, UTF-8 BOM,
UTF-16LE/BE BOM, Latin-1, binary (NUL in first 8KB, and NUL only *after* 8KB),
>200-char lines (elision boundary at exactly 200/201), valid/invalid JSON,
JSONC (comments + trailing commas), TOML, .env, a glob tree (hidden files,
.git, **, classes, case variants, spaces/unicode names), regex-rich text,
a 5,000-line medium.txt, and the 200,001-line huge.txt.

## Run the evals

    python run_evals.py                                # all engines x all abilities
    python run_evals.py --engine rust                  # one engine (comma list works: --engine rust,go)
    python run_evals.py --ability regex                # one ability: read|write|regex|glob|cross
    python run_evals.py --engine go --ability write --quick
    python run_evals.py --list                         # list all distinct cases
    python run_evals.py --json report.json --keep-work # machine report; keep scratch dirs

Exit code is nonzero **iff** there are failures (fail or unexpected
xpass). --quick skips the heavy cases (the 200k-line reads/grep, marked
[heavy] in --list); it also avoids generating huge.txt when nothing
heavy is selected.

Each case runs against a **copy** of the fixtures in a scratch dir
(%TEMP%\forgers-evals-work-<pid>\, deleted afterwards unless --keep-work);
originals are never mutated. Every assertion checks the exit code, the
stdout shape, and the resulting file bytes.

Output ends with a per-engine x per-ability table (Np Nf Nx Ns =
pass/fail/xfail/skip) and totals, followed by failure details. Status marks
as cases run: . pass, F fail, x expected-failure, X unexpected-pass,
s skip (e.g. symlinks unavailable on the host).

--json writes {elapsed_s, missing_engines, summary, results[]} where each
result carries engine, ability, case, status, detail, duration and any xfail
reason. Write it to scratch or a path you choose — run artifacts are not
committed.

## Bench

    python bench_evals.py                # small/medium(/large) per ability, median ms
    python bench_evals.py --quick        # 3 rounds, no large (200k-line) cases
    python bench_evals.py --json bench.json

Correctness is the evals' job; the bench only times. Protocol (following
results/hailmary/bench.py): fixtures are **warm-read before timing** —
read and discarded — because on this host a freshly written file costs
~170 ms per 1.9 MB on first read (OS filter scan), identical for every
engine. Without warming you would measure the filter, not the wrappers.
Mutating cases get a fresh copy per round; the copy itself is not timed.

## Reading a failure

- FAIL engine ability/case: ... — details show got-vs-want (truncated).
  Decide: harness bug (fix the case), or engine bug vs SPEC. If the engine
  clearly violates SPEC, mark the case xfail for that engine (below)
  rather than weakening the expectation to match the wrong output.
- XFAIL — a known, SPEC-cited engine divergence. Counted separately; the
  suite still exits 0. If an xfail starts passing, it reports XPASS
  and fails the run so the marker gets removed.
- SKIP — environment limitation (e.g. symlink creation not permitted).

Current xfails (each cites SPEC in its reason in run_evals.py):

- write/jsonset_bad_type_rc2_unchanged — **rust**: accepts --type=bogus
  (SPEC Commands 2 restricts --type to auto|str|int|bool|float).
- write/envset_existing_preserves_export_and_comment — **rust**: drops the
  trailing # keepme comment (SPEC 2b/v4 require comment preservation).
- write/tomlset_missing_file_refused, write/envset_missing_file_refused —
  **rust**: creates the missing file rc0 (SPEC Commands 2b: existing file
  required; python/go/blood refuse rc2).
- write/batch_no_backup_no_fsync_flags — **python, blood**: batch writes
  .pre-edit.bak despite CLI --no-backup (SPEC v6.2).

Per-engine expectations that are *not* xfails (SPEC-documented limits):
pattern backreferences (python only), lookahead (python+rust), atomic
groups (python only), Blood --help exits 2.

## Add a case

1. Pick the ability (read, write, regex, glob, cross) and a stable
   snake_case name; add the SPEC rule it traces to as a comment.
2. Register it with the @case(...) decorator in run_evals.py. Work only
   inside the case dir t.d (via t.write / t.copy_fx / t.copy_tree);
   assert with t.expect_rc, t.expect_bytes, t.expect_read, or plain
   check(...) against values you computed in Python.
3. Compute expectations independently — e.g. build the expected bytes with
   string/list ops, parse JSON back, recompute the sha256. Do not paste an
   engine's output in as the expectation.
4. Mark 200k-line cases heavy=True so --quick can skip them.
5. If an engine violates SPEC on your new case, add
   xfail={"engine": "SPEC section ...: what it does instead"} — do not bend
   the expectation.
6. New *fixture content* goes in gen_fixtures.py (seeded/deterministic),
   then regenerate manifest.json and commit it with the change.

## Files

| File | Purpose |
| --- | --- |
| gen_fixtures.py | Deterministic fixture generator + --check verifier |
| manifest.json | Frozen sha256 + byte count per fixture (checked in) |
| run_evals.py | Case runner: discovery, per-ability suites, report |
| bench_evals.py | Median-ms speed bench over the same fixtures |
| README.md | This file |