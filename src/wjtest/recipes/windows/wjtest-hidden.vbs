' Runs a batch file without a window: CreateObject("WScript.Shell").Run with window style 0.
' wjtest-desktop.ps1 starts things in the desktop session through it, so no console flashes up
' over the test windows.
'   wscript.exe wjtest-hidden.vbs <file.cmd> [wait]
' With "wait" it lasts as long as the batch file does (its scheduled task shows as running).
CreateObject("WScript.Shell").Run "cmd /c """ & WScript.Arguments(0) & """", 0, WScript.Arguments.Count > 1
