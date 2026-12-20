# Existing project cluster only. Never initializes/restores/deletes database data.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runtimePath = Join-Path $rootPath '.local-runtime'
$dataPath = Join-Path $runtimePath 'pg'
if (-not (Test-Path -LiteralPath (Join-Path $dataPath 'PG_VERSION'))) { throw 'Existing PG missing' }
$mutex = New-Object Threading.Mutex($false, 'Local\GiftRadarProjectPostgres54339')
$owned = $false
try {
    try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { exit 0 }
    while ($true) {
        try {
            $socket = New-Object Net.Sockets.TcpClient
            try { $online = $socket.ConnectAsync('127.0.0.1',54339).Wait(1000) -and $socket.Connected }
            catch { $online = $false }
            finally { $socket.Dispose() }
            if (-not $online) {
                $lockPath = Join-Path $dataPath 'postmaster.pid'
                $mayStart = $true
                if (Test-Path -LiteralPath $lockPath) {
                    $lines = @(Get-Content -LiteralPath $lockPath)
                    $serverProcessId = 0
                    if ($lines.Count -lt 4 -or -not [int]::TryParse($lines[0],[ref]$serverProcessId) -or $serverProcessId -le 0) { throw 'Invalid PG lock; untouched' }
                    if (Get-Process -Id $serverProcessId -ErrorAction SilentlyContinue) { $mayStart = $false }
                    elseif ((@(Get-Content -LiteralPath $lockPath) -join "`n") -ceq ($lines -join "`n")) {
                        Move-Item -LiteralPath $lockPath -Destination (Join-Path $runtimePath ('pg-stale-lock-' + [Guid]::NewGuid().ToString('N') + '.txt'))
                    } else { $mayStart = $false }
                }
                if ($mayStart) {
                    # Wait only for pg_ctl, never a process tree or inherited stdout pipe.
                    $control = Start-Process -FilePath 'C:\Program Files\PostgreSQL\17\bin\pg_ctl.exe' -ArgumentList @('-D',('"'+$dataPath+'"'),'-l',('"'+(Join-Path $runtimePath 'phase5-postgres.log')+'"'),'-o','"-p 54339 -h 127.0.0.1"','-w','-t','30','start') -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimePath 'pg-control.log') -RedirectStandardError (Join-Path $runtimePath 'pg-control.err.log')
                    [void]$control.WaitForExit(35000)
                }
            }
        } catch { 'project_postgres_retry' | Add-Content (Join-Path $runtimePath 'pg-runtime.log') }
        Start-Sleep -Seconds 5
    }
} finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
