param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8010
)

$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'

function Get-ProcessTreeIds([int]$RootId) {
    $ids = @($RootId)
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$RootId" -ErrorAction SilentlyContinue)
    foreach ($child in $children) { $ids += Get-ProcessTreeIds $child.ProcessId }
    return $ids
}

# 1) 识别本项目进程：app.launch / app.worker / uvicorn app.main
$procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Name -in @('python.exe', 'pythonw.exe') -and
        ($_.CommandLine -match '-m\s+app\.launch' -or
         $_.CommandLine -match '-m\s+app\.worker' -or
         $_.CommandLine -match '-m\s+uvicorn\s+app\.main')
    }

if (-not $procs) {
    Write-Host '没有发现正在运行的直播助手进程。' -ForegroundColor DarkGray
    exit 0
}

# 2) 收集整棵进程树（覆盖启动器拉起的子进程与孤儿）
$ids = @()
foreach ($p in $procs) { $ids += Get-ProcessTreeIds $p.ProcessId }
$ids = @($ids | Sort-Object -Unique)

# 3) 停止
foreach ($id in $ids) {
    try { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch { }
}
Start-Sleep -Milliseconds 800

# 4) 清理临时 demo 配置
Get-ChildItem -Path $env:TEMP -Filter 'zbzs-demo-*.env' -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction SilentlyContinue

# 5) 核对端口
$conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($conn) {
    $left = (($conn | Select-Object -ExpandProperty OwningProcess -Unique) -join ', ')
    Write-Host ("端口 {0} 仍被占用（PID {1}），可能是其他程序。" -f $Port, $left) -ForegroundColor Yellow
    exit 1
} else {
    Write-Host ("已停止 {0} 个进程，端口 {1} 已释放。" -f $ids.Count, $Port) -ForegroundColor Green
    exit 0
}
