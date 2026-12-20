# Online physical backup; one instance, no application worker operations.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$mutex = New-Object Threading.Mutex($false, 'Local\GiftRadarPhysicalBackup')
$owned = $false
$uploadMutex = New-Object Threading.Mutex($false, 'Local\GiftRadarOffsiteBackup')
$uploadOwned = $false
try {
    try { $owned = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { exit 0 }
    Set-Location -LiteralPath $rootPath
    & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'backup-physical.py')
    if ($LASTEXITCODE -ne 0) { throw 'Physical backup failed; no completion receipt.' }
    $latest = Get-ChildItem -LiteralPath (Join-Path $rootPath '.local-runtime\physical-backups') -Directory |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'COMPLETE.json') } |
        Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { throw 'No completed physical backup' }
    try { $uploadOwned = $uploadMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $uploadOwned = $true }
    if (-not $uploadOwned) { Write-Output 'RECOVERY_QUEUED_FOR_MAINTENANCE'; exit 0 }
    & (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'verify-physical-backup.py') $latest.Name --cleanup
    if ($LASTEXITCODE -ne 0) { throw 'Physical recovery drill failed; no WAL retention advance' }

} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    if ($uploadOwned) { $uploadMutex.ReleaseMutex() }
    $uploadMutex.Dispose()
}
