param(
    [ValidateSet('demo', 'env')]
    [string]$Mode = 'demo',
    [string]$EnvFile = '',
    [ValidateRange(1, 65535)]
    [int]$ApiPort = 8010,
    [switch]$NoWeb,
    [switch]$OpenBrowser
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendRoot = Join-Path $ProjectRoot 'backend'
$WebRoot = Join-Path $ProjectRoot 'web-vue'

$Python = Join-Path $BackendRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) { $Python = (Get-Command python -ErrorAction SilentlyContinue).Source }
if (-not $Python) { throw '没有找到 Python，请先安装后端环境。' }

$Node = (Get-Command node.exe -ErrorAction SilentlyContinue).Source
if (-not $Node) { $Node = (Get-Command node -ErrorAction SilentlyContinue).Source }
if (-not $NoWeb -and -not $Node) { throw '没有找到 node（前端热更新需要 Node.js），可用 -NoWeb 只启动后端。' }

# 组装环境配置
$DemoEnv = $null
if ($Mode -eq 'demo') {
    $DemoEnv = Join-Path $env:TEMP "zbzs-$PID.env"
    @"
ZBZS_DATABASE_URL=sqlite+pysqlite:///./local-preview-run.sqlite3
ZBZS_SIGNING_KEY=local-demo-signing-key-12345678901234567890
ZBZS_BOOTSTRAP_ADMIN_USERNAME=demo_admin
ZBZS_BOOTSTRAP_ADMIN_PASSWORD=Demo-admin-pass-123
ZBZS_MEDIA_DIR=./data/media
ZBZS_DEV_MODE=1
ZBZS_DEMO_GRANTS=1
ZBZS_FIXTURE_SOURCE=1
ZBZS_DOUYINLIVE_HTTP_URL=
ZBZS_DOUYINLIVE_WS_URL=
ZBZS_DOUYINLIVE_API_KEY=
ZBZS_DOUYINLIVE_TIMESTAMP_UNIT=
ZBZS_DOUYINLIVE_TIMESTAMP_FIELD=common.createTime
"@ | Set-Content -LiteralPath $DemoEnv -Encoding utf8
    $SelectedEnv = $DemoEnv
} else {
    $SelectedEnv = if ($EnvFile) { (Resolve-Path -LiteralPath $EnvFile).Path } else { Join-Path $BackendRoot '.env' }
    if (-not (Test-Path -LiteralPath $SelectedEnv)) {
        throw "真实配置文件不存在。请用 -EnvFile 指定，或在 backend\.env 创建配置。"
    }
}

$ApiLog = Join-Path $env:TEMP "zbzs-api-$ApiPort.log"
$WebLog = Join-Path $env:TEMP "zbzs-web-dev.log"
$Api = $null
$Web = $null

function Get-ProcessTreeIds([int]$RootId) {
    $ids = @($RootId)
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$RootId" -ErrorAction SilentlyContinue)
    foreach ($child in $children) { $ids += Get-ProcessTreeIds $child.ProcessId }
    return $ids
}

try {
    Write-Host '启动后端（--reload 热更新）…' -ForegroundColor Cyan
    $Api = Start-Process -FilePath $Python -ArgumentList @('-m', 'app.launch', '--env-file', $SelectedEnv, 'serve', '--migrate', '--reload', '--host', '127.0.0.1', '--port', "$ApiPort") -WorkingDirectory $BackendRoot -WindowStyle Hidden -RedirectStandardOutput $ApiLog -RedirectStandardError "$ApiLog.err" -PassThru

    if (-not $NoWeb) {
        Write-Host '启动前端（Vite HMR 热更新）…' -ForegroundColor Cyan
        $Web = Start-Process -FilePath $Node -ArgumentList @('node_modules\vite\bin\vite.js') -WorkingDirectory $WebRoot -WindowStyle Hidden -RedirectStandardOutput $WebLog -RedirectStandardError "$WebLog.err" -PassThru
    }

    Write-Host ''
    Write-Host '开发环境已启动（前后端热更新）' -ForegroundColor Green
    if (-not $NoWeb) { Write-Host "前端（Vite HMR）  http://127.0.0.1:5173/" -ForegroundColor Green }
    Write-Host "后端（uvicorn --reload）  http://127.0.0.1:$ApiPort/" -ForegroundColor Green
    if ($Mode -eq 'demo') { Write-Host '演示管理员  demo_admin / Demo-admin-pass-123' -ForegroundColor Yellow }
    Write-Host '改 web-vue/src → 浏览器即时刷新；改 backend/app → API 自动重启' -ForegroundColor DarkGray
    Write-Host '按 Ctrl+C 停止。' -ForegroundColor DarkGray

    if ($OpenBrowser) { Start-Process (if ($NoWeb) { "http://127.0.0.1:$ApiPort/" } else { 'http://127.0.0.1:5173/' }) }

    while ($null -ne $Api -and -not $Api.HasExited) { Start-Sleep -Seconds 1 }
    if (-not $NoWeb -and $null -ne $Web -and $Web.HasExited) { Write-Host '前端进程已退出。' -ForegroundColor Red }
} finally {
    # 停止整个进程树（含 app.launch 拉起的 uvicorn、node 拉起的 vite 子进程）
    $ids = @()
    foreach ($p in @($Api, $Web)) {
        if ($null -ne $p) { $ids += Get-ProcessTreeIds $p.Id }
    }
    # 兜底：按命令行匹配本项目进程，避免留下孤儿
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -in @('python.exe', 'pythonw.exe') -and ($_.CommandLine -match '-m\s+app\.launch' -or $_.CommandLine -match '-m\s+app\.worker' -or $_.CommandLine -match 'uvicorn\s+app\.main' -or $_.CommandLine -match 'console_server\.py' -or $_.CommandLine -match 'multiprocessing\.spawn import spawn_main')) -or
        ($_.Name -eq 'node.exe' -and $_.CommandLine -match 'node_modules\\vite\\bin\\vite\.js')
    } | ForEach-Object { $ids += $_.ProcessId }
    foreach ($id in ($ids | Sort-Object -Unique)) {
        try { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch { }
    }
    if ($DemoEnv -and (Test-Path -LiteralPath $DemoEnv)) { Remove-Item -LiteralPath $DemoEnv -Force -ErrorAction SilentlyContinue }
}
