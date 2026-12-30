# Build standalone Windows x64 Desktop Application (DigitalLogicAgent.exe)
# Usage: pwsh -File packaging/build_windows.ps1 [-OneFile] [-PythonExe <path>]
param(
    [switch]$OneFile,
    [string]$PythonExe = ""
)
$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $RepoRoot
try {
    $py = if ($PythonExe) { $PythonExe } elseif ($env:BUILD_PYTHON) { $env:BUILD_PYTHON } else { "python" }
    $modeFlag = if ($OneFile) { "--onefile" } else { "--onedir" }
    & $py -m PyInstaller `
        --noconfirm `
        --clean `
        --windowed `
        $modeFlag `
        --name "DigitalLogicAgent" `
        --add-data "web/index.html;web" `
        --add-data "LICENSE;." `
        --add-data "THIRD_PARTY_NOTICES.md;." `
        --collect-all "webview" `
        --collect-all "pythonnet" `
        --collect-all "clr_loader" `
        --hidden-import "webview" `
        --hidden-import "clr" `
        --hidden-import "chips" `
        --hidden-import "simulator" `
        --hidden-import "logic_verifier" `
        --hidden-import "comb_synth" `
        --hidden-import "design_blocks" `
        --hidden-import "msi_synth" `
        --hidden-import "selector_synth" `
        --hidden-import "seq_synth" `
        --hidden-import "netlist_analysis" `
        --hidden-import "structural_verilog" `
        --hidden-import "verilog_cross_sim" `
        --hidden-import "svg_renderer" `
        --hidden-import "prompts" `
        --hidden-import "user_store" `
        --hidden-import "runtime_config" `
        desktop_app.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }
    $exe = if ($OneFile) { "$RepoRoot\dist\DigitalLogicAgent.exe" } else { "$RepoRoot\dist\DigitalLogicAgent\DigitalLogicAgent.exe" }
    $check = Start-Process -FilePath $exe -ArgumentList '--check-runtime' -WindowStyle Hidden -PassThru
    if (-not $check.WaitForExit(60000)) {
        if (-not $check.HasExited -and $check.Path -eq $exe) { Stop-Process -InputObject $check }
        throw "Desktop runtime check timed out"
    }
    if ($check.ExitCode -ne 0) { throw "Desktop runtime check failed (TLS, webview or assets): $($check.ExitCode)" }
    Write-Host "[OK] Built and checked $exe"
} finally {
    Pop-Location
}
