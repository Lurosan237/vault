' Runs start-n8n.cmd with no console window (used for autostart at logon).
Set sh = CreateObject("WScript.Shell")
dir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.Run """" & dir & "\start-n8n.cmd""", 0, False
