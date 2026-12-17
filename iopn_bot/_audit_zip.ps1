Add-Type -AssemblyName System.IO.Compression.FileSystem
$zipPath = "D:\iopn\iopn_bot_share.zip"
$z = [System.IO.Compression.ZipFile]::OpenRead($zipPath)
$names = $z.Entries | ForEach-Object { $_.FullName }
$z.Dispose()
Write-Host ("Total entries: " + $names.Count)
$bad = $names | Where-Object {
    $_ -match '(\.db$|\.har$|\.local\.txt$|/logs/|/data/|/_analysis/|/hars/|/\.venv/|^\.env$)'
}
if ($bad) {
    Write-Host "LEAK DETECTED:"
    $bad | ForEach-Object { Write-Host ("  " + $_) }
} else {
    Write-Host "Clean - no private data in archive."
}
Write-Host "root-level entries:"
$names | Where-Object { $_ -notmatch '/' } | Sort-Object
