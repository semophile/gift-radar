# Only Gift Radar backup tasks; existing application startup tasks are untouched.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$scheduler = New-Object -ComObject 'Schedule.Service'
$scheduler.Connect()
$folder = $scheduler.GetFolder('\')
foreach ($kind in @('Offsite','Physical','WAL','Maintenance','Disk')) {
    $name = 'Gift Radar ' + $kind + ' Backup'
    if ($kind -eq 'Disk') { $name = 'Gift Radar Disk Health' }
    $description = 'Gift Radar backup protection: ' + $kind
    try { $existing = $folder.GetTask($name) } catch { $existing = $null }
    if ($existing -and $existing.Definition.RegistrationInfo.Description -ne $description) {
        throw 'Refuse to replace an unrelated task'
    }
    $definition = $scheduler.NewTask(0)
    $definition.RegistrationInfo.Description = $description
    $definition.Settings.Enabled = $true
    $definition.Settings.StartWhenAvailable = $true
    $definition.Settings.DisallowStartIfOnBatteries = $false
    $definition.Settings.StopIfGoingOnBatteries = $false
    $definition.Settings.ExecutionTimeLimit = 'PT6H'
    $definition.Settings.MultipleInstances = 2
    $definition.Principal.UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $definition.Principal.LogonType = 3
    $definition.Principal.RunLevel = 0
    if ($kind -ne 'Physical') {
        $trigger = $definition.Triggers.Create(2)
        $trigger.StartBoundary = (Get-Date).AddMinutes(10).ToString('yyyy-MM-ddTHH:mm:ss')
        $trigger.DaysInterval = 1
        $trigger.Repetition.Interval = 'PT10M'
        if ($kind -in @('WAL','Disk')) { $trigger.Repetition.Interval = 'PT2M' }
        if ($kind -eq 'Maintenance') { $trigger.Repetition.Interval = 'PT5M' }
        $trigger.Repetition.Duration = 'P1D'
        $script = 'offsite-backup.ps1'
    } else {
        $trigger = $definition.Triggers.Create(2)
        $trigger.StartBoundary = (Get-Date).Date.AddDays(1).AddHours(4).ToString('yyyy-MM-ddTHH:mm:ss')
        $trigger.DaysInterval = 1
        $script = 'backup-physical.ps1'
    }
    $trigger.Enabled = $true
    $action = $definition.Actions.Create(0)
    $action.Path = Join-Path $env:WINDIR 'System32\wscript.exe'
    $action.Arguments = '//B //Nologo "' + (Join-Path $PSScriptRoot 'run-backup-hidden.vbs') + '" ' + $kind.ToLowerInvariant()
    $action.WorkingDirectory = $rootPath
    $registered = $folder.RegisterTaskDefinition($name,$definition,6,$definition.Principal.UserId,$null,3)
    if (-not $registered.Enabled) { throw 'Backup task not enabled' }
    Write-Output ($name + ': enabled')
}
