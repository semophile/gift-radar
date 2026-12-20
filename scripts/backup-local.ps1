# Full local backup only. Does not restart workers or delete backup/history files.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$mutex = New-Object Threading.Mutex($false, 'Local\GiftRadarNativeBackup')
$owned = $false
try {
    try { $owned = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { exit 0 }
    Set-Location -LiteralPath $rootPath
    & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'backup-local.py')
    if ($LASTEXITCODE -ne 0) { throw 'Full local backup failed; inspect safe status.' }
}
finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
