# Current-user startup for the existing private bot; no collector changes.
$ErrorActionPreference = 'Stop'
$rootPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$shortcutPath = Join-Path ([Environment]::GetFolderPath('Startup')) 'Gift Radar Alerts.lnk'
$description = 'Gift Radar private paper alert bot'
$shell = New-Object -ComObject WScript.Shell
try {
    $link = $shell.CreateShortcut($shortcutPath)
    if ((Test-Path -LiteralPath $shortcutPath) -and $link.Description -ne $description) { throw 'Unexpected alert shortcut owner' }
    $link.TargetPath = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $link.Arguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + (Join-Path $PSScriptRoot 'run-alerts.ps1') + '"'
    $link.WorkingDirectory = $rootPath
    $link.WindowStyle = 7
    $link.Description = $description
    $link.Save()
    $verified = $shell.CreateShortcut($shortcutPath)
    if ($verified.Arguments -ne $link.Arguments -or $verified.TargetPath -ne $link.TargetPath) { throw 'Alert shortcut verification failed' }
}
finally { [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($shell) }
& (Join-Path $PSScriptRoot 'start-alerts.ps1')
