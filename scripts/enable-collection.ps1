# Installs a current-user logon shortcut and starts the hidden supervisor now.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$supervisorPath = Join-Path $PSScriptRoot 'run-collection.ps1'
$runtimePath = Join-Path $workspacePath '.local-runtime'
New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
$pwshCommand = Get-Command pwsh.exe -ErrorAction SilentlyContinue
$systemPowerShell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$shellExecutable = if (Test-Path -LiteralPath $systemPowerShell) { $systemPowerShell } elseif ($pwshCommand) { $pwshCommand.Source } else { throw 'PowerShell required' }
if (-not (Test-Path -LiteralPath $shellExecutable)) { throw 'PowerShell required' }
$startupPath = [Environment]::GetFolderPath('Startup')
$shortcutPath = Join-Path $startupPath 'Gift Radar Read Only.lnk'
$scriptShell = New-Object -ComObject WScript.Shell
$shortcut = $scriptShell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $shellExecutable
$shortcut.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$supervisorPath`""
$shortcut.WorkingDirectory = $workspacePath
$shortcut.WindowStyle = 7
$shortcut.Description = 'Gift Radar read-only snapshot accumulation; paper mode only'
$shortcut.Save()
$supervisorProcess = Start-Process -FilePath $shellExecutable -ArgumentList @('-NoProfile','-WindowStyle','Hidden','-ExecutionPolicy','Bypass','-File',"`"$supervisorPath`"") -WorkingDirectory $workspacePath -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimePath 'phase5-supervisor.log') -RedirectStandardError (Join-Path $runtimePath 'phase5-supervisor.err.log')
Write-Output "Read-only supervisor started: $($supervisorProcess.Id); current-user logon startup enabled."
