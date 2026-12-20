param([int]$Port = 8010)
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
$taskConnection = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($taskConnection) { Write-Host "Port $Port already in use. Open http://127.0.0.1:$Port"; exit 0 }
Set-Location -LiteralPath $taskRoot
& "$taskRoot\.venv\Scripts\python.exe" -m uvicorn presentation.server:app --host 127.0.0.1 --port $Port --no-access-log
