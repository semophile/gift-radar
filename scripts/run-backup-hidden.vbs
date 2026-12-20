' GUI-hosted launcher: no console flash; preserve the backup task exit code.
Option Explicit
Dim shell, files, scriptDirectory, scriptName, extra, powershell, command, kind
If WScript.Arguments.Count <> 1 Then WScript.Quit 2
kind = LCase(WScript.Arguments(0))
extra = ""
Select Case kind
    Case "local": scriptName = "backup-local.ps1"
    Case "offsite": scriptName = "offsite-backup.ps1"
    Case "wal": scriptName = "offsite-backup.ps1": extra = " -WalOnly"
    Case "disk": scriptName = "backup-disk-health.ps1"
    Case "maintenance": scriptName = "backup-maintenance.ps1"
    Case "physical": scriptName = "backup-physical.ps1"
    Case Else: WScript.Quit 2
End Select
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
scriptDirectory = files.GetParentFolderName(WScript.ScriptFullName)
scriptName = files.BuildPath(scriptDirectory, scriptName)
If Not files.FileExists(scriptName) Then WScript.Quit 3
shell.CurrentDirectory = files.GetParentFolderName(scriptDirectory)
powershell = shell.ExpandEnvironmentStrings("%WINDIR%\System32\WindowsPowerShell\v1.0\powershell.exe")
command = """" & powershell & """ -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & scriptName & """" & extra
WScript.Quit shell.Run(command, 0, True)
