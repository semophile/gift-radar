# Stop only validated learning-owned processes and remove only its own shortcut.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$metadataPath = Join-Path $workspacePath '.local-runtime\learning-service.json'
if (Test-Path -LiteralPath $metadataPath) {
    $meta = Get-Content -LiteralPath $metadataPath -Raw | ConvertFrom-Json
    if ($meta.workspace -ne $workspacePath -or $meta.port -ne 8001) { throw 'Unexpected learning metadata' }
    foreach ($kind in @('supervisor','interpreter','worker')) {
        $processId = $meta.($kind + '_pid')
        $expectedStarted = $meta.($kind + '_started')
        $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
        if ($process -and $process.StartTime.ToUniversalTime().Ticks -eq ([DateTimeOffset]$expectedStarted).UtcDateTime.Ticks) {
            if ($kind -eq 'interpreter') {
                $details = Get-CimInstance Win32_Process -Filter ('ProcessId = ' + $processId)
                if ($details.CommandLine -notmatch 'app\.learning\.service:create_app') { throw 'Learning interpreter ownership mismatch' }
                if ($processId -ne $meta.worker_pid -and $details.ParentProcessId -ne $meta.worker_pid) { throw 'Learning interpreter parent mismatch' }
            }
            Stop-Process -Id $processId
        }
    }
}
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Gift Radar Learning.lnk'
if (Test-Path -LiteralPath $shortcutPath) {
    $shell = New-Object -ComObject WScript.Shell
    try {
        $link = $shell.CreateShortcut($shortcutPath)
        if ($link.Description -ne 'Gift Radar independent paper learning service') { throw 'Shortcut owner mismatch' }
        Remove-Item -LiteralPath $shortcutPath
    }
    finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell) }
}
Write-Output 'Learning disabled. Collector, monitor, PostgreSQL and saved history untouched.'
