# install-to-tools.ps1 - sync forgers build outputs into a tools directory.
# Copies the 4 Rust exes (rust/dist/editrs-*.exe), the 4 Go exes
# (go/dist/edit-*.exe), the 5 Blood exes (blood/dist/blood-forge*.exe), the
# Python shims (python/edit-*.py) and forgers_pkg (python/forgers_pkg/*.py).
# Pass -TargetDir "$env:USERPROFILE\.config\muse\_tools\forgers" for the
# single harness home holding all 17 tool files.
# Refuses (exit 1) before touching the target if any source is missing or
# empty (forgers_pkg/__init__.py may be empty). Idempotent: same-name destinations are overwritten. Prints a
# per-file SHA256 source==dest table. Never writes outside -TargetDir.
[CmdletBinding()]
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE ".config\muse\_tools"),
    [string]$SourceRoot = ""
)
$ErrorActionPreference = "Stop"

function Get-Sha256([string]$Path) {
    $s = [System.Security.Cryptography.SHA256]::Create()
    try {
        $fs = [System.IO.File]::OpenRead($Path)
        try { return ([BitConverter]::ToString($s.ComputeHash($fs))).Replace("-", "") }
        finally { $fs.Dispose() }
    } finally { $s.Dispose() }
}

if (-not $SourceRoot) {
    $scriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
    $SourceRoot = Split-Path $scriptDir -Parent
}

$rustExes = @("editrs-read.exe", "editrs-write.exe", "editrs-regex.exe", "editrs-glob.exe")
$goExes   = @("edit-read.exe", "edit-write.exe", "edit-regex.exe", "edit-glob.exe")
$bloodExes = @("blood-forge.exe", "blood-forge-read.exe", "blood-forge-write.exe", "blood-forge-regex.exe", "blood-forge-glob.exe")
$pyShims  = @("edit-read.py", "edit-write.py", "edit-regex.py", "edit-glob.py")

# Build the source manifest: @{ Src = ...; Rel = relative destination path }
$manifest = @()
foreach ($n in $rustExes) {
    $manifest += @{ Src = (Join-Path $SourceRoot "rust\dist\$n"); Rel = $n }
}
foreach ($n in $goExes) {
    $manifest += @{ Src = (Join-Path $SourceRoot "go\dist\$n"); Rel = $n }
}
foreach ($n in $bloodExes) {
    $manifest += @{ Src = (Join-Path $SourceRoot "blood\dist\$n"); Rel = $n }
}
foreach ($n in $pyShims) {
    $manifest += @{ Src = (Join-Path $SourceRoot "python\$n"); Rel = $n }
}
$pkgDir = Join-Path $SourceRoot "python\forgers_pkg"
if (Test-Path -LiteralPath $pkgDir) {
    foreach ($f in (Get-ChildItem -LiteralPath $pkgDir -File -Filter *.py)) {
        $manifest += @{ Src = $f.FullName; Rel = ("forgers_pkg\" + $f.Name); AllowEmpty = ($f.Name -eq '__init__.py') }
    }
} else {
    $manifest += @{ Src = $pkgDir; Rel = "forgers_pkg" }
}

# Preflight: refuse before creating or touching the target.
$missing = @()
foreach ($m in $manifest) {
    if (-not (Test-Path -LiteralPath $m.Src)) {
        $missing += "MISSING: $($m.Src)"
    } elseif ((-not $m.AllowEmpty) -and ((Get-Item -LiteralPath $m.Src).Length -eq 0)) {
        $missing += "EMPTY: $($m.Src)"
    }
}
if ($missing.Count -gt 0) {
    foreach ($line in $missing) { Write-Host "install-to-tools: $line" }
    Write-Host "install-to-tools: REFUSED - $($missing.Count) source file(s) missing or empty under $SourceRoot; target untouched: $TargetDir"
    Write-Host "install-to-tools: build first (docs/AGENT-GUIDE.md Self-install): rust\dist\editrs-*.exe, go\dist\edit-*.exe, blood\dist\blood-forge-*.exe, python\edit-*.py + python\forgers_pkg\"
    exit 1
}

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
$pkgDest = Join-Path $TargetDir "forgers_pkg"
New-Item -ItemType Directory -Force -Path $pkgDest | Out-Null

foreach ($m in $manifest) {
    $dest = Join-Path $TargetDir $m.Rel
    Copy-Item -LiteralPath $m.Src -Destination $dest -Force
}

$fail = 0
Write-Host ("{0,-22} {1,-18} {2}" -f "FILE", "SHA256", "MATCH")
foreach ($m in $manifest) {
    $dest = Join-Path $TargetDir $m.Rel
    $srcHash = Get-Sha256 $m.Src
    $dstHash = Get-Sha256 $dest
    $match = ($srcHash -eq $dstHash)
    if (-not $match) { $fail++ }
    Write-Host ("{0,-22} {1,-18} {2}" -f $m.Rel, $srcHash.Substring(0, 16), $match)
}
if ($fail -gt 0) {
    Write-Host "install-to-tools: FAILED - $fail file(s) differ after copy"
    exit 1
}
Write-Host "install-to-tools: OK - $($manifest.Count) file(s) synced to $TargetDir"
exit 0