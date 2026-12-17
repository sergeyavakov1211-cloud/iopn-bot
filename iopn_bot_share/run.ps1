# IOPN Bot — one-click launcher for Windows PowerShell.
# Usage:  .\run.ps1    (from the iopn_bot folder)

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

function Find-Python {
    foreach ($cmd in @("py", "python3", "python")) {
        $p = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($p) { return $p.Source }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Host "[ERROR] Python not found in PATH." -ForegroundColor Red
    Write-Host "Install Python 3.10+ from https://www.python.org/downloads/windows/"
    Write-Host "Make sure 'Add Python to PATH' is checked during install."
    Read-Host "Press Enter to exit"
    exit 1
}

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPy)) {
    Write-Host "[setup] Creating virtual environment..." -ForegroundColor Cyan
    if ($python -like "*py.exe") {
        & $python -3 -m venv .venv
    } else {
        & $python -m venv .venv
    }
}

$stamp = Join-Path $PSScriptRoot ".venv\.deps-installed"
$needInstall = $true
if (Test-Path $stamp) {
    $reqTime   = (Get-Item "requirements.txt").LastWriteTimeUtc
    $stampTime = (Get-Item $stamp).LastWriteTimeUtc
    if ($reqTime -le $stampTime) { $needInstall = $false }
}
if ($needInstall) {
    Write-Host "[setup] Installing dependencies..." -ForegroundColor Cyan
    & $venvPy -m pip install --upgrade pip | Out-Null
    & $venvPy -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] pip install failed." -ForegroundColor Red
        Read-Host "Press Enter to exit"
        exit 1
    }
    "ok" | Set-Content -Path $stamp -NoNewline
}

Write-Host "[run] Starting IOPN Bot..." -ForegroundColor Green
& $venvPy app.py
$rc = $LASTEXITCODE
if ($rc -ne 0) {
    Write-Host ""
    Write-Host "[WARN] App exited with code $rc." -ForegroundColor Yellow
    Read-Host "Press Enter to exit"
}
