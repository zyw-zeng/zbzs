param(
    [ValidateRange(1, 65535)]
    [int]$ApiPort = 8010,
    [ValidateRange(1, 65535)]
    [int]$WebPort = 5173,
    [ValidateRange(1, 65535)]
    [int]$ConsolePort = 8090
)

$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'

function Get-ProcessTreeIds([int]$RootId) {
    $ids = @($RootId)
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$RootId" -ErrorAction SilentlyContinue)
    foreach ($child in $children) { $ids += Get-ProcessTreeIds $child.ProcessId }
    return $ids
}

# 识别本项目进程：后端 + worker + uvicorn + 控制台 + 前端 vite
$procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object {
        $_.CommandLine -match '-m\s+app\.launch' -or
        $_.CommandLine -match '-m\s+app\.worker' -or
        $_.CommandLine -match 'uvicorn\s+app\.main' -or
        $_.CommandLine -match 'console_server\.py' -or
        $_.CommandLine -match 'multiprocessing\.spawn import spawn_main' -or
        ($_.Name -eq 'node.exe' -and $_.CommandLine -match 'vite')
    }

if (-not $procs) {
    Write-Host '没有发现运行中的直播助手进程。' -ForegroundColor DarkGray
    exit 0
}

$ids = @()
foreach ($p in $procs) { $ids += Get-ProcessTreeIds $p.ProcessId }
$ids = @($ids | Sort-Object -Unique)

foreach ($id in $ids) { try { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch { } }
Start-Sleep -Milliseconds 800

# 清理临时环境配置
Get-ChildItem -Path $env:TEMP -Filter 'zbzs-*.env' -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction SilentlyContinue

# 核对端口释放
$leftover = @()
foreach ($port in @($ApiPort, $WebPort, $ConsolePort)) {
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($conn) { $leftover += "$port (PID $($conn.OwningProcess -join ','))" }
}

if ($leftover) {
    Write-Host ("以下端口仍被占用（可能是其他程序）：{0}" -f ($leftover -join ', ')) -ForegroundColor Yellow
    exit 1
} else {
    Write-Host ("已停止 {0} 个进程，端口已释放。" -f $ids.Count) -ForegroundColor Green
    exit 0
}
