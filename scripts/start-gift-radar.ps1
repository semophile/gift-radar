# Start the existing managed services and the visible single-instance monitor.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$scheduler = New-Object -ComObject 'Schedule.Service'
$scheduler.Connect()
$folder = $scheduler.GetFolder('\')
$modes = @('postgres','collection','learning','alerts')
$missing = $false
foreach ($mode in $modes) {
    try { [void]$folder.GetTask('Gift Radar Runtime ' + $mode) } catch { $missing = $true }
}
if ($missing) { & (Join-Path $PSScriptRoot 'enable-runtime-recovery.ps1') }
foreach ($mode in $modes) {
    $task = $folder.GetTask('Gift Radar Runtime ' + $mode)
    if ($task.Definition.RegistrationInfo.Description -ne ('Gift Radar managed independent runtime: ' + $rootPath + ' / ' + $mode)) { throw 'Unrelated task; untouched' }
    if ($task.State -ne 4) { [void]$task.Run($null) }
}
& (Join-Path $PSScriptRoot 'start-monitor.ps1')
Write-Output 'Gift Radar background services requested; monitor retries until API is ready.'
