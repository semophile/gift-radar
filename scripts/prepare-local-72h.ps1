# Record power settings before a local accumulation window; never starts a collector.
# PowerShell 5.1 compatible. Only AC idle sleep/hibernation may be changed.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runtimePath = Join-Path $workspacePath '.local-runtime'
New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
$powerExecutable = Join-Path $env:WINDIR 'System32\powercfg.exe'
$schemeOutput = & $powerExecutable /getactivescheme
if ($LASTEXITCODE -ne 0) { throw 'Cannot read active power scheme' }
$schemeMatch = [regex]::Match(($schemeOutput -join ' '), '[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
if (-not $schemeMatch.Success) { throw 'Power scheme ID missing' }
$schemeId = $schemeMatch.Value

function Read-IdlePowerSetting([string]$alias) {
    $output = & $powerExecutable /query $schemeId SUB_SLEEP $alias
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read idle power setting' }
    $indices = [regex]::Matches(($output -join "`n"), '0x[0-9a-fA-F]{8}')
    if ($indices.Count -lt 2) { throw 'Idle power indices missing' }
    return @{
        ac_seconds = [Convert]::ToUInt32($indices[$indices.Count - 2].Value.Substring(2), 16)
        dc_seconds = [Convert]::ToUInt32($indices[$indices.Count - 1].Value.Substring(2), 16)
    }
}

$sleepBefore = Read-IdlePowerSetting 'STANDBYIDLE'
$hibernateBefore = Read-IdlePowerSetting 'HIBERNATEIDLE'
$backupPath = Join-Path $runtimePath 'power-settings-before-72h.json'
if (-not (Test-Path -LiteralPath $backupPath)) {
    @{
        checked_at = [DateTime]::UtcNow.ToString('o')
        scheme_id = $schemeId
        sleep = $sleepBefore
        hibernate = $hibernateBefore
        screen_settings_changed = $false
        battery_settings_changed = $false
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $backupPath -Encoding ASCII
}
$changed = $false
foreach ($item in @(@{ Alias = 'STANDBYIDLE'; Before = $sleepBefore }, @{ Alias = 'HIBERNATEIDLE'; Before = $hibernateBefore })) {
    if ($item.Before.ac_seconds -ne 0) {
        & $powerExecutable /setacvalueindex $schemeId SUB_SLEEP $item.Alias 0 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Cannot disable AC idle sleep/hibernation' }
        $changed = $true
    }
}
if ($changed) {
    & $powerExecutable /setactive $schemeId | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Cannot apply idle power settings' }
}
$sleepAfter = Read-IdlePowerSetting 'STANDBYIDLE'
$hibernateAfter = Read-IdlePowerSetting 'HIBERNATEIDLE'
if ($sleepAfter.ac_seconds -ne 0 -or $hibernateAfter.ac_seconds -ne 0) { throw 'AC idle power verification failed' }
@{
    status = 'PASS'
    ac_sleep_seconds = $sleepAfter.ac_seconds
    ac_hibernate_seconds = $hibernateAfter.ac_seconds
    settings_changed = $changed
    backup = $backupPath
    collectors_started = 0
} | ConvertTo-Json -Compress
