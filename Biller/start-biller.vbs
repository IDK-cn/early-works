Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = baseDir
sh.Run "pythonw.exe """ & baseDir & "\biller.py"" --lan", 0, False
WScript.Sleep 2500
sh.Run "http://127.0.0.1:8787"
