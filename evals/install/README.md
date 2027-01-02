# Installer evals

Black-box tests for `blood-forge-install.exe` against its frozen CLI
contract: targets install the embedded `SKILL.md` (managed marker,
`__BF_BIN_DIR__` replaced with the real bin dir) and copy the 5 tool
binaries byte-identically; exit codes are 0 ok / 1 error / 2 usage.

## Run

```powershell
# 1. build all blood binaries incl. the installer into blood/dist
#    (scripts/build-blood.ps1)
# 2. run the suite
python evals/install/run_install_evals.py
python evals/install/run_install_evals.py --filter auto_detect
python evals/install/run_install_evals.py --json results-install.json
```

| Runner flag    | Meaning                                                              |
| -------------- | -------------------------------------------------------------------- |
| `--installer` | installer exe (default `blood/dist/blood-forge-install.exe`)       |
| `--source`    | dir holding the 5 source binaries (default `blood/dist`)           |
| `--json OUT`  | write a JSON report (per-case PASS/FAIL + detail) to `OUT`           |
| `--keep-work` | keep the temp homes for inspection (default: delete them)            |
| `--filter S`  | run only cases whose name contains `S`                               |
| `--list`      | list case names and exit                                             |

Runner exit codes: 0 all pass, 1 a case failed, 2 preflight (installer or
source binaries missing — build first).

## Cases

| Case | Asserts |
| ---- | ------- |
| `help_rc0_names_targets` | `--help` rc0; usage names every target flag |
| `version_rc0` | `--version` rc0, non-empty stdout |
| `unknown_flag_rc2`, `project_missing_value_rc2` | usage errors are rc2 |
| `missing_value_no_consume_rc2` | `--home --all`, `--project --home`, and empty `--home=` are rc2 and never consume the next flag or write |
| `boolean_flag_inline_value_rc2` | no-value flags reject inline values (`--all=true`, `--help=1`) rc2 and write nothing |
| `json_usage_error` | `--json` on a usage error emits one JSON object with `ok:false` on stdout and clean stderr |
| `auto_detect_install` | no-arg install into a temp home with `.codex`, `.config/opencode`, `.config/muse`, `.claude` pre-created: 5 binaries byte-identical in `.blood-forge/bin`, `SKILL.md` in all five locations (incl. `.agents`), managed marker + frontmatter + bin-dir replacement correct, installed `blood-forge.exe --help` rc0 and a write/read round trip works |
| `single_codex/opencode/muse/t3/agents/claude` | each flag writes only its own `SKILL.md` |
| `all_targets`, `skill_dir_target`, `project_target` | `--all`, `--skill-dir <d>` (-> `<d>/blood-forge/SKILL.md`), `--project <d>` (-> `<d>/.agents/.../SKILL.md` + `AGENTS.md` block, idempotently replaced, user text before/after preserved) |
| `idempotent_all` | second `--all` leaves identical file hashes |
| `status_readonly` | `--status` prints paths + installed binaries, writes nothing |
| `dry_run_writes_nothing` | `--dry-run` leaves the file tree empty |
| `unmanaged_needs_force` | unmanaged `SKILL.md`: rc1 + bytes unchanged without `--force`; `--force` overwrites |
| `uninstall_managed_preserves_user` | `--uninstall` removes managed SKILL files, the AGENTS block, and all 5 binaries; preserves user-authored `SKILL.md` bytes and user AGENTS text; second run is a clean no-op rc0 |
| `bin_dir_override`, `source_override` | `--bin-dir` / `--source` honoured (source proven by altered bytes) |
| `missing_source_rc1` | empty `--source` dir -> rc1 |
| `json_output`, `quiet_suppresses_stdout` | `--json` stdout parses as a JSON object reporting installed paths; `--quiet` stdout is empty |

## Temp-home safety

Every case runs in its own directory under a single
`%TEMP%/blood-forge-install-evals-*` root, passes that home via `--home`
(and sets `USERPROFILE`/`HOME` to it), and never touches the real
profile. The tree is deleted at the end unless `--keep-work` is given
(the kept path is printed). Installer contract flags exercised:
`--codex --opencode --muse --t3 --agents --claude --all --project
--skill-dir --home --bin-dir --source --status --uninstall --dry-run
--force --quiet --json --help --version`.
