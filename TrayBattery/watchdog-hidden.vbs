' TrayBattery keep-alive watchdog (ASCII only):
' relaunch ONLY when a mouse/keyboard receiver is present and the tool is not running
Set shell = CreateObject("WScript.Shell")
Set wmi = GetObject("winmgmts:\\.\root\cimv2")

' 1) device gate: any target receiver present? (ATK 0x373B / MCHOSE 0x3837)
Set devs = wmi.ExecQuery("SELECT * FROM Win32_PnPEntity WHERE (DeviceID LIKE 'USB%VID_373B%' OR DeviceID LIKE 'USB%VID_3837%') AND Present=True")
If devs.Count = 0 Then
  WScript.Quit 0
End If

' 2) already running?
Set procs = wmi.ExecQuery("SELECT ProcessId FROM Win32_Process WHERE Name='pythonw.exe' AND CommandLine LIKE '%battery_tool.py%'")
If procs.Count = 0 Then
  Set fso = CreateObject("Scripting.FileSystemObject")
  baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
  shell.CurrentDirectory = baseDir
  shell.Run "pythonw.exe """ & baseDir & "\battery_tool.py""", 0, False
End If
