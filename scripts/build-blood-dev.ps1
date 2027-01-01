<#
.SYNOPSIS
Builds the six blood-forge binaries with the patched dev toolchain
(installer blood-forge-install.exe built unconditionally alongside the
five tools: this script has no -Tools selector, every run builds all)
(toolchain\build-toolchain.ps1 output) into blood\dist (gitignored).

.DESCRIPTION
Dev std renamed std.tasks.PoolTasks to std.tasks.Tasks.Live, so this script
stages blood\*.blood into OutDir\src-stage and renames the layer in the
STAGED copies only; the committed source stays buildable with released
blood 0.0.30 via scripts\build-blood.ps1. Builds use
--release --opt 3 --lto thin with BLOOD_STD_STORE pointing at the patched
compiler's store, then smoke-tests via build-blood.ps1 -SmokeOnly.
#>
[CmdletBinding()]
param(
    [string]$OutDir = '',
    [string]$Compiler = 'S:\artifacts\blood-dev-mt\blood-dev-mt.exe',
    [string]$StdStore = 'S:\artifacts\blood-dev-mt\std-store',
    [switch]$SkipSmoke
)
$ErrorActionPreference = 'Stop'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if ([string]::IsNullOrWhiteSpace($OutDir)) { $OutDir = Join-Path $Repo 'blood\dist' }
$OutFull = [System.IO.Path]::GetFullPath($OutDir)
$BloodDir = [System.IO.Path]::GetFullPath((Join-Path $Repo 'blood'))
if ($OutFull -ieq $BloodDir) { throw 'Refusing to write binaries into the tracked source dir.' }
if (-not (Test-Path $Compiler)) { throw "Patched compiler not found at '$Compiler'. Run toolchain\build-toolchain.ps1 first." }
if (-not (Test-Path $StdStore)) { throw "Std-store not found at '$StdStore'. Run toolchain\build-toolchain.ps1 first." }
New-Item -ItemType Directory -Force $OutFull | Out-Null
$Stage = Join-Path $OutFull 'src-stage'
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory -Force $Stage | Out-Null
foreach ($f in (Get-ChildItem (Join-Path $Repo 'blood') -Filter *.blood -File)) {
    $t = Get-Content $f.FullName -Raw
    $t2 = $t -replace 'std\.tasks\.PoolTasks', 'std.tasks.Tasks.Live'
    Set-Content (Join-Path $Stage $f.Name) $t2
}
$env:BLOOD_STD_STORE = (Resolve-Path $StdStore).Path
Push-Location $Stage
try {
    foreach ($t in @('read','write','regex','glob')) {
        $out = Join-Path $OutFull "blood-forge-$t.exe"
        Write-Output "dev-build: bloodforge.$t.main -> $out"
        & $Compiler build "bloodforge.$t.main" -o $out --release --opt 3 --lto thin 2>&1 | Select-Object -Last 3
        if ($LASTEXITCODE -ne 0) { throw "build $t failed" }
    }
    $forgeOut = Join-Path $OutFull 'blood-forge.exe'
    & $Compiler build 'bloodforge.forge.main' -o $forgeOut --release --opt 3 --lto thin 2>&1 | Select-Object -Last 3
    if ($LASTEXITCODE -ne 0) { throw 'build forge failed' }
    $installOut = Join-Path $OutFull 'blood-forge-install.exe'
    & $Compiler build 'bloodforge.install.main' -o $installOut --release --opt 3 --lto thin 2>&1 | Select-Object -Last 3
    if ($LASTEXITCODE -ne 0) { throw 'build install failed' }
} finally { Pop-Location }
& $Compiler --version
Get-ChildItem (Join-Path $OutFull 'blood-forge*.exe') | Select-Object Name, Length | Format-Table -AutoSize | Out-String | Write-Output
if (-not $SkipSmoke) {
    & (Join-Path $PSScriptRoot 'build-blood.ps1') -SmokeOnly -OutDir $OutFull
    if ($LASTEXITCODE -ne 0) { throw 'smoke failed' }
}
