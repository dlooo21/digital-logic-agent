# Assemble an offline All-in-One Complete Edition directory (App + Strata Runtime + Official Qwen4 Weights)
# Safety hardened (P0-C): validates output boundary, prevents source/target overlap, excludes private data/logs,
# and bundles LICENSE + THIRD_PARTY_NOTICES.md + PRIVACY.md with a SHA-256 manifest.
param(
    [Parameter(Mandatory=$true)][string]$AppDistDir,
    [Parameter(Mandatory=$true)][string]$StrataRuntimeDir,
    [Parameter(Mandatory=$true)][string]$ModelWeightsDir,
    [string]$OutDir = ".\dist\DigitalLogicAgent-Complete"
)
$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

$srcApp = (Resolve-Path $AppDistDir).Path
$srcStrata = (Resolve-Path $StrataRuntimeDir).Path
$srcModels = (Resolve-Path $ModelWeightsDir).Path
$resolvedOut = [System.IO.Path]::GetFullPath($OutDir)

# Guard against dangerous OutDir targets (drive root, home directory, or overlapping inputs)
$leaf = Split-Path -Leaf $resolvedOut
if ([string]::IsNullOrWhiteSpace($leaf) -or $leaf -notlike "DigitalLogicAgent*") {
    throw "Safety guard: OutDir leaf name must start with 'DigitalLogicAgent' (got: $resolvedOut)"
}
foreach ($srcDir in @($srcApp, $srcStrata, $srcModels, $RepoRoot)) {
    if ($resolvedOut -eq $srcDir -or $srcDir.StartsWith($resolvedOut + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Safety guard: OutDir ($resolvedOut) overlaps source directory ($srcDir)"
    }
}

if (Test-Path $resolvedOut) { Remove-Item $resolvedOut -Recurse -Force }
New-Item -ItemType Directory -Path $resolvedOut -Force | Out-Null

function Copy-FilteredTree([string]$Source, [string]$Dest) {
    $excludeDirs = @("outputs", "data", ".git", "__pycache__", "rollback", "sessions", "attachments")
    $excludeExt = @(".log", ".tmp", ".bak")
    Get-ChildItem -Path $Source -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($Source.Length + 1)
        $parts = $rel -split '[\\/]'
        foreach ($p in $parts[0..([Math]::Max(0, $parts.Length - 2))]) {
            if ($excludeDirs -contains $p.ToLowerInvariant()) { return }
        }
        if ($excludeExt -contains $_.Extension.ToLowerInvariant()) { return }
        $target = Join-Path $Dest $rel
        New-Item -ItemType Directory -Path (Split-Path $target) -Force | Out-Null
        Copy-Item $_.FullName $target -Force
    }
}

Copy-FilteredTree $srcApp $resolvedOut
Copy-FilteredTree $srcStrata (Join-Path $resolvedOut "strata")
Copy-FilteredTree $srcModels (Join-Path $resolvedOut "models")
foreach ($doc in @("LICENSE", "THIRD_PARTY_NOTICES.md", "PRIVACY.md")) {
    $dp = Join-Path $RepoRoot $doc
    if (Test-Path $dp) { Copy-Item $dp (Join-Path $resolvedOut $doc) -Force }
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
