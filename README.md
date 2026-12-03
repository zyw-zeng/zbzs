# 抖音直播助手

项目包含 FastAPI 后端、Vue 3 管理员与商户 Web、Kotlin Android 客户端，以及保留兼容性的原生 Web 入口。

[设计资料总览](docs/README.md) · [可点击原型](docs/android-live-assistant-prototype.zh-CN.html) · [历史方案与原型](docs/archive/README.md) · [后端详细设计](docs/backend-design.zh-CN.md)

## 本机一键启动

首次启动前完成 `backend/.venv` 安装。双击根目录 `start-local.bat`，或在 PowerShell 执行下面的命令。

```powershell
./start-local.ps1 -OpenBrowser
```

默认启动本机演示模式。API 地址为 `http://127.0.0.1:8010`，网页后台地址为 `http://127.0.0.1:3000`。演示管理员账号为 `demo_admin`，密码为 `Demo-admin-pass-123`。启动脚本会自动执行数据库迁移，并在退出时停止本次启动的 API 和网页服务。

Vue 控制台位于 `web-vue/`，开发时在另一个终端执行 `npm install` 后运行 `npm run dev`，默认地址为 `http://127.0.0.1:5174`，Vite 会把 `/api` 代理到本机 API 的 8010 端口。原生 `web/` 入口仍由一键启动脚本提供。

使用真实实例配置时，执行 `./start-local.ps1 -Mode env -EnvFile ./backend/.env -OpenBrowser`。调整端口可传 `-ApiPort` 和 `-WebPort`，只启动 API 可传 `-NoWeb`。真实模式需要先完成 `backend/.env`，演示模式不会连接 douyinLive 或外部供应商。

### 本机运维监控台

双击根目录 `start-console.bat` 启动一个独立的监控页面，默认地址 `http://127.0.0.1:8090`。它只依赖标准库，与被监控的后端无关，可在同一台机器上：

- 查看后端状态：就绪 `/readyz`、存活 `/healthz`、运行进程（PID + 命令行）、端口占用、运行时长。
- 一键启动 / 停止 / 重启后端，复用 `start-local.ps1` / `stop-local.ps1`，默认 demo 模式。
- 实时查看后端日志（`%TEMP%\zbzs-api-8010.log` 与 `.err.log`），支持标准输出/错误输出切换、自动跟随、关键字过滤、行数选择、清空与下载。
- 打开网页后台、查看演示管理员账号。

停止监控台用 `stop-console.bat`。监控台退出不会停止后端服务。监控真实配置时用 `start-console.bat --mode env --env-file backend\.env`，或运行 `python manage\console_server.py --help` 查看全部参数。

## 部署真实房间试点

在 Windows PowerShell 中进入 `backend`，安装 Python 3.12 的运行依赖。准备 PostgreSQL 数据库及固定版本的[私网评论服务 douyinLive v2.3.2](docs/douyinlive-deployment.zh-CN.md)。通过 [Caddy HTTPS/WSS 网关](docs/https-deployment.zh-CN.md)向 Web 和 Android 提供访问。

```powershell
cd backend
python -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

在 `.env` 填写 PostgreSQL 连接串、至少 32 字节的稳定签名密钥和下游服务地址及密钥。初次建立平台管理员时填写账号和至少 12 个字符的密码。API 和 worker 共用数据库及专用媒体目录。Windows 试点的媒体目录使用较短的绝对路径，例如 `D:\zbzs-media`，为语音临时文件名留出长度。建议限制 `.env` 的文件访问权限。Git 已忽略实例配置，版本库只保留[空白配置样例](backend/.env.example)。

启动器读取 UTF-8 的 `KEY=value` 配置，每个 `ZBZS_*` 键写一次。文件内的键覆盖当前进程的同名环境变量，`KEY=` 也会覆盖。未列出的键从当前环境继承。`$VAR` 和 `${VAR}` 在值中保持原样。使用实例专用 `.env`，让启动、维护和现场预检共用一份配置。

启动器会分别提示配置文件不存在、文件路径或权限使其无法打开，以及文件内容编码无效。首次部署按上面的命令从样例建立实例文件，再填写试点配置。

依次执行下面的命令，每条成功后再继续。

```powershell
& $python -m app.launch --env-file .env check
& $python -m app.launch --env-file .env check --probe-source
& $python -m app.launch --env-file .env migrate
& $python -m app.launch --env-file .env serve --host 127.0.0.1 --port 8010
```

`check` 只校验配置值。加 `--probe-source` 会核对评论服务的版本、密钥、能力和实际 WebSocket 地址上的入口响应。首次部署及版本升级先执行 `migrate`，也可在此次启动中使用 `serve --migrate --host 127.0.0.1 --port 8010`。`serve` 在启动 API 前，以当前运行账号试写、原子替换、读回并清理私有音频目录中的测试文件。若报告 `ZBZS_MEDIA_DIR` 检查失败，核对目标是否为专用目录，以及该账号能否读写、替换和删除文件。

同一 PostgreSQL 库收到多个在线迁移命令时，按事务顺序执行。后到的命令等待当前迁移提交或回滚，再读取当时的版本并执行所需步骤。

目录检查通过后，`serve` 启动 API 并等待 `/readyz`，真实来源已配置时再启动 worker。演示配置只启动 API。等启动器输出 `status` 为 `ready` 后再访问服务。在前台按 Ctrl+C 停止本次 `serve` 启动的进程。若只需自检，在同一 `serve` 命令加 `--verify-only`，启动器核对 API 就绪及本次启动的 worker 心跳后自行退出。

现场预检返回 `checks.database=migration_needed` 时，数据库可访问，迁移记录缺失或版本待更新。使用同一 `.env` 执行 `migrate` 后重查。返回 `unavailable` 时，先核对连接、权限和数据库可读性。[现场预检](docs/field-acceptance.zh-CN.md#1-核对评论源)

源模式首次就绪后，启动器持续检查本批 worker。worker 退出，或进程仍在但连续两次确认心跳已失效时，启动器回收旧进程并从 6 秒后开始重试，连续失败时逐次增加等待，最长 60 秒。API 进程继续运行。排查时按 `worker_exited` 或 `worker_heartbeat_stalled` 区分原因，并用 `worker_restart_scheduled`、`worker_restart_failed` 和 `worker_restarted` 对照管理页的 worker 编号。旧来源租约到期后，值守场次暂停并废弃旧任务。新 worker 就绪后，由管理员在 Android 核对并恢复。API 进程提前退出时，启动器结束同批进程并返回失败。[停声与恢复验收](docs/field-acceptance.zh-CN.md#4-验证停声)

API 就绪请求和 worker 心跳查询在后台进行。启动器按 `--startup-timeout` 等待各进程就绪，同时检查子进程是否已退出。请求尚未完成时，就绪期限仍然有效。回收 worker 后最多等待 2 秒确认停止记录，数据库连接阻塞时按心跳到期更新诊断。另行执行的迁移有自己的运行时间。

填写自定义 `ZBZS_MINIMAX_ENDPOINT` 或阿里云 CosyVoice 的工作空间地域端点 `ZBZS_COSYVOICE_ENDPOINT` 时使用有效的 HTTPS 地址，并将对应 API 密钥单独填入 `ZBZS_MINIMAX_API_KEY` 或 `ZBZS_COSYVOICE_API_KEY`。百炼工作流使用 `ZBZS_BAILIAN_API_KEY` 和可选的 `ZBZS_BAILIAN_ENDPOINT`，工作区应用 ID 在商户配置中保存。启动检查报告错误时只显示变量名。开播检查中的语音服务配置表示地址、密钥和模型通过本地校验，供应商访问及音色权限通过试听确认。仅观察评论的试点可先留空语音凭据。

多房间试点可在实例 `.env` 用 `ZBZS_REPLY_SYNTHESIS_CONCURRENCY` 设置每个 worker 的互动回复合成并发数，允许 1 至 8，默认 1。按语音服务的配额和现场负载选择，讲解合成另占一个位置。修改后重启对应 worker，再核对运行诊断的待发队列和起播回执。

管理员可在「用户管理 → 商户详情 → 每日服务调用额度」分别设置语音合成与工作流调用的日上限，留空为不限，设为 0 时暂停对应调用的新请求。语音额度覆盖当前选定的供应商（MiniMax 或阿里云 CosyVoice），切换供应商不拆分额度。商户 Web「直播配置」和 Android「我的 → 今日服务调用」可查看工作区尝试次数及北京时间重置时刻。网页备音和 `prewarm_faq`、`prewarm_narration` 会返回 `quota_exhausted` 表示本批因额度跳过的条数。[额度计数与超限处理](docs/backend-design.zh-CN.md#74-工作区每日服务调用额度)

## 接入已授权的房间

管理员在 Web「用户管理」创建商户，打开该商户详情的「房间授权」，录入已获准的网页房间标识、非密审批编号和有效期。首次录入默认只观察评论。商户在 Web 或 Android 查看待添加的获准房间，确认添加时名称可留空。首次添加可以同时设为共享默认，另一端同步后继续运行房间预检。

命令行也可录入同一份授权。回到 `backend` 目录，设置 `$python = '.\.venv\Scripts\python.exe'`，使用同一实例的 `.env`。

```powershell
$actor = '替换为平台管理员账号'
$workspace = '替换为商户账号或工作区 UUID'
$roomKey = '替换为已获准的网页房间标识'
$approval = '替换为非密审批编号'
$validUntil = '替换为有效期，格式 YYYY-MM-DD'
& $python -m app.launch --env-file .env run provision room-grant --actor $actor --workspace $workspace --room-key $roomKey --authorization-ref $approval --valid-until $validUntil --shadow-only
```

房间已添加后观察真实评论。

```powershell
& $python -m app.launch --env-file .env run preflight --workspace $workspace --room-key $roomKey --observe-seconds 20
```

命令行在探测前后核对房间授权、绑定和 worker 状态，每次数据库检查最多等待 5 秒。初查返回 `database=unavailable` 时跳过探测。探测后复核超时会清除样本并返回 `source_probe=authorization_unconfirmed`。返回 `authorization_changed` 或 `authorization_unconfirmed` 时，先核对当前授权和数据库，再重新观察。

如果商户资格或房间授权先于观察窗口到期，预检会在该截止点停止下游读取，并复核授权。Web 和 Android 的检查也使用当前登录的到期时间。

商户也可在 Web「直播配置 → 授权直播间」或 Android「开播检查」点「检查弹幕接入」。页面展示房间状态、10 秒观察结果和收到评论的时间。网页一次检查最多等待 20 秒，超时后可点「重新检查」。确认开播或开始影子观察仍需单独操作。

首次接入时，可以给上面的预检命令加 `--diagnose-timestamps`。请在观察窗口内发送数条新评论，核对 `timestamp_evidence` 中的候选时间字段、单位和消息标识计数。配置后，再按现场步骤复查 `fresh_comment`。[评论源验收](docs/field-acceptance.zh-CN.md#1-核对评论源)

拿到目标平台场次、稳定消息标识和实际评论时间后，再按核验所得值设置 `ZBZS_DOUYINLIVE_TIMESTAMP_UNIT` 与 `ZBZS_DOUYINLIVE_TIMESTAMP_FIELD`。获准播报后，在商户详情更新房间授权并启用播报。使用命令行时，将 `--shadow-only` 替换为 `--allow-playback`。外部模型许可单独录入。 [douyinLive HTTP 接口](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/http-api.md) · [douyinLive WebSocket 接口](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/websocket-client.md)

正式来源的新商户初始音色列表和默认音色均为空。在实例配置中填写 `ZBZS_MINIMAX_API_KEY`。管理员进入「用户管理 → 商户详情 → 商户音色」，点「录入音色」，填写已获准的 MiniMax 音色 ID 及商户可读的名称。商户在 Web 刷新音色列表或在 Android 同步配置，试听后另行保存为工作区默认音色。[MiniMax 语音接口](https://platform.minimax.cn/docs/api-reference/speech-t2a-http)

管理员可在「商户音色」停用已经失去使用资格的音色。受影响的值守场次会暂停。若停用的是默认音色，共享默认值会清空。商户保存可用音色后，在 Android 重新执行开播检查并手动确认恢复。重新取得使用资格的音色可以恢复启用，商户可再将它选为默认。

运维也可在同一实例使用命令行录入。

```powershell
$voiceId = '替换为获准使用的 MiniMax 音色 ID'
& $python -m app.launch --env-file .env run provision voice --actor $actor --workspace $workspace --provider-voice-id $voiceId --label '试点音色'
```

现场按[验收清单](docs/field-acceptance.zh-CN.md)分别检查房间权限、真实评论、Android USB 和独立观众听音。

### 开播前核对授权期限

商户可在 Web「直播配置 → 授权直播间 → 检查授权时长」选择模式和预计分钟数。Android 在选定房间的「开播检查」填写分钟数并点「核对计划时长」。检查以服务端时间起算，按北京时间显示预估结束、授权截止和限制来源。实际开场或恢复通过场控确认。

运维人员可用试点实例的同一份配置和获准房间执行以下预检。示例检查未来 90 分钟。

```powershell
& $python -m app.launch --env-file .env run preflight --workspace $workspace --room-key $roomKey --mode attended --planned-minutes 90
```

计划结束时仍须有有效授权。若账号资格或房间授权在计划结束时或此前到期，结果为 `expires_by_plan_end`。按返回的限制来源调整安排或请管理员续期。仅获准观察的房间可改用 `--mode shadow` 检查。命令读取数据库和本机配置，另加观测参数才会连接评论源。[现场验收](docs/field-acceptance.zh-CN.md#1-核对评论源)

### 撤销与恢复房间授权

管理员可在商户详情撤销房间授权，并在「管理记录」查看房间和审批编号。撤权阻止再次开场，并使当前场次的评论采集和播报失效。仍允许观察评论时，可单独关闭播报权限，正在播报的值守场次会停止。命令行使用以下撤权命令。

```powershell
$revokeApproval = '替换为撤权审批编号'
& $python -m app.launch --env-file .env run provision room-revoke --actor $actor --workspace $workspace --room-key $roomKey --authorization-ref $revokeApproval
```

重新获准后，从商户详情恢复授权，填写新审批编号和有效期。使用命令行时，在 `room-grant` 加 `--restore-revoked`。恢复的房间默认只观察评论，确有相应许可时分别开启播报或外部模型。商户在 Android 重新开场。

## 开播前试算回复

商户在 Web「直播配置 → 常用回复」点击「回复试算」，或在 Android「回复 → 共享问答」选定房间后点击「试算已审回复」。输入一条测试问题即可查看命中的已审答复及发布版本，或核对静默/兜底原因。

规则没有命中且模型模式与房间许可允许时，可以看到本地筛出的候选主题。试算只读取房间配置及已发布资料。发布新版后重新试算，再验证真实弹幕与观众侧收音。[送音验收步骤](docs/field-acceptance.zh-CN.md#3-核对一条真实评论的送音链路)

在 Web「常用回复」点击「批量试算」，为同一房间准备 1 至 20 条问题。每条选择一种预期。

| 预期 | 通过条件 |
| --- | --- |
| 已审答复 | 规则命中的已发布原文与所填答复一致 |
| 规则静默/兜底 | 规则触发静默或兜底话术。启用模型辅助时仍可能找到候选主题 |
| 候选主题 | 所填主题出现在当前规则筛出的本地候选中 |

查看总通过数以及每条问题的实际答复、依据版本或候选主题。发布新版前后可以对同一批示例重复检查。试算只读取已发布内容，候选命中用于衡量本地召回。[批量试算验收](docs/field-acceptance.zh-CN.md#31-批量检查已发布回复)

用「导出用例」保存本次填写的 JSON 文件。下次可导入这份文件，重新选择直播间并试算。文件只含问题与预期，可用脱敏示例维护自己的问题集。以下为用例文件的格式示例。

```json
{
  "cases": [
    {"text": "可以折叠吗", "expect": {"kind": "answer", "value": "可以折叠后收纳。"}},
    {"text": "能帮我处理退款吗", "expect": {"kind": "ignore"}},
    {"text": "轻行椅附袋子吗", "expect": {"kind": "candidate", "value": "包装"}}
  ]
}
```

## 开播前试听音色

在商户 Web「直播配置」或 Android「回复」选择一个启用的音色，再使用试听按钮。API 进程使用同一实例配置中的 MiniMax 语音设置生成固定短句，首次合成可能计入语音服务用量。同一音色与合成配置下，后续可以复用试听音频。另行点「保存音色」可更新共享默认值。

Web 在浏览器本机播放。Android 在设备通道关闭、当前无进行中的助播时，将试听送到实际 USB 路由，可点「停止试听」。本地联调模式输出标注为测试音。

## 复盘漏答并补充常用回复

商户在「数据统计」打开自己的场次，选择「漏答复盘」。对于影子场次，从「观察与未开场记录」进入单场。按页查看需要补充的问答，并在原房间填写标准问题和核实后的答复。填写时去掉观众姓名、联系方式、订单号等个人信息。

保存后可点「打开草稿」，或在 Android「回复」选原房间继续编辑。在原房间单独发布后，新收到且文本匹配的评论会使用该版本。已清理的评论保留接收时间和处理原因。[漏答复盘验收](docs/field-acceptance.zh-CN.md#6-验证漏答复盘)

## 开播前准备常用问答音频

商户在 Web「直播配置 → 音频准备状态」核对房间和默认音色，然后点「准备常用回复音频」并确认。每批最多准备 3 条已发布答复。生成可能产生语音服务用量。确认页返回本批结果，卡片再刷新该房间的实际准备数量。页面查询进展时会沿用该批请求。

准备结果还未确认时，在同次登录中切到数据统计再返回，可从原房间点「查询常用回复准备结果」或「查询讲解话术准备结果」，继续核对该批次。适用于原房间、内容类型和设置版本仍匹配的情况。

平台管理员可在运维环境为已获准送音的房间准备音频。商户先发布常用问答并选好默认音色。沿用上面的 `$workspace`、`$actor` 和 `$roomKey`，先预览待生成数量，再按实际需要执行合成。预览只访问数据库。带 `--apply` 的命令会向已配置的 MiniMax 提交已发布的答复，可能产生用量费用。

```powershell
& $python -m app.launch --env-file .env run prewarm_faq --workspace $workspace --actor $actor --room-key $roomKey --limit 10
& $python -m app.launch --env-file .env run prewarm_faq --workspace $workspace --actor $actor --room-key $roomKey --limit 10 --apply
```

每轮最多请求合成 20 条。预览的 `pending` 是这一批待处理的条数。执行后 `stored` 表示已保存，`stale` 表示期间内容或权限发生变化，`failed` 表示合成失败，`quota_exhausted` 表示当日额度已用完。音频须完整且不超过 12 秒，较长的答复可缩短后重新发布。命令会跳过已有有效音频，后续批次可继续准备剩余问答。发布新版或撤回、切换音色或合成配置后，新任务按当前设置读取缓存或实时合成。直播中的音频继续通过原有设备授权通道下发。

## 开播前准备讲解话术音频

商户在同一面板点「准备讲解话术音频」，按已发布顺序每批准备最多 3 句。准备失败时可先缩短已发布答复或讲解话术，审核新版后再次准备。工作区同时处理一批网页请求，新批次之间至少间隔 15 秒。当前批次结果待核对时可用「查询本批结果」。

商户先为房间发布讲解话术。运维沿用同一实例配置，先预览本批待处理句数，再执行预生成。命令按发布顺序准备讲解句，跳过已有有效音频。每批最多合成 20 句。合成后的单句音频须完整且不超过 4.2 秒，过长时可拆成短句后重新发布。带 `--apply` 的命令会调用已配置的语音服务。

```powershell
& $python -m app.launch --env-file .env run prewarm_narration --workspace $workspace --actor $actor --room-key $roomKey --limit 10
& $python -m app.launch --env-file .env run prewarm_narration --workspace $workspace --actor $actor --room-key $roomKey --limit 10 --apply
```

开场准备时启用讲解，首句可写成开场白，并随整份讲解话术一起准备。场次开始后，播放按已发布时段、弹幕优先级和设备租约调度。

商户可在 Web「直播配置」的常用回复区筛选房间，再查看「音频准备状态」。Android 直播页点「语音准备状态」查看所选房间，点「在网页准备此房间」后可用浏览器登录定位到同一房间。两端按当前默认音色分别统计已发布问答和讲解话术。生成完成后可以刷新，草稿在发布后进入统计。

## 启动本地联调

在单独的 PowerShell 窗口使用项目虚拟环境和本地 SQLite。测试数据库和音频放在本机忽略目录。

```powershell
cd backend
python -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements-dev.txt
New-Item -ItemType Directory -Path data -Force | Out-Null
$env:ZBZS_DEV_MODE = '1'
$env:ZBZS_DEMO_GRANTS = '1'
$env:ZBZS_FIXTURE_SOURCE = '1'
Remove-Item Env:ZBZS_DOUYINLIVE_HTTP_URL, Env:ZBZS_DOUYINLIVE_WS_URL, Env:ZBZS_DOUYINLIVE_API_KEY -ErrorAction SilentlyContinue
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

发现正在使用的问答有误时，商户可在 Web「常用回复」或 Android「共享问答」撤回已发布版本。服务端保留草稿并停止旧回复任务。若旧回复已下发，先检查 Android 已停声，再由管理员确认恢复。草稿修改后可重新发布。

多人短时间问同一个问题时，系统在同场的 8 秒窗口内合并相同依据和音色的回复。Android 最近弹幕和 Web 单场明细仍会记录各条评论，并标明重复问题已跳过。

商户在 Web「直播配置」或「数据统计」可查看本工作区的 Android 在线数、USB 就绪数和快照时间。所选直播间与统计日期不影响该设备快照。

换机时可在商户 Web「直播配置 → 管理设备」按设备编号和登记时间核对旧安装，填写原因并确认停用。停用使该安装的设备通道、场次租约和旧音频失效。新设备用同一商户账号正常登录登记，管理员可在该商户的管理记录中核对停用原因。

商户可在 Web「直播配置」或 Android「回复」中为同一授权直播间维护商品资料。示例为商品 `轻行椅`、主题 `包装`、关键词 `包装`、审核答复 `轻行椅含独立收纳袋。`。保存并发布后，评论 `轻行椅的包装是什么？` 可命中该资料。Android 的最近弹幕和商户 Web 单场明细可核对回复动作及所用版本。涉及价格、库存或限期活动的资料请按实际有效期设置截止时间。

连续讲解也在这两个页面编辑和发布。每行一句，设置每轮完成后的等待秒数，并可按北京时间填写每日讲解时段。两个时间留空表示全天，结束早于开始时跨午夜。例如 `22:30` 至次日 `06:15`。Android 在值守场次开启讲解后，互动回复会在句末插入，时段外仍可处理弹幕。要让当前句播完再停，使用「关闭空闲讲解」。需要立即停声音时，使用「远程停播」或「暂停」。本地联调模式播放测试音。

## 启用模型辅助回复

商户在 Web「直播配置」或 Android「回复」选择关闭、观察或辅助。房间批准外部模型用途后，用上述 `run provision room-grant` 命令加 `--allow-model` 录入权限。关闭模型用途时用 `--deny-model`。仅调整模型权限时沿用原有效期，并省略播放权限选项以保留当前播放范围。

兼容模式可设置 `ZBZS_DEEPSEEK_API_KEY` 和 `ZBZS_DEEPSEEK_MODEL`。使用百炼时设置 `ZBZS_BAILIAN_API_KEY`，再在商户 Web 或 Android 保存工作流供应商和应用 ID。使用同一 `.env` 重启受控进程后优先在影子场次核对结果。FAQ 和关键词规则优先。模型选择已审候选条目，服务器按已发布原文和当前授权判断是否派发。观察结果显示在最近评论中。 [百炼应用 API](https://help.aliyun.com/zh/model-studio/agent-and-workflow-application-api-reference) · [DeepSeek JSON 输出](https://api-docs.deepseek.com/guides/json_mode/)

## 运行诊断与留存

平台管理员登录后打开「运行诊断」。页面按刷新时刻提供 worker 心跳、评论源和设备状态、待播任务、最后回执与近 15 分钟故障。已连接的直播间可能暂时没有新评论。语音与模型的配置标记用于核对 worker 是否已取得对应配置。

页面可见时每 15 秒刷新。查看「运维告警」可核对值守场次的互动回复积压、已收到有效起播回执的超时任务，以及同一场次反复出现的租约或心跳异常。告警的时间窗口和统计单位见[后端详细设计](docs/backend-design.zh-CN.md#12-部署诊断与数据管理)。

展开告警可查看优先排查的场次和本场对应记录，选择「查看场次」打开送音链路及运行异常。当前场次有有效播报租约时，页面显示持有设备的短编号，可与商户的设备管理列表核对。

### 运维告警投递

在试点实例的 `.env` 中设置 `ZBZS_OPS_ALERT_WEBHOOK_URL`，指向运维控制的 HTTPS 接收服务。接收服务需要 Bearer 凭据时，设置 `ZBZS_OPS_ALERT_WEBHOOK_TOKEN`。启用前先迁移数据库，然后在 `backend` 目录沿用试点的 `$python` 和同一份 `.env` 预览。

```powershell
& $python -m app.launch --env-file .env run notify_operations
& $python -m app.launch --env-file .env run notify_operations --deliver --watch
```

第一条只读并按类别打印当前告警数量。第二条默认每 15 秒扫描，在独立的终端或运维进程中运行，worker 停止时仍可读取数据库并投递失联告警。运行期间数据库暂时不可用时，会记录诊断并在下一轮重试。需要单轮投递时省略 `--watch`。持续投递可用 `--interval-seconds` 设置 5 至 300 秒，前台进程可用 Ctrl+C 退出。

接收服务按 `Idempotency-Key` 去重，同一事件在重试时沿用原键。后台「通知投递」显示待投递、重试中和接收服务已接受的数量。每次投递最多等待 5 秒，收到完整的 2xx 响应头才记为接受。用试点接收服务及其值班通知核对实际触达。[告警投递验收](docs/field-acceptance.zh-CN.md#5-验证运维告警投递)

### 商户待续期提醒

从旧版升级时先更新独立投递进程。在同一份 `.env` 中设置北京时间，例如 `ZBZS_OPS_RENEWAL_REMINDER_TIME=09:00`。留空关闭该提醒。按上面的命令先预览，再启动投递进程。预览的 `renewal_due_soon` 与后台「14 天内待续期」使用同一口径。已配置提醒时，即使评论来源尚未接入，也能单独运行续期投递。

每天到配置时点后的第一轮有待续期商户时，向接收服务投递一条汇总。通知包含人数和统计时间，值班人员从「运行诊断 → 待续期提醒 → 查看待续期名单」查看账号并处理。同一天失败重试沿用原事件编号。换日后停止前一日重试，当天无人待续期时停止尚未接受的重试。修改时点后，用新配置重启运维进程和后台。

### 按期限清理

在受信任的运行主机使用正式试点的 `.env`。清理需要明确的 `ZBZS_DATABASE_URL`。清理音频还要求 `ZBZS_MEDIA_DIR` 指向 API 和 worker 共用的专用目录。按获准留存期替换下面示例数字，先预演并核对结果，再按需执行同一命令并加 `--apply`。

```powershell
& $python -m app.launch --env-file .env run retention --media-hours 48 --comment-days 7
```

可单独指定其中一个期限。清理保留场次、任务、回执、统计和评论的决策依据。已到期的终态语音按记录和文件时间核对后删除。需要处理陈旧且无任务的临时文件时，显式加 `--orphan-tmp`，并保留 `--media-hours`。

### 备份与恢复

按[试点备份与恢复手册](docs/backup-restore.zh-CN.md)在停写窗口备份 PostgreSQL 和私有 WAV。恢复到独立数据库和新媒体目录，校验文件并处理旧会话后，再从隔离入口验收。

## 定向验证

```powershell
& $python -m pytest -q
```

Android 工程位于 [android](android/)。真机验收需准备目标机型、UAC 回送固件及独立观众设备。
