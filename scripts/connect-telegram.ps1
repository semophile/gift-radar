#Requires -Version 7.0
param([switch]$KeepOpen)
$ErrorActionPreference = 'Stop'
$workspaceDirectory = Split-Path -Parent $PSScriptRoot
$runtimePython = Join-Path $workspaceDirectory '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $runtimePython)) {
    Write-Output 'TELEGRAM_SESSION_NOT_SAVED code=run_uv_sync_first'
    exit 2
}
$loginExitCode = 2
Push-Location -LiteralPath $workspaceDirectory
try {
    & $runtimePython -m app.adapters.telegram_auth
    $loginExitCode = $LASTEXITCODE
} catch {
    Write-Output 'TELEGRAM_SESSION_NOT_SAVED code=local_login_failed'
} finally {
    Pop-Location
}
if ($KeepOpen) {
    Write-Output 'Login helper finished. Press Enter to close this window.'
    [Console]::ReadKey($true) > $null
}
exit $loginExitCode
