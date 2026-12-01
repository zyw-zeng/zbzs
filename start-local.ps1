param(
    [ValidateSet('demo', 'env')]
    [string]$Mode = 'demo',
    [string]$EnvFile = '',
    [ValidateRange(1, 65535)]
    [int]$ApiPort = 8010,
    [ValidateRange(1, 65535)]
    [int]$WebPort = 3000,
    [switch]$OpenBrowser,
    [switch]$NoWeb
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendRoot = Join-Path $ProjectRoot 'backend'
$WebRoot = Join-Path $ProjectRoot 'web'
$Python = Join-Path $BackendRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python)) {
    $Python = (Get-Command python -ErrorAction SilentlyContinue).Source
}
if (-not $Python) {
    throw '没有找到 Python。请先运行 README 中的环境安装步骤。'
}

$ApiLog = Join-Path $env:TEMP "zbzs-api-$ApiPort.log"
$ApiErrorLog = Join-Path $env:TEMP "zbzs-api-$ApiPort.err.log"
$WebLog = Join-Path $env:TEMP "zbzs-web-$WebPort.log"
$WebErrorLog = Join-Path $env:TEMP "zbzs-web-$WebPort.err.log"
$DemoEnv = $null
$ApiProcess = $null
$WebProcess = $null

function Get-ProcessTreeIds([int]$RootId) {
    $ids = @($RootId)
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$RootId" -ErrorAction SilentlyContinue)
    foreach ($child in $children) { $ids += Get-ProcessTreeIds $child.ProcessId }
    return $ids
}

function Stop-ChildProcess([System.Diagnostics.Process]$Process, [int]$Port) {
    $ids = @()
    if ($null -ne $Process) { $ids += Get-ProcessTreeIds $Process.Id }
    foreach ($id in ($ids | Sort-Object -Unique)) {
        try { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } catch { }
    }
}

function Test-HttpReady([string]$Url) {
    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Wait-HttpReady([string]$Url, [System.Diagnostics.Process]$Process, [string]$Label, [string]$ErrorLog) {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($null -ne $Process -and $Process.HasExited) {
            $detail = if (Test-Path -LiteralPath $ErrorLog) { Get-Content -LiteralPath $ErrorLog -Tail 20 -ErrorAction SilentlyContinue } else { @() }
            throw "$Label 启动失败。$($detail -join [Environment]::NewLine)"
        }
        if (Test-HttpReady $Url) { return }
        Start-Sleep -Milliseconds 250
    }
    $detail = if (Test-Path -LiteralPath $ErrorLog) { Get-Content -LiteralPath $ErrorLog -Tail 20 -ErrorAction SilentlyContinue } else { @() }
    throw "$Label 未在 30 秒内就绪。$($detail -join [Environment]::NewLine)"
}

try {
    if (-not (Test-Path -LiteralPath $BackendRoot)) { throw "未找到后端目录 $BackendRoot" }
    if (-not $NoWeb -and -not (Test-Path -LiteralPath $WebRoot)) { throw "未找到网页目录 $WebRoot" }

    if ($Mode -eq 'demo') {
        $DemoEnv = Join-Path $env:TEMP "zbzs-demo-$PID.env"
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
            throw "真实配置文件不存在。请使用 -EnvFile 指定，或在 backend\.env 创建配置。"
        }
    }

    $ApiArguments = @('-m', 'app.launch', '--env-file', $SelectedEnv, 'serve', '--migrate', '--host', '127.0.0.1', '--port', "$ApiPort")
    $ApiProcess = Start-Process -FilePath $Python -ArgumentList $ApiArguments -WorkingDirectory $BackendRoot -WindowStyle Hidden -RedirectStandardOutput $ApiLog -RedirectStandardError $ApiErrorLog -PassThru
    Wait-HttpReady "http://127.0.0.1:$ApiPort/readyz" $ApiProcess 'API' $ApiErrorLog

    if (-not $NoWeb) {
        $WebArguments = @('-m', 'http.server', "$WebPort", '--bind', '127.0.0.1', '--directory', $WebRoot)
        $WebProcess = Start-Process -FilePath $Python -ArgumentList $WebArguments -WorkingDirectory $ProjectRoot -WindowStyle Hidden -RedirectStandardOutput $WebLog -RedirectStandardError $WebErrorLog -PassThru
        Wait-HttpReady "http://127.0.0.1:$WebPort/" $WebProcess '网页后台' $WebErrorLog
    }

    Write-Host ''
    Write-Host '直播助手已启动' -ForegroundColor Green
    Write-Host "API    http://127.0.0.1:$ApiPort"
    if (-not $NoWeb) { Write-Host "网页   http://127.0.0.1:$WebPort" }
    if ($Mode -eq 'demo') {
        Write-Host '演示管理员账号 demo_admin / Demo-admin-pass-123' -ForegroundColor Yellow
    }
    Write-Host '按 Ctrl+C 停止本次启动的服务。' -ForegroundColor DarkGray
    if ($OpenBrowser -and -not $NoWeb) { Start-Process "http://127.0.0.1:$WebPort/" }

    while ((Test-HttpReady "http://127.0.0.1:$ApiPort/readyz") -and
        ($NoWeb -or (Test-HttpReady "http://127.0.0.1:$WebPort/"))) {
        Start-Sleep -Seconds 1
    }
} finally {
    Stop-ChildProcess $WebProcess $WebPort
    Stop-ChildProcess $ApiProcess $ApiPort
    if ($DemoEnv -and (Test-Path -LiteralPath $DemoEnv)) {
        Remove-Item -LiteralPath $DemoEnv -Force -ErrorAction SilentlyContinue
    }
}
