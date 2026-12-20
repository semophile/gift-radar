# Stop only PIDs recorded by our bot supervisor, with identity/start-time guards.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$statePath = Join-Path $workspacePath '.local-runtime\alerts-service.json'
if (-not (Test-Path -LiteralPath $statePath)) { return }
$state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
if ($state.workspace -ne $workspacePath -or $state.port -ne 8002) { throw 'Unexpected alerts owner record' }
$ownedEntries = @()
foreach ($role in @('supervisor','interpreter','worker')) {
    $processNumber = [int]$state.($role + '_pid')
    $started = [DateTimeOffset]::Parse($state.($role + '_started'))
    $details = Get-CimInstance Win32_Process -Filter ('ProcessId = ' + $processNumber)
    if (-not $details) { continue }
    if ([Math]::Abs(($details.CreationDate.ToUniversalTime() - $started.UtcDateTime).TotalSeconds) -gt 1) { throw 'Alerts PID reused' }
    if ($details.CommandLine -notmatch '(run-alerts\.ps1|app\.alerts\.service:create_app)') { throw 'Unexpected alerts process' }
    $ownedEntries += @{ Number=$processNumber; Started=$started }
}
foreach ($entry in $ownedEntries) {
    $details = Get-CimInstance Win32_Process -Filter ('ProcessId = ' + $entry.Number)
    if (-not $details) { continue }
    if ([Math]::Abs(($details.CreationDate.ToUniversalTime() - $entry.Started.UtcDateTime).TotalSeconds) -gt 1) { throw 'Alerts PID reused before stop' }
    Stop-Process -Id $entry.Number -ErrorAction SilentlyContinue
}
Write-Output 'Stopped only the private alert bot.'
