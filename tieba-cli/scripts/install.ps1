# Install: create .venv, install dependencies, generate tieba.cmd launcher.
# No build backend and no uv required.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [-Mirror] [-Force]
param(
    [switch]$Mirror,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root ".venv"
$python = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "creating venv .venv ..."
    python -m venv $venv
}

# Skip pip when dependencies are already importable (avoids a long network wait).
$null = & $python -c "import httpx, aiotieba, click" 2>&1
$ready = $LASTEXITCODE -eq 0

if ($Force -or -not $ready) {
    $pipArgs = @("-m", "pip", "install", "--disable-pip-version-check", "--no-input", "-r", (Join-Path $root "requirements.txt"))
    if ($Mirror) { $pipArgs += @("-i", "https://pypi.tuna.tsinghua.edu.cn/simple") }
    Write-Host "installing dependencies (first run may take minutes) ..."
    & $python @pipArgs
    if ($LASTEXITCODE -ne 0) { throw "pip install failed; retry with -Mirror" }
} else {
    Write-Host "dependencies already present, skipping pip."
}

$launcher = Join-Path $root "tieba.cmd"
$launcherLines = @(
    '@echo off',
    'set "PYTHONPATH=%~dp0src"',
    'set "PYTHONUTF8=1"',
    '"%~dp0.venv\Scripts\python.exe" -m tieba_cli.cli %*'
)
Set-Content -Path $launcher -Value $launcherLines -Encoding ASCII

Write-Host ""
Write-Host "done. CLI launcher: $launcher"
Write-Host "usage: .\tieba.cmd --help"
Write-Host "console script: pip install -e .  (then run: tieba --help)"
