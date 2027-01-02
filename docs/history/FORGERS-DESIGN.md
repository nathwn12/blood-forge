# FORGERS-DESIGN — SUPERSEDED (history)

> Superseded 2027-01-01 by the blood-forge rebrand: Blood is the product, Rust/Go/Python are baselines. See [BLOOD-FORGE-DESIGN.md](../BLOOD-FORGE-DESIGN.md). Kept for history; do not implement from this file. Everything below is as of 2026-12-30: engine defaults ("Rust (default)"), `editblood-*` names, "16 tools" counts, selection tie-breaks and benchmark numbers in this file are superseded — for current state see [README.md](../../README.md), [SPEC.md](../../SPEC.md), [AGENT-GUIDE.md](../AGENT-GUIDE.md) and [BLOOD-BENCH.md](../BLOOD-BENCH.md) (round 7, 2027-01-01: Blood wins all 8 ops, 197 pass / 0 fail / 6 skip).

## Original title: four-language parity design and build spec

Status: synthesis design, 2026-12-30. Normative contract remains `SPEC.md`;
this file plans repair, parity proof, benchmarks, selection, and shipping.
Where this file and `SPEC.md` disagree, `SPEC.md` wins and this file is a bug.

## 0. Resolution rule: grounded reality vs blind plan

Two inputs were reconciled. Reality wins on facts. The blind plan wins on
rigor only where it does not contradict frozen facts.

| Topic | Blind plan proposed | Grounded reality (verified) | Decision |
|---|---|---|---|
| Shape | One binary `forgers`, 5 subcommands | Four per-ability tools x4 engines = 16 tools; monolith retired (`SPEC.md` §8) | Keep per-ability tools. No monolith revival |
| Names | Uniform `forgers` | Rust `editrs-*`, Go `edit-*`, Blood `editblood-*`, Python `edit-*.py` | Keep naming law (§2) |
| Payload | stdin only | `--text` / `--from` only; positional payload refuses rc2 | Keep SPEC payload law; add `--from` guidance for non-ASCII (§3) |
| JSON envelope | `--json` everywhere, `data_b64` | No such envelope; plain text output, `hash`/`check` formats frozen | Do not invent envelope in v1. Any envelope is a SPEC change first |
| Exit codes | 0,2,3,4,5,6 | 0 ok/help, 1 no-match/check-bad, 2 everything else | Keep 0/1/2. Tactician 3-6 rejected (would break 197-case suite) |
| Language pick | `--lang` / `FORGERS_LANG` | Named binary / `--engine` / `FORGERS_ENGINE` not in frozen CLI | Preference = explicit named engine/binary. Env name must be SPEC'd before any engine honours it |
| Blood | Unknown, gate D0 | Blood 0.0.25 (`#02fef4fd`) at `%LOCALAPPDATA%\Programs\Blood\bin\blood.exe`; lane built and passing | D0 closed by probe. Blood is a real lane, not unavailable |
| Platform | Unstated | Windows-first host NECESSE; builds target `x86_64-pc-windows-gnu` | Windows is the proven platform. Other OS = new bench/platform gate, never assumed |
| Benchmark | Sealed fixtures, raw JSONL, hash-pinned, independent re-run, startup separate | Existing `evals/bench/` protocol (5 rounds, median, errors=0, cold separate, honest baselines) | Keep existing protocol; adopt tactician anti-gaming additions (§6) |
| Selection | Preference > per-op winner > tie-break | Same order already implied by SPEC default (Rust) | Formalise in §7; capability outranks speed |
| Build order | Python ref first, then Go, Rust, Blood scratch | All four exist and pass parity | No rebuild-from-scratch order. Order is repair order (§11) |
| Comment ban | Grep/lint gate, delete don't exempt | Mandate: banned 99%, exceptions only legal headers, tool directives, non-obvious safety invariants | Adopt as ship gate (§10, R6) |

Rejected blind items are listed here so no builder reintroduces them silently.
Adopted blind rigor: gated phases with kill/pause, sealed hashed fixtures
before timing, raw data published, binary hashes recorded, independent
10% re-run, per-op (never aggregate-only) winners, stale-table labelling,
failure tripwires before promises.

## 1. Repo root and layout

Canonical repo: this repository
(origin `https://github.com/nathwn12/forgers`, HEAD `dbbf889` at design time).
Harness copy: `C:\Users\nathan\.config\muse\_tools\forgers` — a generated
consumer, never a source of truth and never hand-patched (§9).

Toolchains verified on this host (2026-12-30 architect probe):
Python 3.15.3; Go 1.27.5 windows/amd64; Rust/cargo 1.101.0;
Blood 0.0.25 (`#02fef4fd`). All 16 dist tools existed and passed a read smoke.

```
forgers/
  SPEC.md            frozen contract (single source; change it before engines)
  README.md          map + quickstart + generated bench tables (never hand-edit numbers)
  FORGERS-DESIGN.md  this file (plan/repairs; not normative over SPEC.md)
  AGENTS.md          NEW — builder law inside repo (§8)
  SKILL.md           NEW — agent self-install/selection/usage (§8)
  BENCHMARKS.md      NEW — human entry to generated bench truth (§6)
  rust/    Cargo.toml (editrs pkg, 4 [[bin]], serde+serde_json only)
           src/{lib.rs gate+ToolSpec, common,read,write,regex,glob}.rs
           src/bin/*.rs thin mains; dist/ gitignored
  go/      go.mod (module editgo, stdlib only)
           cmd/edit-{read,write,regex,glob}/main.go
           internal/forger/{cli,common,read,write,regex,glob}.go; dist/ gitignored
  blood/   package.blood (editblood 0.1.0, no deps)
           edit-{ability}.blood entries; {main,common,read,write,regex,glob}.blood
           dist/ built ONLY via scripts/build-blood.ps1 (scratch staging)
  python/  edit-{ability}.py shims -> forgers_pkg.cli.main_for('<ability>')
           forgers_pkg/{cli,common,read,write,regex,glob}.py stdlib only, no build
  evals/   gen_fixtures.py + manifest.json (seed 20261227; bulk in %TEMP% only)
           run_evals.py shared CASES; oracle.py (SPEC-derived, calls no engine)
           run_differential.py, run_adversarial.py
           {rust,python,go,blood}/run_*_evals.py + bench_*.py
           bench/{run_bench.py,results.json,summary.md}; bench_all.py
           parity-matrix.md (generated; do not hand-edit)
  scripts/ install-to-tools.ps1, build-blood.ps1
           smoke-parity.py RETIRED monolith driver — do not revive
  adapters/{muse,codex,opencode}/ generated Python-core mirrors (hash-gated, R4)
  results/, factory/, .factory*/ historical evidence only — never quote as current
```

Hard rules: scratch only under `$env:TEMP`; fixtures bulk never committed
(manifest hash+size only); `dist/` never committed; historical runs never
quoted as current numbers.

## 2. Naming law and engine identity

| Engine | Tools | Invocation |
|---|---|---|
| Rust (default) | `editrs-{read,write,regex,glob}.exe` | `editrs-read read FILE` |
| Go | `edit-{read,write,regex,glob}.exe` | `edit-read read FILE` |
| Blood | `editblood-{read,write,regex,glob}.exe` | `editblood-read read FILE` |
| Python (fallback) | `edit-{read,write,regex,glob}.py` | `python edit-read.py read FILE` |

Per-ability gate: each tool owns only its commands. A foreign op fails rc2
on stderr as `{prog}: error: argument op: invalid choice: 'X' (choose from ...)`.
There is no `serve`/`exec`/`run` surface (retired; 6 `serve_*` cases SKIP).

## 3. Shared CLI contract (summary; SPEC.md is normative)

This section summarises the frozen contract so builders need not guess.
Text here must not drift from `SPEC.md`; on conflict, fix this file.

### 3.1 Read tool (`read`, `check`, `hash`)

```
<read-tool> read FILE [--head=N | --tail=N | --lines=A-B] [--full]
<read-tool> check FILE...
<read-tool> hash FILE...
```

- `read`: line ranges are 1-based inclusive. Lines over 200 chars elide to
  first 200 chars + `...[+N chars]`; `--full` disables elision.
- `check`: prints `bytes= bom= nl=CRLF|LF json=ok|INVALID|- sha256=<12>`.
- `hash`: prints `<sha256>  <path>` per file.

### 3.2 Write tool (`write`, `append`, `replace`, `set`/`json-set`, `toml-set`, `env-set`, `delete`, `rename`, `strip-bom`, `batch`)

```
<write-tool> write FILE --text S            (or --from FILE; positional payload refuses rc2)
<write-tool> append FILE --text S           (or --from FILE)
<write-tool> replace FILE OLD NEW [--count=SPEC] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]
<write-tool> set FILE KEY VALUE [--type=auto|str|int|bool|float] [--hash=PREFIX] [--no-backup]
<write-tool> toml-set FILE KEY VALUE [...]  env-set FILE KEY VALUE [...]
<write-tool> delete FILE [--no-backup]
<write-tool> rename OLD NEW                (creates parents; refuses onto existing rc2)
<write-tool> strip-bom FILE
<write-tool> batch [--dry-run] [--no-diff] [--full] [--no-backup] [--no-fsync] --ops FILE-or--
```

Examples:

```powershell
editrs-read read notes.txt --head=20
editrs-write write notes.txt --from payload.txt
editrs-write replace config.json '"debug":false' '"debug":true' --count=1 --dry-run
editrs-write set config.json server.port 8080 --type=int
```

- `set` is surgical dotted-path JSON editing. `toml-set`/`env-set` require an
  existing file; TOML `null` / `[[array]]` values and env values containing a
  newline refuse rc2.
- `delete` moves the target to `<file>.pre-edit.bak` unless `--no-backup`.
- `batch` reads a JSON ops document from `--ops FILE` or stdin (`-`):
  `{mode: sequential|parallel, dry_run: bool, ops: [replace|json-set|write|append|toml-set|env-set|delete|rename|regex]}`.
  Batch is all-or-nothing: every op (including regex compile) is validated in
  memory first; any failure writes nothing and names the op index. Stdout is a
  unified diff per changed file, `git apply`-clean for LF, CRLF, and
  no-trailing-newline files.

### 3.3 Regex tool (`grep`, `regex`)

```
<regex-tool> grep PATTERN FILE... [-i] [--max=N] [--glob=P]
<regex-tool> regex FILE PATTERN REPL [--count=SPEC] [--hash=PREFIX] [--dry-run] [--no-backup] [--no-fsync]
```

- `grep` prints `path:line:text`. Directories recurse in sorted order;
  `.git` is skipped; binary files are skipped. Default cap 200 matches
  (`--max=0` unlimited).
- `regex` takes FILE first (unlike `grep`). Replacement refs `\\1`-`\\9`,
  `\\g<name>`, and `\\\\` work in all engines.

### 3.4 Glob tool (`glob`)

```
<glob-tool> glob PATTERN... [--root=DIR]
```

Sorted, deduped, files only. `**` spans segments. Matching is
case-insensitive; `.git` is skipped. Relative patterns print root-relative
forward-slash paths; absolute patterns print absolute paths. No match:
rc1 with empty stdout, identical in all engines.

### 3.5 Global rules (all tools, all engines)

- Stdout is UTF-8 with no BOM (BOM stripped on read). Errors go only to
  stderr as `{prog}: error: ...`.
- Newlines are preserved per file; new files use LF. No silent translation.
- Encoding tiers: UTF-16LE/BE with BOM preserved; UTF-8 without BOM;
  Latin-1 byte-preserving (encoding a char above U+00FF errors); binary
  detected by NUL in the first 8KB — read and mutating ops refuse, `grep` skips.
- Writes are atomic (temp file in same directory + rename; hardlink targets
  edited in place when link count > 1; symlinks resolve to their target).
  A backup `<file>.pre-edit.bak` is written unless `--no-backup` / `backup:false`.
- Guards: `--count=N|>=N|any` (default exact 1) and `--hash=<prefix>`.
  Any guard failure exits rc2 and leaves the target byte-identical.
- Mutations take a per-target cross-process OS lock (path-sha256 sidecar
  under `%TEMP%\forgers-locks`; batch locks in sorted order).
- Flag law (v6.1): first standalone `--` ends flag parsing; fixed-arity
  commands consume unknown dash tokens as positional literals only while
  slots remain unfilled; strict tail flags refuse rc2 naming the flag;
  variadic commands (`grep`, `glob`, `hash`, `check`) need `--` for
  dash-leading values.
- Help law (target after R2): no-args rc2 with usage on stderr; top-level
  `--help` rc0; `<cmd> --help` rc0 in every engine. Help wording may differ
  by engine; exit codes and presence of prog/command name may not.

### 3.6 Exit codes (identical in all engines)

| Code | Meaning |
|---|---|
| 0 | Success, or help |
| 1 | `check` found bad (BOM / invalid JSON / unreadable), or `grep` no match, or `glob` no match |
| 2 | Everything else: usage, missing file, guard/hash mismatch, binary refusal, I/O error, unsupported regex construct |

Unsupported regex constructs fail rc2 naming the construct
(`unsupported regex construct: NAME`), leave the file untouched, and never
fall back to literal matching silently.

### 3.7 Regex capability carve-out (intentional asymmetry, not drift)

Parity means identical refusal semantics, not identical regex power.

| Construct | Python | Rust | Go (RE2) | Blood (RE2 subset) |
|---|---|---|---|---|
| Backreferences | yes | refuse rc2 | refuse rc2 | refuse rc2 |
| Lookahead | yes | yes | refuse rc2 | refuse rc2 |
| Atomic / possessive | yes (Python) | refuse rc2 | refuse rc2 | refuse rc2 |

Capability outranks speed in selection (§7). Parity tests must expect the
per-engine refusal; an expected refusal is a pass, never a divergence.

## 4. Per-language task list (file-disjoint)

Builders own only their directory. Cross-engine changes go through `SPEC.md`
first, then one packet per engine. Shared evals changes are owned by the
packet that needs them and must keep all four runners green.

### Packet P — Python reference lane (`python/` only)

- Keep stdlib-only shims + `forgers_pkg`; no build step, no new dependencies.
- Own: `python/edit-*.py`, `python/forgers_pkg/{cli,common,read,write,regex,glob}.py`.
- Tasks: R2 argparse sub-help already rc0 — verify `<cmd> --help` rc0 for every
  owned command; strip narrative comments/docstrings in touched files (R6);
  keep full-regex capability (backrefs + lookahead) as the capability ceiling.
- Gate: `python evals/python/run_python_evals.py` 197 pass; differential 0 divergences.

### Packet G — Go lane (`go/` only)

- Keep stdlib-only, no cgo; thin `cmd/edit-*/main.go` calling `forger.Run`.
- Own: `go/cmd/`, `go/internal/forger/`, `go/go.mod` (version bumps only).
- Tasks: R2 add per-subcommand `--help` grammar (today rc0 top-level only);
  R3 ensure `go build` x4 commands documented in SKILL.md; RE2 refusals named.
- Gate: `python evals/go/run_go_evals.py` 197 pass; help-matrix case green.

### Packet R — Rust lane (`rust/` only)

- Keep deps to `serde` + `serde_json`; release profile stays `lto=fat`, strip,
  `panic=abort`. Default engine per SPEC.
- Own: `rust/Cargo.toml`, `rust/src/`, `rust/src/bin/`.
- Tasks: R2 port per-subcommand help into canonical `rust/src/lib.rs`
  (harness-only fix `c698…` must not survive as a divergent copy); verify
  positional-payload refusal and flag law v6.1 unchanged by help work.
- Gate: `python evals/rust/run_rust_evals.py` 197 pass; canonical binary hash
  equals harness-installed hash after R3 sync.

### Packet B — Blood lane (`blood/` + `scripts/build-blood.ps1` only)

- Keep no-deps `package.blood`; dist built only via `scripts/build-blood.ps1`
  (scratch staging, refuses tracked paths).
- Own: `blood/*.blood` entries and modules, `scripts/build-blood.ps1`.
- Tasks: R2 `<cmd> --help` rc0 inside Blood 0.0.25 stdlib limits — probe first;
  if the stdlib cannot express it, record the exact limit in SPEC.md known-limits
  and keep the refusal honest (never fake help). R6 strip narrative comments.
- Gate: `python evals/blood/run_blood_evals.py` 197 pass; rebuild via script only.

### Packet E — Evals and benchmarks (`evals/` only, after A+B+C)

- Own: `evals/run_evals.py`, `oracle.py`, `run_differential.py`,
  `run_adversarial.py`, per-home runners, `evals/bench/`, `bench_all.py`.
- Tasks: add help-matrix and install-smoke cases (§5); regenerate
  `parity-matrix.md` and bench tables (§6); never hand-edit generated numbers.
- Gate: parity gate (§5) and bench gate (§6) both green on sealed hashes.

Dependency order: A (seal/hygiene, §11 R1+R5) -> B (R2 help, packets R/G/B/P)
and C (R3 install + docs, §8-§9) -> E (regen + proof, packet D). Evals packet
starts only after engines and installer stop moving.

## 5. Parity fixture plan

Existing ground is kept; two cases are added. Nothing is weakened.

- Shared cases: `evals/run_evals.py` CASES, 197 per engine
  (read 54, write 79, regex 39, glob 25, cross 6 skip), run by four per-home
  runners. Any engine below 197 pass blocks ship.
- Fixtures: `evals/gen_fixtures.py` seed 20261227 writes bulk files only under
  `%TEMP%\forgers-evals-fixtures`; only `manifest.json` (sha256 + size) is
  committed. Fixtures are sealed (hashed) before timing or gating.
- Oracle: `evals/oracle.py` computes expectations from SPEC in plain Python
  and never calls an engine. No golden-master debt.
- Differential: `evals/run_differential.py` seed 20261229, 240 ops/engine;
  after every op it compares tree digest + exit code + normalised stdout.
  Divergence count must be 0.
- Adversarial: `evals/run_adversarial.py` damaged/guards/links/concurrency,
  38 cases x4 engines.
- Add (a) help-matrix: every tool x engine — no-args rc2 + usage on stderr,
  top `--help` rc0, `<cmd> --help` rc0, foreign-op rc2 naming its own set.
  Assert rc + prog/command presence, not byte-identical help text.
- Add (b) install-smoke: after harness install, all 16 tools exist in the
  target and each passes a read/write/regex/glob round-trip from a foreign
  working directory under `%TEMP%`.
- Adversarial fixture duties adopted from the blind plan: empty file, no
  trailing newline, CRLF, invalid UTF-8 / binary NUL, >200-char lines,
  Unicode/emoji, names with spaces/brackets/dash-leading (via `--`),
  symlinks and hardlinks where the OS permits, guard/hash failures leaving
  bytes identical, unsupported-regex refusals per capability matrix.
- Regenerate proof: `python evals/run_differential.py --parity` rewrites
  `evals/parity-matrix.md`. Scratch only under `$env:TEMP`
  (`%TEMP%\forgers-evals-work-<pid>`).

## 6. Benchmark protocol and output format

Keep the existing honest protocol; add the blind plan's anti-gaming teeth.

- Command (repo root): `python evals/bench_all.py`. Rerender without timing:
  `python evals/bench/run_bench.py --render-only`.
- Protocol (unchanged): seeded fixtures in scratch, deleted after the run;
  fresh copy per timed run for mutating cases; warm-read immediately before
  timing; strictly sequential; 5 rounds; median ms; errors asserted 0 in
  every cell; cold spawn measured separately and never mixed into warm medians.
- Baselines stay in every run: PowerShell cmdlets and python-stdlib snippets.
  Honest losses are published, not hidden (e.g. stdlib beating forgers on
  `batch_50`).
- Adopted rigor: record per-run fingerprint (host, OS build, CPU class,
  language versions, git commit, per-binary SHA-256) in `results.json`;
  hash-pin the exact binaries timed (no swap between timing and hashing);
  fixtures sealed by manifest before timing; an independent verifier
  re-runs a random 10% sample and must reproduce medians within stated
  noise or the benchmark is void; startup (null-op/cold spawn) reported
  separately and also included in cold totals — both numbers published.
- Workloads (per-op, never aggregate-only): `read_head_small`,
  `read_mid_medium`, `read_tail_huge`, `hash_10mb`, `grep_literal_tree`,
  `grep_regex_tree`, `glob_recursive_tree`, `replace_huge`,
  `regex_replace_huge`, `batch_50`, plus cold-spawn floor per engine.
  Tie band: within 1.05x of best counts as tie.

Output format (three artifacts, one truth chain):

1. `evals/bench/results.json` — raw machine truth: one row per case x
   contender x round (workload, size, contender, median_ms, vs_best,
   errors) plus provenance (host, OS, Python, UTC date, rounds, protocol,
   binary hashes, fixture manifest hash). This is the raw-data file.
2. `evals/bench/summary.md` — generated by
   `evals/bench/run_bench.py render_summary()` from `results.json` only.
   Hand-edited numbers are a gate failure.
3. `BENCHMARKS.md` (repo root, new) — short human entry: reproduce command,
   host/date/hash provenance quoted from `results.json`, per-op winner
   table copied from the generated summary, honest-loss notes, and the
   stale rule (new language version, new host class, or 90 days => label
   STALE and regenerate). `BENCHMARKS.md` links `results.json`; it never
   introduces numbers that are not in `summary.md`.

Current baseline of record (2026-12-29, host NECESSE, 5 rounds, errors=0;
predates the dirty-tree writes in R1, so regenerate before quoting as fresh):
Rust wins read/hash/glob; Go wins grep and regex-replace; Blood wins
`replace_huge`; Python pays a ~32.7ms spawn floor on every invocation.
Full medians live in `evals/bench/summary.md` — do not copy them into
hand-written docs without the regeneration command beside them.

## 7. Selection algorithm

Authority order — first match wins, stats never override a stated preference:

1. Explicit preference: the user/agent names an engine or binary. Always wins.
2. Capability: pattern needs backreferences => Python; needs lookahead =>
   Python or Rust; RE2-safe patterns => any engine (matrix in §3.7).
3. Availability: engine actually built/installed and smoke-tested on this host.
4. Per-op winner from the latest sealed benchmark on this host/platform (§6).
5. Tie-break (within 1.05x): Rust (SPEC default) to avoid churn; then lower
   cold-spawn cost; then Python fallback when no binary can run.

Per-op defaults from the 2026-12-29 NECESSE run (regenerate per host; these
are the current record, not perpetual truth — see stale rule in §6):

| Operation | Default | Why (median, vs_best) |
|---|---|---|
| read head/mid/tail, hash 10MB | Rust | 9.9/9.4/8.5/18.9ms, best; Python ~33ms floor loses 2.8-4.0x |
| glob recursive tree | Rust | 7.4ms best; Python 51.7ms loses 7.0x |
| grep literal tree | Go | 92.7ms best; Rust 111.9ms loses 1.21x |
| grep regex tree | Go | 91.5ms best; Rust 92.0ms is a tie (<1.05x) |
| replace huge (literal) | Blood | 48.0ms best; Rust 1.11x, Go 1.29x behind |
| regex replace huge | Go | 50.9ms best; Rust loses 2.65x, Blood 3.53x (RE2 wins) |
| batch 50 | Go (among forgers) | 72.6ms; honesty note: python-stdlib baseline 69.0ms beats all four |
| cold spawn floor | Rust 6.4ms | Blood 8.4 < Go 10.2 << Python 32.7 (PowerShell 222.6 for scale) |

Agent shorthand: Rust for read/write/glob/hash; Go for grep and regex-replace
on trees/huge files; Blood only when already built and the op is literal
replace-shaped; Python when no binary runs or full-regex is required.
Missing-engine fallback must be visible to the caller (stderr note), never a
silent substitution inside payload output. Windows numbers never apply to
another OS/arch; each platform gets its own generated table.

## 8. SKILL.md and AGENTS.md outlines (both NEW, repo root)

Neither exists today (verified absent 2026-12-30). Write from measured
tables, link `SPEC.md` instead of copying it, target one screenful each.

### SKILL.md — teach a cold agent to self-install, select, and use

- Frontmatter: name `forgers`; description (guarded read/write/regex/glob,
  four engines, when to prefer it over builtins).
- §1 Probe before use (30 seconds): harness path + repo `dist/` paths;
  `python --version; go version; cargo --version; blood -V`; foreign-cwd
  smoke read under `%TEMP%`. Missing engine => follow fallback chain (§7).
- §2 Self-install per engine: one-command-ish steps from §9 plus verify
  (post-copy SHA-256 source==dest table must pass).
- §3 Selection rules: §7 verbatim in agent shorthand, stale-stats warning,
  regeneration command (`python evals/bench_all.py`).
- §4 Usage: 16-tool invocation table (§2-§3); PowerShell gotchas (always
  `python <path>` for `.py`; non-ASCII `--text` can mangle — use `--from`;
  one invocation per PowerShell 5.1 statement, no `&&`/`||`); batch stdin
  JSON shape; guard recipes (`--count`, `--hash`, `--dry-run` first);
  exit-code table (§3.6).
- §5 Failure modes: binary refusal, guard rc2 with byte-identical target,
  named unsupported-regex refusals, missing engine fallback.
- §6 Proof and regeneration: parity + bench commands, where raw data lives.

### AGENTS.md — builder law inside the repo

- Contract-first: `SPEC.md` is normative; change it before engines; README
  and SKILL numbers are generated-only, never hand-edited.
- Layout map (§1) and naming law (§2); per-engine build commands (§9).
- Parity gates: per-home suites (197x4), differential `--parity` (0
  divergences), adversarial, help-matrix, install-smoke, fresh `bench_all`.
  Ship rule: all green on sealed hashes, or the ship claim is partial and
  names the missing lane.
- Comment ban (99%): no comments in authored code except legal headers,
  tool directives, and non-obvious safety invariants. Fix violations by
  deleting the comment, not by adding exemptions. Grep-count before claiming
  compliance (R6).
- Scratch only `$env:TEMP`; fixture bulk never committed; `dist/` gitignored.
- Repair, don't work around: fix the canonical engine; harness-only patches
  are defects to port upstream (R2), never a pattern to repeat.
- `adapters/` are generated mirrors (regen + hash-check, never hand-edit).
  `results/`/`factory/` are history; never quote as current.
- Failure tripwires (adopted): toolchain probe before estimates (Blood D0 is
  closed — 0.0.25 verified — but re-probe on any new host); parity drift =
  lane rejected at root cause; benchmark failing regeneration or the
  independent 10% re-run = benchmark void, re-run sealed.

## 9. Harness install steps (target end-state)

Single harness home: `C:\Users\nathan\.config\muse\_tools\forgers\`
(16 tools + `forgers_pkg`). The `_tools` root copies and any
`source/` snapshot are retired by R3; the harness copy is generated by
script only and never hand-patched.

One installer builds/stages/syncs all engines:

```powershell
pwsh -NoProfile -File scripts/install-to-tools.ps1 `
  [-TargetDir DIR] [-Engine rust|go|blood|python|all]
```

Default `-Engine all`. Preflight refuses before touching the target when a
source is missing/empty; post-copy SHA-256 source==dest table exits 1 on
mismatch; reruns are idempotent. Today the script syncs only Rust+Python
(15 files) — extending it to Go+Blood is R3, and tracking it in git is R1.

Per-engine builds (self-install steps SKILL.md will carry):

```powershell
cargo build --release --target x86_64-pc-windows-gnu --manifest-path rust/Cargo.toml
# stage rust/target/x86_64-pc-windows-gnu/release/editrs-*.exe -> rust/dist/
go build -o dist/edit-read.exe  ./cmd/edit-read    # in go/, x4 abilities
pwsh -NoProfile -File scripts/build-blood.ps1      # scratch-staged, refuses tracked paths
# Python: no build; copy shims + forgers_pkg only
```

Verify: install-smoke case (§5b) from a foreign cwd, plus hash equality
between `rust/dist`, `go/dist`, `blood/dist` and the harness target.

## 10. Standing mandates baked into every packet

- Comments banned 99% in authored code. Legal exceptions only: legal
  headers, tool directives, non-obvious safety invariants. This design file
  and other prose docs are exempt (they are not code).
- Repair broken parts at the root cause; no harness-only patches, no silent
  fallbacks, no fake stubs claiming parity. A lane that cannot run is
  labelled UNAVAILABLE with evidence.
- Scratch only under `$env:TEMP`. No generated artifacts in the repo root
  (sweep `*.pre-edit.bak` / probe files per R5).
- Implementer never grades own lane: parity/bench verdicts come from a
  fresh run (packet E / independent verifier), not the builder's log.

## 11. Repair list (fix in this order, before new features)

| # | Repair | Evidence today | Done when |
|---|---|---|---|
| R1 | Seal dirty tree | 14 modified (incl. `rust/src/write.rs`, `python/forgers_pkg/write.py`, `blood/write.blood`, SPEC/README/evals) + untracked `evals/bench/`, `evals/bench_all.py`, `oracle.py`, differential/adversarial runners, `scripts/install-to-tools.ps1` (README quickstart depends on an untracked script) | Owner-reviewed commit split; tree clean except generated hist.; parity+bench regenerated (2026-12-29 numbers predate dirty writes = stale until then) |
| R2 | Help divergence | Live probe: canonical Rust `read --help` rc2, Blood rc2, Go rc0 top-level only, Python rc0 argparse; harness-only Rust (different hash) already carries a per-subcommand fix | `<cmd> --help` rc0 in all engines (or SPEC-recorded Blood limit); help-matrix case green; harness fix ported into canonical `rust/src/lib.rs`, `blood/main.blood`, Go grammar |
| R3 | Install gap + harness collapse | `install-to-tools.ps1` syncs Rust+Python only (15 files); Go/Blood never reach harness; three harness copies disagree (`_tools` root == canonical, `_tools\forgers` == repaired-divergent, plus source snapshot) | Installer syncs all 16 tools + pkg to one `_tools\forgers\` home, hash-verified; script tracked in git; install-smoke green |
| R4 | Adapter drift risk | `adapters/{muse,codex,opencode}/forgers_pkg` are full copies (identical sizes today, unguarded) | Generated + hash-gated mirrors of `python/forgers_pkg`; regen script + check in evals |
| R5 | Hygiene | Repo-root `*.pre-edit.bak` / probe junk present (gitignored); `blood/dist/src` duplicate tree; no LICENSE (README admits) | Root swept to SPEC/README/design only; duplicate tree gone; license decided before any external ship |
| R6 | Comment audit | Sampled entries carry header/docstring comments; counts per file never measured | Grep-count baseline recorded; narrative comments stripped in touched files; legal/safety exceptions only |

Intentional asymmetries to preserve (not repairs): regex capability matrix
(§3.7), `batch_50` stdlib-baseline loss, Python spawn floor, retired
serve/monolith surface.

## 12. Gates and unresolved items

Ship gates, in order: R1 sealed -> R2 help-matrix green -> R3 install-smoke
green (16/16 in harness home) -> parity 197x4 + differential 0 -> fresh
`bench_all` with hash-pinned binaries -> generated `BENCHMARKS.md` ->
`SKILL.md` + `AGENTS.md` shipped in repo -> harness refreshed by script.
Any gate red = partial ship, labelled with the missing lane named.

Unresolved (owner/builder decisions, do not guess):

- R1: are the dirty-tree write changes intended/canonical? Owner-reviewed
  commit split decides; bench numbers stay stale-labelled until regen.
- Blood `<cmd> --help` feasibility inside Blood 0.0.25 stdlib: probe in
  packet B before promising rc0; fallback is a SPEC known-limits entry.
- `SPEC.md` lines 221+ (historical strobe/phase notes) unread in the
  architect pass: read remainder before changing contract wording.
- Rebuild reproducibility (cargo/go/blood) not re-run at design time;
  re-verify after sealing (README cold Rust build claim dates to 2026-12-29).
- Comment-ban counts per file unmeasured (R6 baseline is builder work).
- License missing (R5): decide before external ship; no bench/parity impact.
- Platform scope beyond Windows is unproven: new OS = new fixture + bench
  gate (§6), never inherited Windows numbers.

Builders' packets: A = R1+R5 seal/hygiene (docs/git only); B = R2 help
repair (packets R/G/B/P + help-matrix case); C = R3 installer + harness
collapse + `SKILL.md`/`AGENTS.md`/`BENCHMARKS.md` authoring; E = regen
parity + bench + stats refresh (depends on A+B+C, verifier independent).




