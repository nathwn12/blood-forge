# AGENTS.md — builder law for this repo

Contract first: [SPEC.md](SPEC.md) is normative. [docs/BLOOD-FORGE-DESIGN.md](docs/BLOOD-FORGE-DESIGN.md)
is the current design; [docs/history/FORGERS-DESIGN.md](docs/history/FORGERS-DESIGN.md) is superseded history.
Where design and SPEC disagree, SPEC.md wins and the design file is a bug to fix.
Agent usage, selection, probing, and repo self-install live in [docs/AGENT-GUIDE.md](docs/AGENT-GUIDE.md);
the only installable harness skill payload is [skills/blood-forge/SKILL.md](skills/blood-forge/SKILL.md).
Measured per-op winners live in [docs/reports/BENCHMARKS.md](docs/reports/BENCHMARKS.md) with raw data in
[docs/reports/benchmarks.json](docs/reports/benchmarks.json) and [docs/reports/benchmarks.csv](docs/reports/benchmarks.csv).

Root hygiene: keep the repo root to entry docs and configs (`README.md`, `AGENTS.md`,
`SPEC.md`, `LICENSE`, `.gitignore`, `.markdownlint-cli2.json`, `.github/`). Reports
live under `docs/reports/`, superseded design history under `docs/history/`, and
supporting docs (including the agent guide) under `docs/`. Do not recreate root
`SKILL.md`, `BENCHMARKS.md`, `benchmarks.json`, `benchmarks.csv`, or `FORGERS-DESIGN.md`.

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
| Blood (product) | `blood/*.blood` (incl. `install.blood`), `skills/blood-forge/`, `scripts/build-blood.ps1`, `scripts/build-blood-dev.ps1`, `scripts/sync-install-payload.py` | `blood-forge.exe` + `blood-forge-{read,write,regex,glob}.exe` + `blood-forge-install.exe` (installer) |
| Rust (baseline) | `rust/src/`, `rust/src/bin/`, `rust/Cargo.toml`, `rust/Cargo.lock` | `editrs-{read,write,regex,glob}.exe` |
| Go (baseline) | `go/cmd/`, `go/internal/forger/`, `go/go.mod` | `edit-{read,write,regex,glob}.exe` |
| Python (baseline) | `python/edit-*.py`, `python/forgers_pkg/` | `edit-{read,write,regex,glob}.py` |
| Docs/reports | `README.md`, `AGENTS.md`, `SPEC.md`, `docs/` (`AGENT-GUIDE.md`, `BLOOD-*.md`, `reports/`, `history/`), `baselines/README.md`, `evals/README.md` | generated reports written by `evals/bench/run_honest_bench.py`; `evals/parity-matrix.md` written by `evals/run_differential.py --parity` |
| Build/CI | `.github/workflows/ci.yml`, `toolchain/`, `scripts/install-to-tools.ps1` | CI gates and patched dev toolchain |

Each per-ability tool owns only its commands; a foreign op refuses rc2. The
unified `blood-forge.exe` accepts every command (no ability gate). There is
no `serve`/`exec`/`run` surface (retired by SPEC.md §8); do not revive
`scripts/smoke-parity.py`.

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

pwsh -NoProfile -File scripts\build-blood.ps1   # Blood dist (stock released blood 0.0.30): this script only
pwsh -NoProfile -File scripts\build-blood-dev.ps1  # canonical bench build: patched dev toolchain
```

`scripts/build-blood.ps1` defaults `-BloodExe` to `%LOCALAPPDATA%\Programs\Blood\bin\blood.exe`
when present, else `blood.exe` on PATH; pass `-BloodExe <path>` on other hosts.
Both Blood build scripts write six binaries into `blood\dist\` by default:
the five tool binaries plus the `blood-forge-install.exe` installer
(`build-blood.ps1 -Tools` can select a subset, default includes `install`).
`build-blood.ps1 -SmokeOnly` verifies the per-tool binaries and the unified
`blood-forge.exe` before smoke-testing.

Canonical bench binaries are built with the patched dev toolchain
(`toolchain/build-toolchain.ps1`, then `scripts/build-blood-dev.ps1`:
`blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)` — upstream
`anomalyco/blood` @ `39173b2f` + patches 0001 static CRT and 0002 minimal
Windows entry). `scripts/build-blood.ps1` builds the same forge source
with released blood 0.0.30 (dynamic CRT, slower spawn floor) and is the
documented stock build. The dev toolchain defaults to
`S:\artifacts\blood-dev-mt\` on this host.

```powershell
# Python: no build step. Shims + forgers_pkg travel together, stdlib only.

pwsh -NoProfile -File scripts\install-to-tools.ps1 -TargetDir "$env:USERPROFILE\.config\muse\_tools\forgers"
```

Keep dependency law per engine: Rust `serde`+`serde_json` only (lockfile
updated in-tree); Go stdlib only, no cgo; Blood no deps; Python stdlib only.

## Installer

`blood-forge-install.exe` is the 6th Blood binary (source `blood/install.blood`), built by both `scripts/build-blood.ps1` and `scripts/build-blood-dev.ps1`. Its embedded skill payload lives in `skills/blood-forge/` and is synced into the Blood source by `scripts/sync-install-payload.py`; run `python scripts/sync-install-payload.py --check` before shipping to prove payload and source agree. Installer behaviour is covered by `python evals/install/run_install_evals.py` (27 cases, including usage-error/missing-value parser regressions).

The installer is a Blood-native CLI (no Inno GUI, no MCP surface) with targets `--codex`, `--opencode`, `--muse`, `--t3`, `--agents`, `--claude`, `--all`, `--project <dir>`, `--skill-dir <dir>` and options `--home`, `--bin-dir`, `--source`, `--status`, `--uninstall`, `--dry-run`, `--force`, `--quiet`, `--json`, `--help`, `--version` (exit codes 0/1/2). It rejects a missing flag value or an inline value on a no-value flag with rc2 before writing anything (never consumes the next flag as a directory). Default (no flags): auto-detect global targets, install the 5 tool binaries into `%LOCALAPPDATA%\Programs\blood-forge\bin`, and write an installable `SKILL.md` with an embedded absolute binary path into each harness skill dir (Codex `~/.agents/skills` + `~/.codex/skills`, OpenCode `~/.config/opencode/skills`, Muse `~/.config/muse/skills`, T3 `~/.agents/skills`, Claude `~/.claude/skills`), so PATH is optional. Skill files it owns carry `<!-- blood-forge-install:managed -->`; unmanaged files are never overwritten without `--force`. `--project <dir>` manages an `AGENTS.md` block between `<!-- blood-forge:begin -->` and `<!-- blood-forge:end -->`. The installer does not change the frozen SPEC command contract.

Version metadata convention: `blood/package.blood` keeps `version: "0.2.0"` and
`blood/install.blood` keeps `inst_version() = "0.2.1"` across releases; release
identity comes from the git tag and release docs. Changing either alters
`blood-forge-install.exe --version` behaviour — flag the owner before touching
either constant.

## Gates (all green, or the claim names the missing lane)

- Per-home eval suites: 197 cases per engine (`evals/{rust,go,blood,python}/`),
  below 197 blocks ship.
- Differential parity: 0 divergences. Oracle (`evals/oracle.py`) derives
  expectations from SPEC and calls no engine. Quick: `python evals/run_differential.py --quick`;
  full: `python evals/run_differential.py`; adversarial:
  `python evals/run_adversarial.py --engines rust,go,blood,python`.
- Parity matrix: `python evals/run_differential.py --parity` regenerates
  `evals/parity-matrix.md` byte-identically (LF output) and exits nonzero on drift.
- Help matrix: no-args rc2 + usage on stderr; `--help` and `<cmd> --help` rc0
  in every engine.
- Install smoke: all 17 tool files present in the harness home (5 Blood
  `blood-forge*.exe` incl. the unified binary, 4 Rust, 4 Go, 4 Python shims;
  18 files with `forgers_pkg/__init__.py`), plus the optional 6th Blood binary
  `blood-forge-install.exe` for installer staging, and round-tripping
  read/write/regex/glob from a foreign cwd, with SHA-256 source==dest.
- Installer suite: `python evals/install/run_install_evals.py` -> 27/27 passed,
  plus `python scripts/sync-install-payload.py --check` -> ok.
- Docs/script checks: `python scripts/check-doc-links.py` -> ok (tracked Markdown
  links resolve); `python evals/test_bench_gate.py` -> 2/2 unit tests.
- The implementer never grades their own lane: verdicts come from a fresh
  re-run, not the builder's log.

## Benchmark duty

After any engine change that could move timings, re-run
`python evals/bench/run_honest_bench.py --reps 15` from the repo root and
publish the regenerated `docs/reports/BENCHMARKS.md` / `benchmarks.json` / `benchmarks.csv`
(the script defaults its output to `docs/reports/`). The bench exits nonzero on
errors or output-parity failure. Never hand-edit generated numbers — in the
reports, `README.md`, `docs/BLOOD-BENCH.md`, or `docs/AGENT-GUIDE.md` prose
tables. Label tables STALE after a version change, host change, or 90 days.
Windows numbers never transfer to another OS/arch.

## Standing mandates

- **Comments banned 99%** in authored code. Legal exceptions only: legal
  headers, tool directives, non-obvious safety invariants. Fix violations by
  deleting the comment, not by adding exemptions. Grep-count before claiming
  compliance. Prose docs are not code.
- Scratch only under `$env:TEMP`. Fixture bulk is never committed (manifest
  hash+size only). `dist/` is gitignored build output, pinned by SHA-256 in
  `docs/reports/benchmarks.json`. Sweep `*.pre-edit.bak` and probe junk from
  the repo root.
- Selection law ([docs/AGENT-GUIDE.md](docs/AGENT-GUIDE.md)): explicit preference > capability
  > availability > per-op benchmark winner > tie-break (within 1.05x):
  Blood (product), then lower spawn cost, then Rust, Go, Python.
  Speed never overrides a stated preference or a capability need.
- Probe toolchains on any new host before estimating (`python --version`,
  `go version`, `cargo --version`, `blood -V`). Blood 0.0.30 is the current
  verified release (canonical bench: patched dev `blood 0.0.30
  (#5d27ccc9, store vintage #2e62482c)`); re-probe, don't assume.