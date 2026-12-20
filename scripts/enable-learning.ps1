# Separate current-user autostart. Collector and visible-monitor shortcuts are untouched.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runtimePath = Join-Path $workspacePath '.local-runtime'
$powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$scriptPath = Join-Path $PSScriptRoot 'run-learning.ps1'
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Gift Radar Learning.lnk'
New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
$shell = New-Object -ComObject WScript.Shell
try {
    $link = $shell.CreateShortcut($shortcutPath)
    if ((Test-Path -LiteralPath $shortcutPath) -and $link.Description -ne 'Gift Radar independent paper learning service') {
        throw 'Refusing to replace a shortcut not owned by learning.'
    }
    $link.TargetPath = $powershell
    $link.Arguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $scriptPath + '"'
    $link.WorkingDirectory = $workspacePath
    $link.WindowStyle = 7
    $link.Description = 'Gift Radar independent paper learning service'
    $link.Save()
    $check = $shell.CreateShortcut($shortcutPath)
    if ($check.TargetPath -ne $powershell -or $check.Arguments -ne $link.Arguments -or $check.WorkingDirectory -ne $workspacePath) { throw 'Learning shortcut verification failed' }
}
finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell) }
Start-Process -FilePath $powershell -WorkingDirectory $workspacePath -WindowStyle Hidden -ArgumentList @('-NoProfile','-WindowStyle','Hidden','-ExecutionPolicy','Bypass','-File',('"' + $scriptPath + '"')) -RedirectStandardOutput (Join-Path $runtimePath 'learning-supervisor.log') -RedirectStandardError (Join-Path $runtimePath 'learning-supervisor.err.log')
Write-Output 'Independent learning autostart installed; paper service starting on 127.0.0.1:8001.'
