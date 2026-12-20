# Read-only Windows monitor of the VPS through an authenticated SSH tunnel.
[CmdletBinding()]
param([switch]$Once, [switch]$NoClear)
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$keyPath = Join-Path $workspacePath '.local-runtime\vps-deploy\id_ed25519'
if (-not (Test-Path -LiteralPath $keyPath)) { throw 'Gift Radar VPS SSH key is missing.' }
$sshPath = (Get-Command ssh.exe -ErrorAction Stop).Source
foreach ($port in @(8000, 8001, 8002)) {
    $listener = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
    if ($listener) { throw "Local port $port is occupied. Close the previous tunnel or local service first." }
}
$tunnel = $null
try {
    $arguments = @('-N', '-T', '-i', ('"' + $keyPath + '"'), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=15', '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=3')
    foreach ($port in @(8000, 8001, 8002)) {
        $arguments += @('-L', ('127.0.0.1:{0}:127.0.0.1:{0}' -f $port))
    }
    $arguments += 'root@VPS1_HOST'
    $tunnel = Start-Process -FilePath $sshPath -ArgumentList $arguments -PassThru -WindowStyle Hidden
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Milliseconds 500
        if ($tunnel.HasExited) { throw 'VPS SSH tunnel failed; credentials are never displayed.' }
        if (Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue) { break }
    }
    if (-not (Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue)) { throw 'VPS tunnel did not become ready.' }
    Write-Output 'Monitoring VPS VPS1_HOST. Closing this monitor does not stop VPS workers.'
    & (Join-Path $workspacePath 'watch.ps1') -Once:$Once -NoClear:$NoClear
}
finally {
    if ($null -ne $tunnel -and -not $tunnel.HasExited) { $tunnel.Kill(); $tunnel.WaitForExit() }
}
