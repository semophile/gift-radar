' Task Scheduler owns the lifetime, independent of terminals/Codex.
Option Explicit
Dim shell, files, mode, target, command, directory
If WScript.Arguments.Count <> 1 Then WScript.Quit 2
mode = LCase(WScript.Arguments(0))
Select Case mode
    Case "postgres": target = "run-project-postgres.ps1"
    Case "collection": target = "run-collection.ps1"
    Case "learning": target = "run-learning.ps1"
    Case "alerts": target = "run-alerts.ps1"
    Case Else: WScript.Quit 2
End Select
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
directory = files.GetParentFolderName(WScript.ScriptFullName)
target = files.BuildPath(directory, target)
If Not files.FileExists(target) Then WScript.Quit 3
shell.CurrentDirectory = files.GetParentFolderName(directory)
command = """" & shell.ExpandEnvironmentStrings("%WINDIR%\System32\WindowsPowerShell\v1.0\powershell.exe") & """ -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & target & """"
WScript.Quit shell.Run(command, 0, True)
