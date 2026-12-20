# Does not close the monitor and never touches collector autostart.
$ErrorActionPreference = 'Stop'
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Gift Radar Live Monitor.lnk'
if (-not (Test-Path -LiteralPath $shortcutPath)) { Write-Output 'Monitor autostart is already disabled.'; return }
$shell = New-Object -ComObject WScript.Shell
try {
    $shortcut = $shell.CreateShortcut($shortcutPath)
    if ($shortcut.Description -ne 'Gift Radar visible monitor autostart (monitor only)') {
        throw 'Refusing to remove a shortcut not owned by this monitor installer.'
    }
    Remove-Item -LiteralPath $shortcutPath
    if (Test-Path -LiteralPath $shortcutPath) { throw 'Monitor shortcut removal failed.' }
    Write-Output 'Monitor autostart disabled. Collector autostart is unchanged.'
}
finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell) }
