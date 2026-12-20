# Fast local health probe; independent of slow recovery/offsite jobs.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
& (Join-Path $rootPath '.venv\Scripts\python.exe') (Join-Path $PSScriptRoot 'backup-maintenance.py') --status-only *> (Join-Path $rootPath '.local-runtime\disk-health-last.log')
if ($LASTEXITCODE -ne 0) { throw 'Disk health probe failed' }
