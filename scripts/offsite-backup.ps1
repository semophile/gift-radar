# Backup-only uploader. Never starts collectors or removes history/backups.
param([switch]$WalOnly)
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$mutexName = 'Local\GiftRadarOffsiteBackup'
# One shared uploader lock protects remote disk reservations.
$mutex = New-Object Threading.Mutex($false, $mutexName)
$owned = $false
try {
    try { $owned = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { exit 0 }
    Set-Location -LiteralPath $rootPath
    $arguments = @((Join-Path $PSScriptRoot 'offsite-backup.py'))
    if ($WalOnly) { $arguments += '--wal-only' }
    $logName = 'offsite-last-run.log'
    if ($WalOnly) { $logName = 'offsite-wal-last-run.log' }
    $logPath = Join-Path $rootPath ('.local-runtime\' + $logName)
    # PowerShell 5.1 must retain sanitized Python stderr even on failure.
    $ErrorActionPreference = 'Continue'
    & (Join-Path $rootPath '.venv\Scripts\python.exe') -u @arguments *> $logPath
    $uploadExitCode = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($uploadExitCode -ne 0) { throw 'Offsite backup failed; see safe receipt.' }
    & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'verify-offsite-chain.py') *>> $logPath
    if ($LASTEXITCODE -ne 0) { throw 'Offsite recovery chain check failed.' }
} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
