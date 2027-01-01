# Patched Blood toolchain (round 4 static-CRT link + round 6 minimal entry)

Canonical bench binaries are built with upstream `anomalyco/blood` at pinned
commit `39173b2f35a9a2afc9846763cb263cc5e610d84d` plus the patches in
[`patches/`](patches/), because the startup-floor lever lives in the link
policy, not in forge code. The committed forge source still builds with the
released `blood 0.0.30` via `scripts/build-blood.ps1` (slower spawn floor).

## Why

Released/dev Blood links Windows executables with `-fms-runtime-lib=dll`
(`/MD`): dynamic UCRT facades + `vcruntime140.dll` + `ws2_32.dll` are mapped
by the loader on every spawn. Round-4 probes (see
[`docs/BLOOD-OPTIMIZATION.md`](../docs/BLOOD-OPTIMIZATION.md)) sized static
`dbghelp.dll` at ~+2.9 ms and static `ws2_32.dll` at ~+0.9 ms per spawn in C
probes; Blood already delay-loads dbghelp dynamically (crash path only), and
forge delay-loads `ws2_32.dll` via `blood/package.blood` (~0.1-0.2 ms on the
real tools). The measured floor mover was static CRT: `0001` switches
`link_policy.blood` to `-fms-runtime-lib=static`, drops the dynamic
`msvcrt/ucrt/vcruntime` import libs for `libcmt`, and the resulting binaries
import only `kernel32` (+ `synchronization`, `bcrypt` where used), with
`ws2_32` as a delay-import. Interleaved `--help` medians improved
~0.65-1.6 ms per tool vs the dynamic-CRT builds.

Round 6 adds `0002-minimal-windows-entry.patch`: Windows executables enter at
Blood's own `@blood_min_entry` instead of `mainCRTStartup`. The entry runs the
scrt initializer sequence the static CRT needs (`__scrt_initialize_crt`,
`__scrt_initialize_onexit_tables`, `_initterm_e` over `.CRT$XI`), calls
`__blood_rt_init`, rebuilds narrow argv/envp from `GetCommandLineA` /
`GetEnvironmentStringsA` (MSVC quoting rules; caps 1023 args / 4095 env
entries), calls `@main`, then `fflush` + `ExitProcess` (no `exit()` teardown).
`0002` also names the static `libucrt`/`libvcruntime` libraries explicitly:
without the CRT startup object their default-library directives never fire
(`-lucrt`/`-lvcruntime` would link the dynamic import libs instead). GUI and
`HostExport` keep `mainCRTStartup`. Measured (101-rep interleaved medians,
this host): `read --help` 6.86 -> 6.08 ms and bare probe 6.70 -> 5.89 ms vs
the `0001`-only MT builds; evals stay 197 pass / 0 fail / 6 skip and bench
outputs byte-identical. See Round 6 in
[`docs/BLOOD-OPTIMIZATION.md`](../docs/BLOOD-OPTIMIZATION.md) for the full
measurement log, including the dead ends (plain `_initterm` ranges, dynamic
ucrt, skipped xi initializers).

## Build

    pwsh -File toolchain\build-toolchain.ps1    # clone+patch+bootstrap (~5 min)
    pwsh -File scripts\build-blood-dev.ps1      # forge binaries -> blood\dist + smoke
    # bench provenance: BLOOD_EXE makes the harness record the patched
    # compiler fingerprint (it otherwise probes the installed release):
    $env:BLOOD_EXE = 'S:\artifacts\blood-dev-mt\bin\blood.exe'
    python evals\bench\run_honest_bench.py --reps 15

Recorded fingerprints (commit `39173b2f`):

    + `0001`: blood 0.0.30 (#85370822, store vintage #2e62482c)
    + `0001`+`0002`: blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)

`scripts/build-blood-dev.ps1` stages a copy of `blood\*.blood` and renames
`std.tasks.PoolTasks` to `std.tasks.Tasks.Live` in the staged copies only
(dev std renamed the layer; committed source stays released-compatible).
The std-store is fingerprint-bound to the compiler, so it is rebuilt by
`build-toolchain.ps1` on every toolchain change.

## When upstream ships this

If a released Blood links static CRT or drops the dynamic-CRT default,
delete this directory and build with `scripts/build-blood.ps1` as before.
