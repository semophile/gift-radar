#Requires -Version 7.0
param(
    [ValidateSet('tonnel')][string]$Source = 'tonnel',
    [switch]$ClipboardReady,
    [switch]$DescribeOnly
)

$ErrorActionPreference = 'Stop'
$workspaceDirectory = Split-Path -Parent $PSScriptRoot
$runtimePython = Join-Path $workspaceDirectory '.venv\Scripts\python.exe'
$importExitCode = 2
$locationChanged = $false
try {
    if (-not (Test-Path -LiteralPath $runtimePython)) {
        Write-Output 'RESPONSE_NOT_SAVED code=run_uv_sync_first'
        exit 2
    }
    if (-not $ClipboardReady) {
        Write-Output 'Copy ONE public pageGifts request response with DevTools > Copy response, then press Enter. Do not paste it.'
        if ([Console]::ReadKey($true).Key -ne [ConsoleKey]::Enter) {
            Write-Output 'RESPONSE_NOT_SAVED code=press_enter_after_copy'
            exit 2
        }
    }
    $marketResponseText = Get-Clipboard -Raw
    if ([string]::IsNullOrWhiteSpace($marketResponseText)) {
        Write-Output 'RESPONSE_NOT_SAVED code=clipboard_empty'
        exit 2
    }
    Push-Location -LiteralPath $workspaceDirectory
    $locationChanged = $true
    $importArguments = @('-m', 'app.adapters.response_import', '--source', $Source)
    if ($DescribeOnly) { $importArguments += '--describe-only' }
    $marketResponseText | & $runtimePython @importArguments
    $importExitCode = $LASTEXITCODE
    if ($importExitCode -eq 0) { Set-Clipboard -Value '' }
} catch {
    Write-Output 'RESPONSE_NOT_SAVED code=clipboard_import_failed'
} finally {
    $marketResponseText = $null
    if ($locationChanged) { Pop-Location }
}
exit $importExitCode
