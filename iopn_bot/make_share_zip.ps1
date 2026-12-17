# Create a distribution zip WITHOUT any private data.
# Run from the iopn_bot folder:  .\make_share_zip.ps1
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$out = Join-Path (Split-Path $PSScriptRoot -Parent) "iopn_bot_share.zip"
if (Test-Path $out) { Remove-Item $out -Force }

# Folders to exclude entirely (checked recursively on any path segment)
$excludeDirs = @(
    "data", "logs", "hars", "_analysis", ".idea", ".venv", "__pycache__"
)
# File names / patterns to exclude
$excludeFiles = @(
    "wallets.local.txt", "proxies.local.txt", "answers.local.txt",
    ".env", "*.pyc", "*.db", "*.db-journal", "*.db-wal", "*.db-shm",
    "*.har", "_audit_zip.ps1"
)

$root = $PSScriptRoot

# Build a clean staging copy first (robocopy handles recursion + excludes reliably)
$stage = Join-Path $env:TEMP ("iopn_bot_share_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $stage | Out-Null

$xdArgs = @()
foreach ($d in $excludeDirs) { $xdArgs += "/XD"; $xdArgs += $d }
$xfArgs = @()
foreach ($f in $excludeFiles) { $xfArgs += "/XF"; $xfArgs += $f }

& robocopy $root $stage /E /NFL /NDL /NJH /NJS /NP @xdArgs @xfArgs | Out-Null
# robocopy exit codes 0-7 mean success; anything >=8 is a failure
if ($LASTEXITCODE -ge 8) {
    Write-Host ("[ERROR] robocopy failed with code " + $LASTEXITCODE) -ForegroundColor Red
    exit 1
}

Write-Host "Packing (staged copy):" -ForegroundColor Cyan
Get-ChildItem -Path $stage -Force | ForEach-Object { Write-Host ("  " + $_.Name) }

Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $out -Force
Remove-Item -Recurse -Force $stage

# sanity check
$size = (Get-Item $out).Length / 1MB
Write-Host ("`nCreated: {0}  ({1:N1} MB)" -f $out, $size) -ForegroundColor Green
Write-Host "Open that zip and verify: no wallets.local.txt, no data/, no hars/." -ForegroundColor Yellow
