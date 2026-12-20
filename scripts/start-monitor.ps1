# Launcher only: never starts or stops the collector/supervisor.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$watchPath = Join-Path $workspacePath 'watch.ps1'
$shellPath = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
if (-not (Test-Path -LiteralPath $watchPath) -or -not (Test-Path -LiteralPath $shellPath)) {
    throw 'Monitor script or Windows PowerShell is missing.'
}
. $watchPath
$name = Get-GiftRadarMonitorMutexName $workspacePath
$launchLock = New-Object Threading.Mutex($false, ($name + '-Launcher'))
$ownsLaunchLock = $false
function Test-MonitorRunning {
    $probe = New-Object Threading.Mutex($false, $name)
    $acquired = $false
    try {
        try { $acquired = $probe.WaitOne(0) }
        catch [Threading.AbandonedMutexException] { $acquired = $true }
        return (-not $acquired)
    }
    finally {
        if ($acquired) { $probe.ReleaseMutex() }
        $probe.Dispose()
    }
}
try {
    try { $ownsLaunchLock = $launchLock.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $ownsLaunchLock = $true }
    if (-not $ownsLaunchLock -or (Test-MonitorRunning)) { return }
    $arguments = '-NoProfile -NoExit -ExecutionPolicy Bypass -File "' + $watchPath + '"'
    $monitor = Start-Process -FilePath $shellPath -ArgumentList $arguments -WorkingDirectory $workspacePath -WindowStyle Normal -PassThru
    # Serialize concurrent launches until the new monitor owns its lock.
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    do {
        if (Test-MonitorRunning) { return }
        if ($monitor.HasExited) { throw 'Monitor exited before acquiring its instance lock.' }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'Monitor startup timed out.'
}
finally {
    if ($ownsLaunchLock) { $launchLock.ReleaseMutex() }
    $launchLock.Dispose()
}
