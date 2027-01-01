# AGENTS.md — builder law for this repo

Contract first: [SPEC.md](SPEC.md) is normative. [FORGERS-DESIGN.md](FORGERS-DESIGN.md)
plans; where they disagree, SPEC.md wins and the design file is a bug to fix.
Agent usage, selection, and self-install live in [SKILL.md](SKILL.md);
measured per-op winners live in [BENCHMARKS.md](BENCHMARKS.md).

## Blood-first rule (2027-01-01 rebrand; formerly the parity rule)

Blood is the product (`blood/`, `blood-forge*.exe`). Rust, Go and Python
are benchmark baselines implementing the same frozen SPEC contract
(see `baselines/README.md`, `docs/BLOOD-FORGE-DESIGN.md`). One frozen CLI
contract, identical exit codes (0/1/2), stdout, stderr shape, guards, and
refusal semantics across product and baselines. The single intentional
asymmetry is regex power (Python backreferences; Python+Rust lookahead;
Go/Blood RE2 refusals) - an expected refusal is a pass, never drift.

Behaviour changes land in Blood first, with SPEC.md updated in the same
change set when the contract itself moves; baselines are then synced only
as needed to keep benchmarks/differential runs honest. Never patch a
baseline, the harness copy, or an adapter to "fix" behaviour locally:
repair the canonical engine at the root cause and let copies regenerate.
A lane that cannot run is labelled UNAVAILABLE with evidence, never
silently worked around.

## Layout and naming law

| Lane | Owns | Tools |
|---|---|---|
| Blood (product) | `blood/*.blood`, `scripts/build-blood.ps1` | `blood-forge.exe` + `blood-forge-{read,write,regex,glob}.exe` |
| Rust (baseline) | `rust/src/`, `rust/src/bin/`, `rust/Cargo.toml` | `editrs-{read,write,regex,glob}.exe` |
| Go (baseline) | `go/cmd/`, `go/internal/forger/`, `go/go.mod` | `edit-{read,write,regex,glob}.exe` |
| Python (baseline) | `python/edit-*.py`, `python/forgers_pkg/` | `edit-{read,write,regex,glob}.py` |

Each tool owns only its commands; a foreign op refuses rc2. There is no
`serve`/`exec`/`run` surface and no monolith — both retired by SPEC.md §8;
do not revive `scripts/smoke-parity.py`.

Builders own only their engine directory. Cross-engine work goes through
SPEC.md first, then one packet per engine. `adapters/{muse,codex,opencode}/`
are generated mirrors of `python/forgers_pkg` — regenerate and hash-check,
never hand-edit. `results/` and `factory/` are history; never quote them as
current numbers.

## Build commands (repo root, Windows host)

```powershell
cargo build --release --target x86_64-pc-windows-gnu --manifest-path rust\Cargo.toml
Copy-Item rust\target\x86_64-pc-windows-gnu\release\editrs-*.exe rust\dist\ -Force

Push-Location go
go build -o dist/edit-read.exe  ./cmd/edit-read
go build -o dist/edit-write.exe ./cmd/edit-write
go build -o dist/edit-regex.exe ./cmd/edit-regex
go build -o dist/edit-glob.exe  ./cmd/edit-glob
Pop-Location

pwsh -NoProfile -File scripts\build-blood.ps1   # Blood dist: this script only

# Python: no build step. Shims + forgers_pkg travel together, stdlib only.

pwsh -NoProfile -File scripts\install-to-tools.ps1 -TargetDir "$env:USERPROFILE\.config\muse\_tools\forgers"
```

Keep dependency law per engine: Rust `serde`+`serde_json` only; Go stdlib
only, no cgo; Blood no deps; Python stdlib only.

## Gates (all green, or the claim names the missing lane)

- Per-home eval suites: 197 cases per engine (`evals/{rust,go,blood,python}/`),
  below 197 blocks ship.
- Differential parity: 0 divergences. Oracle (`evals/oracle.py`) derives
  expectations from SPEC and calls no engine.
- Help matrix: no-args rc2 + usage on stderr; `--help` and `<cmd> --help` rc0
  in every engine.
- Install smoke: all 16 tools present in the harness home and round-tripping
  read/write/regex/glob from a foreign cwd, with SHA-256 source==dest.
- The implementer never grades their own lane: verdicts come from a fresh
  re-run, not the builder's log.

## Benchmark duty

After any engine change that could move timings, re-run
`python evals/bench/run_honest_bench.py` from the repo root and publish the
regenerated BENCHMARKS.md/.json/.csv. Never hand-edit generated numbers —
in BENCHMARKS.md, README.md, or SKILL.md prose tables. Label tables STALE
after a version change, host change, or 90 days. Windows numbers never
transfer to another OS/arch.

## Standing mandates

- **Comments banned 99%** in authored code. Legal exceptions only: legal
  headers, tool directives, non-obvious safety invariants. Fix violations by
  deleting the comment, not by adding exemptions. Grep-count before claiming
  compliance. Prose docs are not code.
- Scratch only under `$env:TEMP`. Fixture bulk is never committed (manifest
  hash+size only). `dist/` is gitignored build output, pinned by SHA-256 in
  `benchmarks.json`. Sweep `*.pre-edit.bak` and probe junk from the repo root.
- Selection law (SKILL.md §Selection): explicit preference > capability >
  availability > per-op benchmark winner > tie-break Rust. Speed never
  overrides a stated preference or a capability need.
- Probe toolchains on any new host before estimating (`python --version`,
  `go version`, `cargo --version`, `blood -V`). Blood 0.0.25 was verified on
  the design host; re-probe, don't assume.
