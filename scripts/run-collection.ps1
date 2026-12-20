# Local read-only collector supervisor. No credentials in arguments or metadata.
$ErrorActionPreference = 'Stop'
$workspacePath = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$handoverPath = Join-Path $workspacePath '.local-runtime\deployment-handover.json'
if (Test-Path -LiteralPath $handoverPath) {
    try { $handover = Get-Content -LiteralPath $handoverPath -Raw | ConvertFrom-Json }
    catch { throw 'Invalid migration guard; local collector start refused.' }
    if ($handover.block_local_workers) { Write-Output 'VPS migration guard: local collector start blocked.'; exit 0 }
}
Set-Location -LiteralPath $workspacePath
$runtimePath = Join-Path $workspacePath '.local-runtime'
$pythonPath = Join-Path $workspacePath '.venv\Scripts\python.exe'
$digestProvider = [System.Security.Cryptography.SHA256]::Create()
$digest = [BitConverter]::ToString($digestProvider.ComputeHash([Text.Encoding]::UTF8.GetBytes($workspacePath))).Replace('-','')
$guardMutex = [System.Threading.Mutex]::new($false, "Local\GiftRadar-$digest")
$ownsMutex = $false

function Ensure-ExistingProjectPostgres {
    $socket = [Net.Sockets.TcpClient]::new()
    try {
        $attempt = $socket.ConnectAsync('127.0.0.1', 54339)
        $connected = $attempt.Wait(1000) -and $socket.Connected
    } catch { $connected = $false }
    finally { $socket.Dispose() }
    if ($connected) { return }
    # Database lifetime is independent of this collector and its console/job.
    try {
        $runtimeScheduler = New-Object -ComObject 'Schedule.Service'
        $runtimeScheduler.Connect()
        $databaseTask = $runtimeScheduler.GetFolder('\').GetTask('Gift Radar Runtime postgres')
        if ($databaseTask.State -ne 4) { [void]$databaseTask.Run($null) }
        return
    } catch { }
    $dataPath = [IO.Path]::GetFullPath((Join-Path $runtimePath 'pg'))
    if ($dataPath -ne (Join-Path $workspacePath '.local-runtime\pg')) { throw 'Unexpected PG directory' }
    if (-not (Test-Path -LiteralPath (Join-Path $dataPath 'PG_VERSION'))) { throw 'Existing PG data missing' }
    $lockPath = Join-Path $dataPath 'postmaster.pid'
    if (Test-Path -LiteralPath $lockPath) {
        $lockLines = @(Get-Content -LiteralPath $lockPath)
        $clusterProcessId = 0
        if ($lockLines.Count -lt 4 -or -not [int]::TryParse($lockLines[0], [ref]$clusterProcessId) -or $clusterProcessId -le 0) { throw 'Unrecognized PG lock; untouched' }
        if (Get-Process -Id $clusterProcessId -ErrorAction SilentlyContinue) { return }
        # Keep the stale file as evidence. Never remove a live/replaced lock.
        $currentLock = @(Get-Content -LiteralPath $lockPath)
        if (($currentLock -join "`n") -cne ($lockLines -join "`n")) { return }
        $savedLock = Join-Path $runtimePath ('pg-stale-lock-' + [Guid]::NewGuid().ToString('N') + '.txt')
        Move-Item -LiteralPath $lockPath -Destination $savedLock
    }
    $pgControl = 'C:\Program Files\PostgreSQL\17\bin\pg_ctl.exe'
    & $pgControl -D $dataPath -l (Join-Path $runtimePath 'phase5-postgres.log') -o '-p 54339 -h 127.0.0.1' start 2>&1 | Out-Null
    # An already-starting server may return nonzero; later checks retry safely.
}

try {
    try { $ownsMutex = $guardMutex.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) { exit 0 }
    if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Project Python missing' }
    New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
    $env:COLLECTORS_ENABLED = 'true'
    $env:USE_VERIFIED_DB_SCOPES = 'true'
    $env:PYTHONUNBUFFERED = '1'
    while ($true) {
      try {
        # This project's existing native PostgreSQL only; never initialize/reset data.
        Ensure-ExistingProjectPostgres
        $workerProcess = Start-Process -FilePath $pythonPath -WorkingDirectory $workspacePath -WindowStyle Hidden -PassThru -ArgumentList @('-m','uvicorn','app.main:create_app','--factory','--host','127.0.0.1','--port','8000','--workers','1','--log-level','warning','--no-access-log') -RedirectStandardOutput (Join-Path $runtimePath 'phase5-collector.log') -RedirectStandardError (Join-Path $runtimePath 'phase5-collector.err.log')
        @{ supervisor_pid=$PID; worker_pid=$workerProcess.Id; worker_started=$workerProcess.StartTime.ToUniversalTime().ToString('o'); supervisor_started=(Get-Process -Id $PID).StartTime.ToUniversalTime().ToString('o'); workspace=$workspacePath; mode='paper'; port=8000 } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runtimePath 'phase5-service.json') -Encoding utf8
        while (-not $workerProcess.WaitForExit(10000)) {
            try { Ensure-ExistingProjectPostgres }
            catch { Write-Output 'existing_postgres_retry' }
        }
      } catch {
        # Do not emit exception bodies, environment values or process arguments.
        Write-Output 'read_only_supervisor_retry'
      }
        Start-Sleep -Seconds 10
    }
} finally {
    if ($ownsMutex) { $guardMutex.ReleaseMutex() }
    $guardMutex.Dispose()
}
