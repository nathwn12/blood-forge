# blood-forge design — Blood-first product, baselines stay honest

Status: accepted (owner directive, 2027-01-01). Supersedes the parity-first framing in `FORGERS-DESIGN.md` (kept as history). `SPEC.md` remains the frozen contract for commands/guards/exit codes; where this file and SPEC disagree on behaviour, SPEC wins.

## Mission (the original MO)

An ultra-fast, ultra-smart, ultra-compatible read/write/regex/glob tool written in Blood that beats Python, Go and Rust on the work agents actually do: guarded, BOM-proof, atomic file edits as one-shot CLI processes. "Beats" is a measured claim, never a slogan: every number comes from `evals/bench/run_honest_bench.py` (see `docs/BLOOD-BENCH.md`), published win or lose.

## Naming decision

- Product: **blood-forge**. Unified binary: `blood-forge.exe` (`blood/forge.blood`, namespace `bloodforge.forge`, tool `all` — every command in one process, no ability gate).
- Per-ability binaries kept: `blood-forge-{read,write,regex,glob}.exe` (same gate as before: a tool refuses foreign commands rc2 naming only its own). Rationale: the frozen SPEC contract, the 197-case per-home suites, adapters and the differential oracle are all built around the ability gate; deleting it would break the contract for cosmetic unity. The unified binary gives agents the single-name surface without breaking anything.
- Internal namespace/package identifier: `bloodforge` (hyphen is not a valid Blood identifier segment; see docs/BLOOD-RESEARCH.md). Error prefix: `blood-forge:` (generic) / `blood-forge-<tool>:` in usage. All `editblood-*` / `forgers*` product names are retired from the Blood dist, build/install scripts and eval runners.

## Layout decision (baselines in place, relabelled — not moved)

`rust/`, `go/`, `python/` stay in place and are relabelled benchmark baselines (`baselines/README.md`). Moving them under `baselines/` was rejected for this change: CI (`.github/workflows/ci.yml`), eval runners per engine, install script, adapters and `SKILL.md` all hard-code those paths; a move is a separate, purely mechanical change with real breakage risk and zero product value. The relabel is the substance: they are no longer presented as co-equal engines.

- `blood/` — the product (build: `pwsh -File scripts/build-blood.ps1`), now including `blood/install.blood` for the installer.
- `skills/blood-forge/` — installable harness skill payload, synced into the installer source by `scripts/sync-install-payload.py`.
- `rust/`, `go/`, `python/` — runnable baselines for benchmarks and differential testing only.
- `adapters/` — Python-core harness adapters (opencode/muse/codex). Unchanged by the rebrand; they wrap the Python baseline package, which stays maintained for that surface. Flagged gap: adapters do not yet shell out to `blood-forge.exe`.
- `evals/` — SPEC suites + honest bench (Blood suite now targets `blood-forge-*`).

## Contract preserved

Count/hash guards, encoding tiers (UTF-8/UTF-16LE/BE preserved, Latin-1 byte-preserving, binary refused/skipped), atomic writes + `.pre-edit.bak` backups, per-target locking, batch validate-then-write, exit codes 0/1/2, and the regex refusal table are unchanged. The only deliberate behaviour-adjacent changes: product naming, the added unified entry point, and the Blood 0.0.30 `map_has_bool` compile fix (no semantic change).

## Performance posture (measured 2027-01-01, docs/BLOOD-BENCH.md)

Latest committed run (2027-01-01T18:20:01+00:00, head `eadfde1`, 15 reps, `docs/BLOOD-BENCH.md` / `benchmarks.json`): **Blood wins all 8 ops** vs Rust, Go and Python — startup_help 10.161 (Rust 11.493 / Go 17.335 / Python 45.916), read_small 10.121, read_large 14.603, write_small 29.731, write_large 42.927, regex_search 80.076, regex_replace 40.441 (Go 51.302), glob_tree 10.943 ms, errors=0, parity all True; Blood evals 197 pass / 0 fail / 6 skip. The committed run followed the round-6 completion (direct lock-offset path and absolute-glob suffix walk) and had wide host-load spread on the write ops, recorded in `docs/BLOOD-BENCH.md`; the earlier round-7 four-run variance note is retained in `docs/BLOOD-OPTIMIZATION.md` as history. Remaining gaps, in order: `regex_replace` load sensitivity (12 MB read/stage/fsync/rename on both sides), then the ~1-2 ms small-op margins over Rust. Re-run the honest bench after each change and publish whatever it says.

## Installer & harness integrations (ships in 0.2.1)

A 6th Blood binary, `blood-forge-install.exe` (from `blood/install.blood`), handles harness setup so an agent can install the product from a downloaded release without a Blood toolchain or PATH edits. Chosen over an Inno/GUI installer (no silent CLI ergonomics, no per-harness skill awareness) and over an MCP server (would require a running process and a per-harness MCP config, contradicting the one-shot CLI model). It is a Blood-native CLI with exit codes 0/1/2, no new SPEC commands, and `--dry-run`/`--status`/`--uninstall` for reversible operation.

`SKILL.md` is the integration surface: the installer writes an installable `SKILL.md` carrying the absolute binary path into Codex (`~/.agents/skills`, `~/.codex/skills`), OpenCode (`~/.config/opencode/skills`), Muse (`~/.config/muse/skills`), T3 (`~/.agents/skills`) and Claude (`~/.claude/skills`), with the 5 tool binaries in `%LOCALAPPDATA%\Programs\blood-forge\bin`. Files it owns are marked `<!-- blood-forge-install:managed -->`; unmanaged files are never overwritten without `--force`. For project repos, `--project <dir>` manages an `AGENTS.md` block between `<!-- blood-forge:begin -->` and `<!-- blood-forge:end -->`.

## Non-goals

No new commands, no `serve` revival, no monolith-only dispatch, no tags/releases in this change, no engine swaps (first-party `pkg/regex`/`walk` evaluated and deferred, see BLOOD-RESEARCH.md).
