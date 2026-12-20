# Dedicated learning supervisor. Never starts/stops collectors or PostgreSQL.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$handoverPath = Join-Path $workspacePath '.local-runtime\deployment-handover.json'
if (Test-Path -LiteralPath $handoverPath) {
    try { $handover = Get-Content -LiteralPath $handoverPath -Raw | ConvertFrom-Json }
    catch { throw 'Invalid migration guard; local learning start refused.' }
    if ($handover.block_local_workers) { Write-Output 'VPS migration guard: local learning start blocked.'; exit 0 }
}
$pythonPath = Join-Path $workspacePath '.venv\Scripts\python.exe'
$runtimePath = Join-Path $workspacePath '.local-runtime'
$sha = [Security.Cryptography.SHA256]::Create()
$digest = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($workspacePath.ToUpperInvariant()))).Replace('-', '')
$sha.Dispose()
$mutex = New-Object Threading.Mutex($false, ('Local\GiftRadarLearning-' + $digest))
$owned = $false
try {
    try { $owned = $mutex.WaitOne(0) }
    catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { exit 0 }
    if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Project Python missing' }
    New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
    $env:COLLECTORS_ENABLED = 'false'
    $env:OMP_NUM_THREADS = '1'
    $env:MKL_NUM_THREADS = '1'
    $env:OPENBLAS_NUM_THREADS = '1'
    $env:PYTHONUNBUFFERED = '1'
    while ($true) {
        try {
            $worker = Start-Process -FilePath $pythonPath -WorkingDirectory $workspacePath -WindowStyle Hidden -PassThru -ArgumentList @('-m','uvicorn','app.learning.service:create_app','--factory','--host','127.0.0.1','--port','8001','--workers','1','--log-level','warning','--no-access-log') -RedirectStandardOutput (Join-Path $runtimePath 'learning.log') -RedirectStandardError (Join-Path $runtimePath 'learning.err.log')
            # Windows venv Python can be a launcher with a separate interpreter child.
            $childProcess = $null
            for ($attempt = 0; $attempt -lt 10; $attempt++) {
                $child = Get-CimInstance Win32_Process -Filter ('ParentProcessId = ' + $worker.Id) | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -match 'app\.learning\.service:create_app' } | Select-Object -First 1
                if ($child) { $childProcess = Get-Process -Id $child.ProcessId -ErrorAction SilentlyContinue; break }
                if ($worker.HasExited) { break }
                Start-Sleep -Milliseconds 250
            }
            # Give collection and native PostgreSQL priority during CPU contention.
            # Failure here must never abandon an already-running worker and spawn another.
            try {
                $worker.PriorityClass = [Diagnostics.ProcessPriorityClass]::BelowNormal
                if ($childProcess) { $childProcess.PriorityClass = [Diagnostics.ProcessPriorityClass]::BelowNormal }
            }
            catch { Write-Output 'learning_priority_unavailable' }
            @{ workspace=$workspacePath; supervisor_pid=$PID; supervisor_started=(Get-Process -Id $PID).StartTime.ToUniversalTime().ToString('o'); worker_pid=$worker.Id; worker_started=$worker.StartTime.ToUniversalTime().ToString('o'); interpreter_pid=$(if ($childProcess) { $childProcess.Id } else { $worker.Id }); interpreter_started=$(if ($childProcess) { $childProcess.StartTime.ToUniversalTime().ToString('o') } else { $worker.StartTime.ToUniversalTime().ToString('o') }); port=8001; mode='paper' } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runtimePath 'learning-service.json') -Encoding ASCII
            $worker.WaitForExit()
        }
        catch { Write-Output 'learning_supervisor_retry' }
        Start-Sleep -Seconds 10
    }
}
finally {
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
