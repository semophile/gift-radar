# Update only owned backup launch actions, retaining triggers/settings/principals.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$launcher = Join-Path $PSScriptRoot 'run-backup-hidden.vbs'
if (-not (Test-Path -LiteralPath $launcher)) { throw 'Missing hidden backup launcher' }
$hostPath = Join-Path $env:WINDIR 'System32\wscript.exe'
$scheduler = New-Object -ComObject 'Schedule.Service'
$scheduler.Connect()
$folder = $scheduler.GetFolder('\')
$specifications = @(
    @('Gift Radar Native Daily Backup', 'local', 'backup-local.ps1'),
    @('Gift Radar Offsite Backup', 'offsite', 'offsite-backup.ps1'),
    @('Gift Radar Physical Backup', 'physical', 'backup-physical.ps1'),
    @('Gift Radar WAL Backup', 'wal', 'offsite-backup.ps1')
)
$evidencePath = Join-Path $rootPath '.local-runtime\backup-window-fix'
New-Item -ItemType Directory -Path $evidencePath -Force | Out-Null
foreach ($specification in $specifications) {
    $name, $kind, $script = $specification
    $task = $folder.GetTask($name)
    $definition = $task.Definition
    if ($definition.Actions.Count -ne 1 -or $definition.Principal.LogonType -ne 3) {
        throw ('Unexpected backup task configuration: ' + $name)
    }
    $action = $definition.Actions.Item(1)
    $expectedOld = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + (Join-Path $PSScriptRoot $script) + '"'
    if ($kind -eq 'wal') { $expectedOld += ' -WalOnly' }
    $expectedNew = '//B //Nologo "' + $launcher + '" ' + $kind
    $alreadyUpdated = $action.Path -ieq $hostPath -and $action.Arguments -ceq $expectedNew
    if (-not $alreadyUpdated -and -not (
        $action.Path -ieq (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') -and
        $action.Arguments -ceq $expectedOld
    )) { throw ('Refuse to change an unrecognized action: ' + $name) }
    if ($alreadyUpdated) { Write-Output ($name + ': already windowless'); continue }
    $beforeXml = $task.Xml
    $beforeFile = Join-Path $evidencePath ($kind + '-before.xml')
    if (-not (Test-Path -LiteralPath $beforeFile)) {
        [IO.File]::WriteAllText($beforeFile, $beforeXml)
    }
    $action.Path = $hostPath
    $action.Arguments = $expectedNew
    $updated = $folder.RegisterTaskDefinition($name, $definition, 4, $definition.Principal.UserId, $null, 3)
    $afterDefinition = $updated.Definition
    $afterAction = $afterDefinition.Actions.Item(1)
    if ($afterAction.Path -ine $hostPath -or $afterAction.Arguments -cne $expectedNew) {
        throw ('Backup action verification failed: ' + $name)
    }
    # Only Actions may change. Verify all scheduling/security/settings XML.
    [xml]$before = $beforeXml
    [xml]$after = $updated.Xml
    foreach ($section in @('Triggers', 'Settings', 'Principals', 'RegistrationInfo')) {
        if ($before.Task.$section.OuterXml -cne $after.Task.$section.OuterXml) {
            throw ('Unexpected task section changed: ' + $section)
        }
    }
    Write-Output ($name + ': windowless; schedule/settings preserved')
}
