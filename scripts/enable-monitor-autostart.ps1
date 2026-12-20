# Installs only the visible monitor's current-user Startup shortcut.
$ErrorActionPreference = 'Stop'
$workspacePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$watchPath = Join-Path $workspacePath 'watch.ps1'
$launcherPath = Join-Path $PSScriptRoot 'start-monitor.vbs'
$targetPath = Join-Path $env:WINDIR 'System32\wscript.exe'
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Gift Radar Live Monitor.lnk'
$description = 'Gift Radar visible monitor autostart (monitor only)'
foreach ($path in @($watchPath, $launcherPath, (Join-Path $PSScriptRoot 'start-monitor.ps1'), $targetPath)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw ('Required monitor file missing: ' + $path) }
}
$shell = New-Object -ComObject WScript.Shell
try {
    if (Test-Path -LiteralPath $shortcutPath) {
        $existing = $shell.CreateShortcut($shortcutPath)
        if ($existing.Description -ne $description) { throw 'Refusing to replace a shortcut not owned by this monitor installer.' }
    }
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $targetPath
    $shortcut.Arguments = '//B //NoLogo "' + $launcherPath + '"'
    $shortcut.WorkingDirectory = $workspacePath
    $shortcut.WindowStyle = 1
    $shortcut.Description = $description
    $shortcut.IconLocation = (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') + ',0'
    $shortcut.Save()
    $verified = $shell.CreateShortcut($shortcutPath)
    if ($verified.TargetPath -ne $targetPath -or $verified.Arguments -ne $shortcut.Arguments -or $verified.WorkingDirectory -ne $workspacePath -or $verified.WindowStyle -ne 1) {
        throw 'Monitor shortcut verification failed.'
    }
    Write-Output ('Installed and verified: ' + $shortcutPath)
    Write-Output ('Visible monitor: ' + $watchPath)
}
finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell) }
