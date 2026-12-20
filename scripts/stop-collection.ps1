# Stops only the recorded project processes and removes this user's startup shortcut.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$metadataPath = Join-Path $workspacePath '.local-runtime\phase5-service.json'
if (Test-Path -LiteralPath $metadataPath) {
    $metadata = Get-Content -LiteralPath $metadataPath -Raw | ConvertFrom-Json
    if ($metadata.workspace -ne $workspacePath) { throw 'Unexpected service workspace' }
    foreach ($entry in @(@($metadata.supervisor_pid,$metadata.supervisor_started),@($metadata.worker_pid,$metadata.worker_started))) {
        $recordedProcess = Get-Process -Id $entry[0] -ErrorAction SilentlyContinue
        $expectedStart = if ($entry[1] -is [datetime]) { $entry[1].ToUniversalTime() } else { [datetime]::Parse($entry[1]).ToUniversalTime() }
        if ($recordedProcess -and $recordedProcess.StartTime.ToUniversalTime().Ticks -eq $expectedStart.Ticks) {
            Stop-Process -Id $recordedProcess.Id
        }
    }
}
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Gift Radar Read Only.lnk'
if (Test-Path -LiteralPath $shortcutPath) { Remove-Item -LiteralPath $shortcutPath }
Write-Output 'Read-only collection stopped; history and PostgreSQL data preserved.'
