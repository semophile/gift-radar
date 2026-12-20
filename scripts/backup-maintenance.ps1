# Backup maintenance only; never touches application processes.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$mutex = New-Object Threading.Mutex($false, 'Local\GiftRadarBackupMaintenance')
$owned = $false
$uploadMutex = New-Object Threading.Mutex($false, 'Local\GiftRadarOffsiteBackup')
$uploadOwned = $false
try {
    try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { exit 0 }
    & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'backup-maintenance.py') --status-only *> (Join-Path $rootPath '.local-runtime\disk-health-last.log')
    try { $uploadOwned = $uploadMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $uploadOwned = $true }
    if (-not $uploadOwned) { exit 0 }
    Set-Location -LiteralPath $rootPath
    # Pick up a completed backup even if the original producer was interrupted.
    $physicalMutex = New-Object Threading.Mutex($false, 'Local\GiftRadarPhysicalBackup')
    $physicalOwned = $false
    try {
        try { $physicalOwned = $physicalMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $physicalOwned = $true }
        if ($physicalOwned) {
            & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'backup-maintenance.py') --cleanup-staging *> (Join-Path $rootPath '.local-runtime\backup-staging-cleanup.log')
            $unverified = Get-ChildItem -LiteralPath (Join-Path $rootPath '.local-runtime\physical-backups') -Directory |
                Where-Object { (Test-Path -LiteralPath (Join-Path $_.FullName 'COMPLETE.json')) -and -not (Test-Path -LiteralPath (Join-Path $_.FullName 'RESTORE-VERIFIED.json')) -and -not (Test-Path -LiteralPath (Join-Path $_.FullName 'RESTORE-FAILED.json')) } |
                Sort-Object Name -Descending | Select-Object -First 1
            if ($unverified) {
                & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'verify-physical-backup.py') $unverified.Name --cleanup *> (Join-Path $rootPath '.local-runtime\backup-recovery-last.log')
            }
        }
    } finally {
        if ($physicalOwned) {
            & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'backup-maintenance.py') --cleanup-staging *> (Join-Path $rootPath '.local-runtime\backup-staging-cleanup.log')
            $physicalMutex.ReleaseMutex()
        }
        $physicalMutex.Dispose()
    }

    & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'backup-maintenance.py') --apply --remote-retention *> (Join-Path $rootPath '.local-runtime\backup-maintenance.log')
    if ($LASTEXITCODE -ne 0) { throw 'Backup maintenance failed' }
} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    if ($uploadOwned) { $uploadMutex.ReleaseMutex() }
    $uploadMutex.Dispose()
}
