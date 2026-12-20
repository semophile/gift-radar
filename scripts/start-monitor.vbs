' Windowless bootstrap; the child monitor is explicitly a normal visible window.
Option Explicit
Dim shell, files, scriptDirectory, launcher, powershell, command
Set shell = CreateObject("WScript.Shell")
Set files = CreateObject("Scripting.FileSystemObject")
scriptDirectory = files.GetParentFolderName(WScript.ScriptFullName)
launcher = files.BuildPath(scriptDirectory, "start-monitor.ps1")
powershell = shell.ExpandEnvironmentStrings("%WINDIR%\System32\WindowsPowerShell\v1.0\powershell.exe")
If Not files.FileExists(launcher) Then WScript.Quit 1
command = """" & powershell & """ -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & launcher & """"
shell.Run command, 0, False
