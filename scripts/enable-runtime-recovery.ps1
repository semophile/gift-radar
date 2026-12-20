# Current-user tasks only; no database reset, credentials or administrator needed.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$service = New-Object -ComObject 'Schedule.Service'
$service.Connect()
$folder = $service.GetFolder('\')
foreach ($mode in @('postgres', 'collection', 'learning', 'alerts')) {
    $name = 'Gift Radar Runtime ' + $mode
    $description = 'Gift Radar managed independent runtime: ' + $rootPath + ' / ' + $mode
    try { $existing = $folder.GetTask($name) } catch { $existing = $null }
    if ($existing -and $existing.Definition.RegistrationInfo.Description -ne $description) { throw 'Unrelated runtime task; untouched' }
    $definition = $service.NewTask(0)
    $definition.RegistrationInfo.Description = $description
    $definition.Principal.UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $definition.Principal.LogonType = 3
    $definition.Principal.RunLevel = 0
    $definition.Settings.Enabled = $true
    $definition.Settings.Hidden = $true
    $definition.Settings.ExecutionTimeLimit = 'PT0S'
    $definition.Settings.MultipleInstances = 2
    $definition.Settings.StartWhenAvailable = $true
    $definition.Settings.DisallowStartIfOnBatteries = $false
    $definition.Settings.StopIfGoingOnBatteries = $false
    $definition.Settings.RestartInterval = 'PT1M'
    $definition.Settings.RestartCount = 10
    $logon = $definition.Triggers.Create(9)
    $logon.UserId = $definition.Principal.UserId
    $logon.Enabled = $true
    $recovery = $definition.Triggers.Create(2)
    $recovery.StartBoundary = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
    $recovery.DaysInterval = 1
    $recovery.Repetition.Interval = 'PT1M'
    $recovery.Repetition.Duration = 'P1D'
    $recovery.Enabled = $true
    $action = $definition.Actions.Create(0)
    $action.Path = Join-Path $env:WINDIR 'System32\wscript.exe'
    $action.Arguments = '//B //Nologo "' + (Join-Path $PSScriptRoot 'run-runtime-hidden.vbs') + '" ' + $mode
    $action.WorkingDirectory = $rootPath
    $registered = $folder.RegisterTaskDefinition($name, $definition, 6, $definition.Principal.UserId, $null, 3)
    if ($registered.State -ne 4) { [void]$registered.Run($null) }
    Write-Output ($name + ': installed and start requested; existing mutex prevents duplicates')
}
