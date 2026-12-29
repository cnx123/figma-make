# 启动本地 Windows DirectML GPU Worker（后台运行，日志写入 server-py/logs/kb_gpu_worker*.log）
$ErrorActionPreference = "Stop"
$serverPy = Split-Path -Parent $PSScriptRoot
$python = Join-Path $serverPy ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "找不到虚拟环境: $python"
}
$script = Join-Path $serverPy "scripts\kb_gpu_worker.py"
$logDir = Join-Path $serverPy "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$outLog = Join-Path $logDir "kb_gpu_worker.log"
$errLog = Join-Path $logDir "kb_gpu_worker.err.log"

$existing = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.CommandLine -like "*kb_gpu_worker.py*" }
if ($existing) {
    Write-Output "GPU Worker 已在运行 (PID: $($existing.ProcessId -join ', '))"
    exit 0
}

$proc = Start-Process -FilePath $python -ArgumentList @($script) -WorkingDirectory $serverPy `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 2
Write-Output "GPU Worker 已启动 (PID: $($proc.Id))，日志: $outLog"
