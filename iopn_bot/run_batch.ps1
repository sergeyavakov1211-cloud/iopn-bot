# Headless batch: 500 wallets, all quizzes + smart swap
# 1) Put your master password in master.txt (one line) OR set $env:MASTER_PASSWORD
# 2) Run:  .\run_batch.ps1

Set-Location $PSScriptRoot

if (-not $env:MASTER_PASSWORD -and -not (Test-Path "master.txt")) {
    Write-Error "Create master.txt with your master password, or set MASTER_PASSWORD"
    exit 1
}

Write-Host "Bootstrap import + bind..."
.\.venv\Scripts\python.exe run_cli.py --bootstrap --require-proxy --no-telegram --workers 3 --limit 500
