# 抖音直播助手

项目包含 FastAPI 后端、管理员与商户 Web、Kotlin Android 客户端。产品与原型见[设计资料](docs/README.md)，接口与状态约定见[后端详细设计](docs/backend-design.zh-CN.md)。

## 启动本地联调

安装 Python 3.12。在 PowerShell 中使用项目内的虚拟环境。测试数据库和音频资产进入本机忽略目录。

```powershell
cd backend
python -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements-dev.txt
New-Item -ItemType Directory -Path data -Force | Out-Null
$env:ZBZS_DEV_MODE = '1'
$env:ZBZS_DEMO_GRANTS = '1'
$env:ZBZS_FIXTURE_SOURCE = '1'
$env:ZBZS_DATABASE_URL = 'sqlite+pysqlite:///./data/zbzs.sqlite3'
$env:ZBZS_MEDIA_DIR = './data/media'
$env:ZBZS_SIGNING_KEY = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$env:ZBZS_BOOTSTRAP_ADMIN_USERNAME = 'platform-admin'
$localAdminPassword = Read-Host -AsSecureString '输入至少 12 个字符的本机管理员密码'
$env:ZBZS_BOOTSTRAP_ADMIN_PASSWORD = [System.Net.NetworkCredential]::new('', $localAdminPassword).Password
Remove-Variable localAdminPassword
& $python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

打开 `http://127.0.0.1:8010`，用刚设置的账号进入管理员页面。创建商户并交付页面一次展示的初始密码。商户登录 Web，在直播间添加 `demo-room`，再创建并发布此房间的 FAQ。Android 使用同一个商户账号登录，注册安装实例并连接设备通道。Android 模拟器访问宿主机可用 `http://10.0.2.2:8010`，服务需监听模拟器可达的接口。实体设备应使用部署后的 HTTPS 地址。

开发模式下，SQLite 启动时运行 Alembic 迁移。已有的上一版联调数据库会先比对已知旧表结构，再接入迁移历史和更新字段，保留原有账号及场次数据。

本地联调开关生成已授权的演示房间。API 测试通过显式的联调评论入口触发已发布 FAQ，并向设备交付一段测试音用于核对 WSS、媒体和回执。真实抖音连通与观众侧 USB 入流走独立验收。

商户可在 Web「直播配置」或 Android「回复」中为同一授权直播间维护商品资料。示例为商品 `轻行椅`、主题 `包装`、关键词 `包装`、审核答复 `轻行椅含独立收纳袋。`。保存并发布后，评论 `轻行椅的包装是什么？` 可命中该资料。Android 的最近弹幕和商户 Web 单场明细可核对回复动作及所用版本。涉及价格、库存或限期活动的资料请按实际有效期设置截止时间。

连续讲解也在这两个页面编辑和发布。每行一句，设置每轮完成后的等待秒数。Android 在值守场次开启讲解后，互动回复会在句末插入。要让当前句播完再停，使用「关闭空闲讲解」。需要立即停声音时，使用「人工接管」或「暂停」。本地联调模式播放测试音。

## PostgreSQL 数据库

设置 `ZBZS_DATABASE_URL` 为项目 PostgreSQL 连接串，设置签名密钥和首个管理员，再在 `backend` 运行迁移。部署方式和权限见设计文档。密钥应保留稳定，轮换时按会话失效计划处理。

```powershell
& $python -m alembic upgrade head
& $python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

## 接入授权房间

API 和独立 worker 使用相同的数据库配置与 `ZBZS_MEDIA_DIR`。正式环境在私网运行 douyinLive v2.3.2，使用受控密钥设置 `ZBZS_DOUYINLIVE_API_KEY`，并通过 HTTPS/WSS 网关提供 Web 和 Android 访问。在 API 和 worker 的环境中配置同一组下游地址，关闭联调开关。

```powershell
$env:ZBZS_DOUYINLIVE_HTTP_URL = 'http://127.0.0.1:1088'
$env:ZBZS_DOUYINLIVE_WS_URL = 'ws://127.0.0.1:1088'
Remove-Item Env:ZBZS_FIXTURE_SOURCE, Env:ZBZS_DEMO_GRANTS -ErrorAction SilentlyContinue
& $python -m app.worker
```

在 `backend` 使用 `app.provision room-grant` 将批准的网页房间标识、有效期和内部审批编号录入目标商户工作区。首次验收选 `--shadow-only`。用 `app.provision voice` 录入批准的 MiniMax 音色，商户在直播设置内选中它。两个命令的 `--help` 可查看参数。审批编号使用内部引用即可。

用 Android 商户账号创建影子场次并启动。场次需要同时收到 HTTP 当前场次核验结果与 WebSocket 开播通知。发一条可辨认的新评论，检查文本、平台时间和 UTC 接收时间。商户也可通过 `GET /api/v1/live/app/sessions/{id}/comments?limit=10` 查看已接收的评论，使用 Android 登录凭据。实际房间和连接状态由固定版本的 douyinLive 提供。 [HTTP 接口](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/http-api.md) · [WebSocket 接口](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/websocket-client.md)

核验实际场次 ID、稳定消息 ID 和评论时间后，可将 `ZBZS_DOUYINLIVE_TIMESTAMP_UNIT` 设置为核验得到的 `seconds` 或 `milliseconds`，`ZBZS_DOUYINLIVE_TIMESTAMP_FIELD` 支持 `common.createTime` 与 `eventTime`。对应的房间授权需要 `--allow-playback`。供应商密钥通过 `ZBZS_MINIMAX_API_KEY` 注入 worker，端点和模型可分别用 `ZBZS_MINIMAX_ENDPOINT`、`ZBZS_MINIMAX_MODEL` 调整。检查已发布 FAQ、USB 路由和独立观众端的收音，再核对停止、设备拔出和采集断线。 [MiniMax 同步语音合成接口](https://platform.minimax.cn/docs/api-reference/speech-t2a-http)

`python -m app.preflight` 可在开场前检查迁移、房间授权、worker、来源及送音配置。默认读取本地配置和数据库，使用 `--probe-source` 或 `--observe-seconds` 时才访问该授权房间的下游评论服务。测试观众发送评论后可对照 Android「场次诊断」、Web「送音链路」及观众端收听结果。[现场联调与验收](docs/field-acceptance.zh-CN.md)

## 定向验证

```powershell
& $python -m pytest -q
```

Android 工程位于 [android](android/)。线下真机验收需准备目标机型、UAC 回送固件及独立观众设备。

## 启用模型辅助回复

商户在 Web「直播配置」或 Android「回复」选择关闭、仅记录或播报已审回复。房间的审批允许外部模型处理相关内容后，用 `app.provision room-grant --allow-model` 录入权限，参数见命令的 `--help`。关闭模型用途时使用 `--deny-model`。只修改模型用途时沿用原有效期，保持其他授权范围。

将 `ZBZS_DEEPSEEK_API_KEY` 注入 worker，可用 `ZBZS_DEEPSEEK_MODEL` 设置模型。优先在影子场次核对结果。已有 FAQ 和关键词规则优先执行。模型按候选编号选择主题，服务器按已发布的原文和当前授权决定是否派发。选择仅记录或运行影子场次时，结果显示在最近评论中。[DeepSeek JSON 输出](https://api-docs.deepseek.com/guides/json_mode/)

## 运行诊断与留存

平台管理员登录后打开「运行诊断」。页面按刷新时刻提供 worker 心跳、评论源和设备状态、待播任务、最后回执与近 15 分钟故障。已连接的直播间可能暂时没有新评论。语音与模型的配置标记用于核对 worker 是否已取得对应配置。

在受信任的运行主机上显式设置目标 `ZBZS_DATABASE_URL`。清理音频也需设置 `ZBZS_MEDIA_DIR` 为 API 和 worker 使用的同一个专用目录。在 `backend` 预演，确认结果符合房间授权的留存时间后，再执行同一命令并加 `--apply`。

```powershell
& $python -m app.retention --media-hours 48 --comment-days 7
```

可单独指定其中一个期限。清理保留场次、任务、回执、统计和评论的决策依据。已到期的终态语音按记录和文件时间核对后删除。需要处理陈旧且无任务的临时文件时，显式加 `--orphan-tmp`，并保留 `--media-hours`。
