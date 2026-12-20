# Independent local bot supervisor. No logon/autostart changes.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$shellPath = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$scriptPath = Join-Path $PSScriptRoot 'run-alerts.ps1'
Start-Process -FilePath $shellPath -WorkingDirectory $workspacePath -WindowStyle Hidden -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',('"' + $scriptPath + '"')) | Out-Null
Write-Output 'Private alert supervisor requested; see http://127.0.0.1:8002/alerts/status'
