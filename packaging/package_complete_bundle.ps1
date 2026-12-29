# Assemble an offline All-in-One Complete Edition directory (App + Strata Runtime + Official Qwen4 Weights)
# Safety hardened: restricts OutDir to <repo>\dist\DigitalLogicAgent*, checks bidirectional overlap & reparse
# points, refuses to overwrite directories without our bundle marker, excludes private configs/backups/logs,
# and generates a clean portable desktop_config.json + SHA-256 manifest.
param(
    [Parameter(Mandatory=$true)][string]$AppDistDir,
    [Parameter(Mandatory=$true)][string]$StrataRuntimeDir,
    [Parameter(Mandatory=$true)][string]$ModelWeightsDir,
    [string]$OutDir = ".\dist\DigitalLogicAgent-Complete"
)
$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$DistRoot = [System.IO.Path]::GetFullPath((Join-Path $RepoRoot "dist"))

$srcApp = (Resolve-Path $AppDistDir).Path
$srcStrata = (Resolve-Path $StrataRuntimeDir).Path
$srcModels = (Resolve-Path $ModelWeightsDir).Path
$resolvedOut = [System.IO.Path]::GetFullPath($OutDir)

# Guard 1: OutDir MUST be a direct child of <repo>\dist\ named DigitalLogicAgent*
$leaf = Split-Path -Leaf $resolvedOut
$parentDir = Split-Path -Parent $resolvedOut
if ([string]::IsNullOrWhiteSpace($leaf) -or $leaf -notlike "DigitalLogicAgent*" -or ($parentDir.TrimEnd('\','/') -ne $DistRoot.TrimEnd('\','/'))) {
    throw "Safety guard: OutDir must be inside $DistRoot with name starting with 'DigitalLogicAgent' (got: $resolvedOut)"
}
# Guard 2: Bidirectional source/target overlap check
$sep = [IO.Path]::DirectorySeparatorChar
foreach ($srcDir in @($srcApp, $srcStrata, $srcModels, $RepoRoot)) {
    $normSrc = $srcDir.TrimEnd('\', '/')
    $normOut = $resolvedOut.TrimEnd('\', '/')
    if ($normOut -eq $normSrc -or $normSrc.StartsWith($normOut + $sep, [StringComparison]::OrdinalIgnoreCase) -or ($srcDir -ne $RepoRoot -and $normOut.StartsWith($normSrc + $sep, [StringComparison]::OrdinalIgnoreCase))) {
        throw "Safety guard: OutDir ($resolvedOut) overlaps source directory ($srcDir)"
    }
}
# Guard 3: Refuse to delete existing directory unless it is NOT a symlink/reparse point AND bears our bundle marker
$markerName = ".dla-complete-bundle.marker"
if (Test-Path $resolvedOut) {
    $item = Get-Item -LiteralPath $resolvedOut -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Safety guard: Refusing to delete reparse point/symlink at $resolvedOut"
    }
    if (-not (Test-Path (Join-Path $resolvedOut $markerName))) {
        throw "Safety guard: Refusing to overwrite existing directory without $markerName ($resolvedOut)"
    }
    Remove-Item -LiteralPath $resolvedOut -Recurse -Force
}
New-Item -ItemType Directory -Path $resolvedOut -Force | Out-Null
Set-Content -LiteralPath (Join-Path $resolvedOut $markerName) -Value "DigitalLogicAgent-Complete" -Encoding utf8NoBOM

function Copy-FilteredTree([string]$Source, [string]$Dest) {
    $excludeDirs = @("outputs", "data", "state", ".git", "__pycache__", "rollback", "sessions", "attachments")
    $excludeFiles = @("desktop_config.json", ".strata_lease.json", ".env", "settings.json")
    $excludeExt = @(".log", ".tmp", ".bak", ".lnk", ".last_good")
    Get-ChildItem -Path $Source -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($Source.Length + 1)
        $parts = $rel -split '[\\/]'
        if ($parts.Length -gt 1) {
            foreach ($p in $parts[0..($parts.Length - 2)]) {
                if ($excludeDirs -contains $p.ToLowerInvariant()) { return }
            }
        }
        $lowerName = $_.Name.ToLowerInvariant()
        if ($excludeFiles -contains $lowerName) { return }
        if ($lowerName.StartsWith(".env.")) { return }
        if ($lowerName -like "server*.json*" -and $lowerName -notlike "*example*" -and $lowerName -notlike "*template*") { return }
        if ($excludeExt -contains $_.Extension.ToLowerInvariant()) { return }
        $target = Join-Path $Dest $rel
        New-Item -ItemType Directory -Path (Split-Path $target) -Force | Out-Null
        Copy-Item $_.FullName $target -Force
    }
}

Copy-FilteredTree $srcApp $resolvedOut
Copy-FilteredTree $srcStrata (Join-Path $resolvedOut "strata")
Copy-FilteredTree $srcModels (Join-Path $resolvedOut "models")
foreach ($doc in @("LICENSE", "THIRD_PARTY_NOTICES.md")) {
    $dp = Join-Path $RepoRoot $doc
    if (Test-Path $dp) { Copy-Item $dp (Join-Path $resolvedOut $doc) -Force }
}

# Generate clean portable sidecar config if a bundled Strata launcher exists
$portableLauncher = Get-ChildItem -Path (Join-Path $resolvedOut "strata") -Filter "*.cmd" -File -ErrorAction SilentlyContinue | Select-Object -First 1
if ($portableLauncher) {
    $relLauncher = $portableLauncher.FullName.Substring($resolvedOut.Length + 1).Replace('\', '/')
    $sidecarObj = @{
        auto_start_strata = $true
        managed_strata_cmd = $relLauncher
        managed_strata_profile = "128k"
    }
    $sidecarObj | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $resolvedOut "desktop_config.json") -Encoding utf8NoBOM
}

$manifest = @{
    bundle = "DigitalLogicAgent-Complete"
    created_at = (Get-Date).ToString("o")
    files = @()
}
Get-ChildItem -Path $resolvedOut -File -Recurse | ForEach-Object {
    $rel = $_.FullName.Substring($resolvedOut.Length + 1).Replace('\', '/')
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
    $manifest.files += @{ path = $rel; size = $_.Length; sha256 = $hash }
}
$manifest | ConvertTo-Json -Depth 5 | Set-Content (Join-Path $resolvedOut "manifest.json") -Encoding utf8NoBOM
Write-Host "[OK] Assembled safe Complete Edition bundle at $resolvedOut with SHA-256 manifest.json"
