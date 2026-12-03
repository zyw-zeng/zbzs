param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8090
)

$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'

# 1) 监听控制台端口的进程
$ids = @()
$conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($conn) {
    $ids += $conn | Select-Object -ExpandProperty OwningProcess -Unique
}

# 2) 匹配 console_server.py 的 python 进程
$procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -in @('python.exe', 'pythonw.exe') -and
        $_.CommandLine -match 'console_server\.py'
    }
foreach ($p in $procs) { $ids += $p.ProcessId }

$ids = @($ids | Sort-Object -Unique)
if (-not $ids) {
    Write-Host '未发现运行中的监控台。' -ForegroundColor DarkGray
    exit 0
}

foreach ($id in $ids) {
    try { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch { }
}
Start-Sleep -Milliseconds 300
Write-Host ("已停止监控台（PID {0}），端口 {1} 已释放。" -f ($ids -join ', '), $Port) -ForegroundColor Green
exit 0
