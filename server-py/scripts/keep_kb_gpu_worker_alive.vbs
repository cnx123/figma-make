' 无窗口启动 GPU Worker 保活脚本：计划任务调用 wscript.exe 运行本文件，再由它隐藏窗口调用 PowerShell，避免每分钟弹出黑框
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
ps1 = fso.BuildPath(scriptDir, "keep_kb_gpu_worker_alive.ps1")
Set shell = CreateObject("WScript.Shell")
shell.Run "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & ps1 & """", 0, True