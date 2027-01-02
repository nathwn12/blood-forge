<#
.SYNOPSIS
Builds the per-tool Blood binaries (read/write/regex/glob, plus the installer when `install` is selected) and smoke-tests them. The unified blood-forge.exe is always built; blood-forge-install.exe is built only when `install` is in -Tools (the default).

.DESCRIPTION
Builds, for each tool in read/write/regex/glob:
  blood build bloodforge.<tool>.main -o <OutDir>\blood-forge-<tool>.exe --release --opt 3 --lto thin

One package, four sub-namespace entries (blood/edit-<tool>.blood, namespace
bloodforge.<tool>). package.blood names no entry: each build names its entry
explicitly, and all four builds share the same ability modules
(common/read/write/regex/glob.blood plus the gate in main.blood).

The source is staged into a scratch directory beside the output (all
blood\*.blood copied from the repo) so the compiler's .blood cache and the
outputs never land in the tracked blood\ directory. The script refuses to
write over:<OutDir> is the tracked blood\ directory, and over the retired
tracked monolith blood\blood-forge.exe.

After the build it smoke-tests the four tools (subcommand dispatch, gate
refusals, --help/unknown/no-args, and a batch round-trip) unless -SkipSmoke.
scripts\smoke-parity.py is NOT run: it drives one binary with every command
(monolith dispatch), which no per-tool binary can satisfy -- its serve
cases additionally belong to the dropped one-binary surface (SPEC sec.8).
The per-tool smoke below is the replacement smoke semantics.

.PARAMETER OutDir
Directory for the four executables. Default: blood\dist (gitignored).
Pass a scratch directory under S:\artifacts to keep builds out of the repo.

.PARAMETER BloodExe
Path to blood.exe. Default: %LOCALAPPDATA%\Programs\Blood\bin\blood.exe when present, else blood.exe on PATH.

.PARAMETER Tools
Comma list subset of read,write,regex,glob,install (default: all five).
`install` builds blood-forge-install.exe (entry bloodforge.install.main);
the unified blood-forge.exe is always built regardless of -Tools.

.PARAMETER SkipSmoke
Build only; do not run the smoke/parity suites.

.PARAMETER SmokeOnly
Skip the build and smoke the existing binaries in -OutDir.

.EXAMPLE
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-blood.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-blood.ps1 -OutDir S:\artifacts\forgers-blood\build -Tools read,glob
#>
[CmdletBinding()]
param(
    [string]$OutDir = "",
    [string]$BloodExe = "",
    [string]$Tools = "read,write,regex,glob,install",
    [switch]$SkipSmoke,
    [switch]$SmokeOnly
)

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if ([string]::IsNullOrWhiteSpace($OutDir)) { $OutDir = Join-Path $Repo "blood\dist" }
$OutFull = [System.IO.Path]::GetFullPath($OutDir)
$BloodDir = [System.IO.Path]::GetFullPath((Join-Path $Repo "blood"))
$Monolith = [System.IO.Path]::GetFullPath((Join-Path $Repo "blood\blood-forge.exe"))

if ($OutFull -ieq $BloodDir) {
    throw "Refusing to write tool binaries into the tracked source dir '$BloodDir'. Pass a -OutDir (default blood\dist is gitignored)."
}

$ToolList = @($Tools -split "," | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
$KnownTools = @("read","write","regex","glob","install")
foreach ($t in $ToolList) {
    if ($KnownTools -notcontains $t) { throw "Unknown tool '$t'. Known: read,write,regex,glob,install." }
}
if ($ToolList.Count -eq 0) { throw "No tools requested. Pass -Tools read,write,regex,glob,install." }

New-Item -ItemType Directory -Force -Path $OutFull | Out-Null

function Assert-NotMonolith($path) {
    $full = [System.IO.Path]::GetFullPath($path)
    if ($full -ieq $Monolith) {
        throw "Refusing to overwrite the retired tracked monolith '$Monolith'."
    }
    return $full
}

function Get-Sha256Hex($path) {
    if (Get-Command Get-FileHash -ErrorAction SilentlyContinue) {
        return (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash
    }
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = $null
    try {
        $stream = [System.IO.File]::OpenRead($path)
        $bytes = $sha.ComputeHash($stream)
        return ([System.BitConverter]::ToString($bytes) -replace '-', '')
    } finally {
        if ($stream) { $stream.Dispose() }
        $sha.Dispose()
    }
}

function Invoke-BloodBuild($entry, $out) {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Push-Location -LiteralPath $script:SrcDir
    try {
        & $BloodExe build $entry -o $out --release --opt 3 --lto thin
        $rc = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    $sw.Stop()
    if ($rc -ne 0) { throw "blood build $entry failed with exit code $rc" }
    if (-not (Test-Path -LiteralPath $out)) { throw "blood build $entry exited 0 but '$out' was not created." }
    $exe = Get-Item -LiteralPath $out
    $hash = Get-Sha256Hex $out
    Write-Output ("build: ok in " + $sw.ElapsedMilliseconds + " ms -> " + $entry + " -> " + $out + " (" + $exe.Length + " bytes, sha256 " + $hash + ")")
}

if (-not $SmokeOnly) {
    if ([string]::IsNullOrWhiteSpace($BloodExe)) {
        $localBlood = Join-Path $env:LOCALAPPDATA "Programs\Blood\bin\blood.exe"
        if (Test-Path -LiteralPath $localBlood) {
            $BloodExe = $localBlood
        } else {
            $onPath = Get-Command blood.exe -ErrorAction SilentlyContinue
            if ($onPath) { $BloodExe = $onPath.Source }
        }
    }
    if ([string]::IsNullOrWhiteSpace($BloodExe) -or -not (Test-Path -LiteralPath $BloodExe)) {
        throw "Blood compiler not found at '$BloodExe'. Pass -BloodExe <path> or install blood 0.0.30."
    }
    $SrcDir = Join-Path $OutFull "src"
    if (Test-Path -LiteralPath $SrcDir) { Remove-Item -LiteralPath $SrcDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $SrcDir | Out-Null
    foreach ($f in @((Get-ChildItem -LiteralPath (Join-Path $Repo "blood") -Filter *.blood -File).Name)) {
        $src = Join-Path $Repo "blood\$f"
        if (-not (Test-Path -LiteralPath $src)) { throw "Missing source file '$src'." }
        Copy-Item -LiteralPath $src -Destination (Join-Path $SrcDir $f) -Force
    }
    $srcHash = Get-Sha256Hex (Join-Path $SrcDir "main.blood")
    Write-Output ("build: staging blood\*.blood -> " + $SrcDir + " (main.blood sha256 " + $srcHash + ")")
    foreach ($t in $ToolList) {
        $out = Assert-NotMonolith (Join-Path $OutFull ("blood-forge-" + $t + ".exe"))
        Write-Output ("build: & '" + $BloodExe + "' build bloodforge." + $t + ".main -o '" + $out + "' --release --opt 3 --lto thin")
        Invoke-BloodBuild ("bloodforge." + $t + ".main") $out
    }
    # unified single product binary (all commands; per-tool binaries keep the ability gate)
    $forgeOut = Join-Path $OutFull "blood-forge.exe"
    Write-Output ("build: & '" + $BloodExe + "' build bloodforge.forge.main -o '" + $forgeOut + "' --release --opt 3 --lto thin")
    Invoke-BloodBuild "bloodforge.forge.main" $forgeOut
} else {
    Write-Output ("build: skipped (-SmokeOnly); smoking " + $OutFull)
    foreach ($t in $ToolList) {
        $p = Join-Path $OutFull ("blood-forge-" + $t + ".exe")
        if (-not (Test-Path -LiteralPath $p)) { throw "-SmokeOnly: binary not found at '$p'." }
    }
    $forgeCheck = Join-Path $OutFull "blood-forge.exe"
    if (-not (Test-Path -LiteralPath $forgeCheck)) { throw "-SmokeOnly: binary not found at '$forgeCheck'." }
}

if ($SkipSmoke) {
    Write-Output "smoke: skipped (-SkipSmoke)"
    exit 0
}

# --- per-tool smoke: dispatch + gate refusals + batch round-trip ---
$SmokeWork = Join-Path $OutFull "smoke-work"
if (Test-Path -LiteralPath $SmokeWork) { Remove-Item -LiteralPath $SmokeWork -Recurse -Force }
New-Item -ItemType Directory -Force -Path $SmokeWork | Out-Null
function Smoke-Run($exe, $label, $argsList, $wantRc) {
    $prevEAP = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $o = & $exe @argsList 2>&1 | Out-String; $rc = $LASTEXITCODE } finally { $ErrorActionPreference = $prevEAP }
    if ($rc -ne $wantRc) { throw "smoke FAILED: $label rc=$rc want $wantRc out=[$o]" }
    Write-Host ("smoke: ok " + $label + " rc=" + $rc)
    return $o
}
foreach ($t in $ToolList) {
    if ($t -eq "install") { continue }
    $exe = Join-Path $OutFull ("blood-forge-" + $t + ".exe")
    $h = Smoke-Run $exe "$t --help" @("--help") 0
    if ($h -notmatch ("blood-forge-" + $t)) { throw "smoke FAILED: $t --help must name blood-forge-$t : [$h]" }
    Smoke-Run $exe "$t no-args" @() 2 | Out-Null
    Smoke-Run $exe "$t serve-refused" @("serve") 2 | Out-Null
    Smoke-Run $exe "$t exec-refused" @("exec","--ops","-") 2 | Out-Null
}
$forgeExe = Join-Path $OutFull "blood-forge.exe"
if (Test-Path -LiteralPath $forgeExe) {
    $h = Smoke-Run $forgeExe "blood-forge --help" @("--help") 0
    if ($h -notmatch "blood-forge") { throw "smoke FAILED: blood-forge --help must name blood-forge : [$h]" }
    Smoke-Run $forgeExe "blood-forge no-args" @() 2 | Out-Null
}
$readExe = Join-Path $OutFull "blood-forge-read.exe"
$writeExe = Join-Path $OutFull "blood-forge-write.exe"
$regexExe = Join-Path $OutFull "blood-forge-regex.exe"
$globExe = Join-Path $OutFull "blood-forge-glob.exe"
if (Test-Path -LiteralPath $readExe) {
    $f = Join-Path $SmokeWork "t.txt"
    Set-Content -LiteralPath $f -Value "hello needle" -Encoding utf8 -NoNewline
    Smoke-Run $readExe "read ok" @("read", $f) 0 | Out-Null
    Smoke-Run $readExe "read foreign replace rc2" @("replace", $f, "a", "b") 2 | Out-Null
}
if (Test-Path -LiteralPath $writeExe) {
    $w = Join-Path $SmokeWork "w.txt"
    Set-Content -LiteralPath $w -Value "hello world" -Encoding utf8 -NoNewline
    Smoke-Run $writeExe "write replace" @("replace", $w, "world", "WORLD", "--no-backup") 0 | Out-Null
    $got = Get-Content -LiteralPath $w -Raw
    if ($got -ne "hello WORLD") { throw "smoke FAILED: write replace bytes [$got]" }
    $a = Join-Path $SmokeWork "a.txt"; $b = Join-Path $SmokeWork "b.txt"
    Set-Content -LiteralPath $a -Value "alpha one" -Encoding utf8 -NoNewline
    Set-Content -LiteralPath $b -Value "beta two" -Encoding utf8 -NoNewline
    $pa = $a -replace '\\','/'; $pb = $b -replace '\\','/'
    $payload = '{"mode":"sequential","dry_run":false,"ops":[{"op":"replace","path":"' + $pa + '","old":"alpha","new":"ALPHA","count":"1"},{"op":"replace","path":"' + $pb + '","old":"beta","new":"BETA","count":"1"}]}'
    $ops = Join-Path $SmokeWork "ops.json"
    Set-Content -LiteralPath $ops -Value $payload -Encoding utf8 -NoNewline
    Smoke-Run $writeExe "write batch 2ops/2files" @("batch","--ops",$ops,"--no-backup","--no-fsync") 0 | Out-Null
    if ((Get-Content -LiteralPath $a -Raw) -ne "ALPHA one") { throw "smoke FAILED: batch a.txt" }
    if ((Get-Content -LiteralPath $b -Raw) -ne "BETA two") { throw "smoke FAILED: batch b.txt" }
}
if (Test-Path -LiteralPath $regexExe) {
    $f = Join-Path $SmokeWork "t.txt"
    Smoke-Run $regexExe "regex grep" @("grep", "needle", $f) 0 | Out-Null
}
if (Test-Path -LiteralPath $globExe) {
    Smoke-Run $globExe "glob *.txt" @("glob", "*.txt", ("--root=" + $SmokeWork)) 0 | Out-Null
}
$installExe = Join-Path $OutFull "blood-forge-install.exe"
if (Test-Path -LiteralPath $installExe) {
    $h = Smoke-Run $installExe "blood-forge-install --help" @("--help") 0
    if ($h -notmatch "blood-forge-install") { throw "smoke FAILED: blood-forge-install --help must name blood-forge-install : [$h]" }
    Smoke-Run $installExe "blood-forge-install unknown-flag" @("--nope") 2 | Out-Null
    Smoke-Run $installExe "blood-forge-install serve-refused" @("serve") 2 | Out-Null
    $allFive = $true
    foreach ($n in @("blood-forge.exe","blood-forge-read.exe","blood-forge-write.exe","blood-forge-regex.exe","blood-forge-glob.exe")) {
        if (-not (Test-Path -LiteralPath (Join-Path $OutFull $n))) { $allFive = $false }
    }
    if ($allFive) {
        $instHome = Join-Path $SmokeWork "install-home"
        $instBin = Join-Path $SmokeWork "install-bin"
        $dh = Smoke-Run $installExe "blood-forge-install dry-run" @("--dry-run","--home",$instHome,"--bin-dir",$instBin,"--source",$OutFull,"--agents") 0
        if ($dh -notmatch "would install binary") { throw "smoke FAILED: installer dry-run must preview binary installs : [$dh]" }
        if ((Test-Path -LiteralPath $instHome) -or (Test-Path -LiteralPath $instBin)) { throw "smoke FAILED: installer dry-run wrote to $instHome or $instBin" }
    } else {
        Write-Host "smoke: skip installer dry-run (not all 5 source binaries present in $OutFull)"
    }
}
Write-Output "smoke: per-tool ok"

exit 0
