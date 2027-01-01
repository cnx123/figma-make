# 本地 GPU Worker 保活脚本（由 Windows 计划任务每分钟调用一次）
# 作用：检测 kb_gpu_worker.py 是否在运行，不在则后台启动；上一份 Worker 日志轮转为 kb_gpu_worker.log.prev
$ErrorActionPreference = "SilentlyContinue"

$serverPy = Split-Path -Parent $PSScriptRoot
$python = Join-Path $serverPy ".venv\Scripts\python.exe"
$workerScript = Join-Path $serverPy "scripts\kb_gpu_worker.py"
$logDir = Join-Path $serverPy "logs"
$outLog = Join-Path $logDir "kb_gpu_worker.log"
$errLog = Join-Path $logDir "kb_gpu_worker.err.log"

if (-not (Test-Path -LiteralPath $python) -or -not (Test-Path -LiteralPath $workerScript)) {
    exit 1
}

$existing = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" |
    Where-Object { $_.CommandLine -like "*kb_gpu_worker.py*" }
if ($existing) {
    exit 0
}

New-Item -ItemType Directory -Force -Path $logDir | Out-Null
foreach ($log in @($outLog, $errLog)) {
    if (Test-Path -LiteralPath $log) {
        $item = Get-Item -LiteralPath $log
        if ($item.Length -gt 0) {
            Move-Item -LiteralPath $log -Destination "$log.prev" -Force
        }
    }
}

Start-Process -FilePath $python -ArgumentList @($workerScript) -WorkingDirectory $serverPy `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog -WindowStyle Hidden | Out-Null
exit 0