<#
.SYNOPSIS
Builds the patched Blood dev toolchain used for the canonical bench binaries:
upstream anomalyco/blood at a pinned commit + patches/*.patch (static CRT link
+ minimal Windows entry; see toolchain/README.md).

.DESCRIPTION
Steps (Windows bootstrap, per upstream docs/windows-bootstrap.md):
  1. Clone (or reuse) the upstream checkout under OutDir\src at the pinned commit.
  2. Apply toolchain\patches\*.patch in filename order (idempotent check).
  3. Seed-build the compiler (blood.drive.main) with the installed released blood.
  4. Build a fresh std-store with the patched compiler (store is fingerprint-bound).
  5. Emit OutDir\blood-dev-mt.exe, OutDir\std-store\, OutDir\bin\blood.exe (shim
     copy so bench provenance reports the patched compiler fingerprint).

Recorded fingerprints for commit 39173b2f:
  + 0001:        blood 0.0.30 (#85370822, store vintage #2e62482c)
  + 0001 + 0002: blood 0.0.30 (#5d27ccc9, store vintage #2e62482c)
That build took ~5 min (compiler) + ~15 s (std-store) on NECESSE.
#>
[CmdletBinding()]
param(
    [string]$OutDir = 'S:\artifacts\blood-dev-mt',
    [string]$SeedBlood = '',
    [string]$UpstreamCommit = '39173b2f35a9a2afc9846763cb263cc5e610d84d'
)
$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($SeedBlood)) {
    $localBlood = Join-Path $env:LOCALAPPDATA 'Programs\Blood\bin\blood.exe'
    if (Test-Path -LiteralPath $localBlood) {
        $SeedBlood = $localBlood
    } else {
        $onPath = Get-Command blood.exe -ErrorAction SilentlyContinue
        if ($onPath) { $SeedBlood = $onPath.Source }
    }
}
if ([string]::IsNullOrWhiteSpace($SeedBlood) -or -not (Test-Path -LiteralPath $SeedBlood)) {
    throw "Seed blood.exe not found. Pass -SeedBlood <path> or install blood 0.0.30."
}
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Src = Join-Path $OutDir 'src'
New-Item -ItemType Directory -Force $OutDir | Out-Null
if (-not (Test-Path (Join-Path $Src '.git'))) {
    if (Test-Path $Src) { throw "OutDir src exists but is not a git clone: $Src" }
    git clone -c core.autocrlf=false -c core.eol=lf -c core.symlinks=false https://github.com/anomalyco/blood.git $Src
    if ($LASTEXITCODE -ne 0) { throw 'clone failed' }
}
Push-Location $Src
try {
    git checkout $UpstreamCommit 2>&1 | Select-Object -Last 3
    if ($LASTEXITCODE -ne 0) { throw 'checkout failed' }
    foreach ($patch in (Get-ChildItem (Join-Path $Repo 'toolchain\patches\*.patch') | Sort-Object Name)) {
        git apply --check $patch.FullName 2>$null
        if ($LASTEXITCODE -eq 0) { git apply $patch.FullName; Write-Output "applied $($patch.Name)" }
        else { Write-Output "already applied (or rejected): $($patch.Name)" }
    }
    git diff --stat
    & $SeedBlood load --stage-only . 2>&1 | Select-Object -Last 5
    $compilerOut = Join-Path $OutDir 'blood-dev-mt.exe'
    & $SeedBlood build blood.drive.main -o $compilerOut 2>&1 | Select-Object -Last 5
    if ($LASTEXITCODE -ne 0) { throw 'seed compiler build failed' }
    $store = Join-Path $OutDir 'std-store'
    if (Test-Path $store) { Remove-Item $store -Recurse -Force }
    & $compilerOut build --std-store $store 2>&1 | Select-Object -Last 5
    if ($LASTEXITCODE -ne 0) { throw 'std-store build failed' }
    New-Item -ItemType Directory -Force (Join-Path $OutDir 'bin') | Out-Null
    Copy-Item $compilerOut (Join-Path $OutDir 'bin\blood.exe') -Force
    & $compilerOut --version
    Write-Output "toolchain: $compilerOut"
    Write-Output "std-store: $store"
} finally { Pop-Location }
