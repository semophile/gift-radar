#Requires -Version 7.0
param(
    [ValidateSet('portals', 'tonnel')][string]$Source = 'portals',
    [switch]$ClipboardReady
)

$ErrorActionPreference = 'Stop'
$workspaceDirectory = Split-Path -Parent $PSScriptRoot
$runtimePython = Join-Path $workspaceDirectory '.venv\Scripts\python.exe'
$importExitCode = 2
$locationChanged = $false
try {
    if (-not (Test-Path -LiteralPath $runtimePython)) {
        Write-Output 'AUTH_NOT_SAVED code=run_uv_sync_first'
        exit 2
    }
    if (-not $ClipboardReady) {
        Write-Output 'Copy ONE request in DevTools > Copy as cURL (bash), then press Enter here. Do not paste it.'
        if ([Console]::ReadKey($true).Key -ne [ConsoleKey]::Enter) {
            Write-Output 'AUTH_NOT_SAVED code=press_enter_after_copy'
            exit 2
        }
    }
    # User manually copies ONE request with DevTools > Copy as cURL (bash).
    # Never execute the copied command, print it, or write a raw request file.
    $marketClipboardText = Get-Clipboard -Raw
    if ([string]::IsNullOrWhiteSpace($marketClipboardText)) {
        Write-Output 'AUTH_NOT_SAVED code=clipboard_empty'
        exit 2
    }
    Push-Location -LiteralPath $workspaceDirectory
    $locationChanged = $true
    $marketClipboardText | & $runtimePython -m app.adapters.auth_import --source $Source
    $importExitCode = $LASTEXITCODE
    if ($importExitCode -eq 0) { Set-Clipboard -Value '' }
} catch {
    Write-Output 'AUTH_NOT_SAVED code=clipboard_import_failed'
} finally {
    $marketClipboardText = $null
    if ($locationChanged) { Pop-Location }
}
exit $importExitCode
