# douyinLive 接入 Datahub 后端开发文档

2026-11-29 · 实施设计

## 1. 目标与验证基线

把 douyinLive v2.3.2 作为独立服务接入现有 Datahub 后端。运营用现有账号创建一个采集会话，后端订阅该房间的文本评论，保存真实正文与服务端接收时间，并提供可鉴权、可分页的查询和停止接口。首个版本开放一个采集会话，Android、USB 语音入流、TTS、自动回评和开播控制排在后续阶段。

| 已验证 | 证据 |
| --- | --- |
| 本机服务和下游 WebSocket | 基于 v2.3.2 源码 `3b0c44876c2a`，只改了监听地址。本机实测仅绑定 `127.0.0.1:1088`，健康接口返回 200，未鉴权的 WebSocket 请求返回 401。本机自编译的构建信息显示 `dev/unknown`，版本依据是源码提交。 |
| 房间上线与正文 | 2026-11-29 13:35:44.120（北京时间）收到 `ROOM_ONLINE`，随后「深圳租房丹丹」直播间的 3 条普通评论写进本机 JSONL。首条接收时刻 13:35:45.734，末条 13:36:23.945。 |
| 样本范围 | JSONL 记录了房间标识、评论正文和接收时间。发送时刻、平台消息 ID、重连补发和本项目数据库入库尚未验证。 |

原始样本留在本机 `%LOCALAPPDATA%/DouyinLive-Test/comments.jsonl`，仓库测试使用脱敏构造帧。记录的接收时刻用于证明消息在开播期间到达，样本没有提供可计算的平台端到端发送延迟。

## 2. 进程拓扑与部署

```mermaid
flowchart LR
    A["目标直播间"] --> B["douyinLive v2.3.2"]
    B -->|"本机鉴权 WebSocket"| C["Datahub 弹幕适配器"]
    C --> D["会话运行管理"]
    D --> E["现有 SQLAlchemy 数据库"]
    F["网页或命令行"] -->|"现有 Bearer 登录，REST"| D
    E -->|"读取记录"| D
    D -->|"会话和评论游标"| F
```

- **采集进程**。Go 服务负责连接直播间并提供本机 WebSocket，固定 v2.3.2 和具体构建版本。Windows 联调使用上次已验证的同版本 loopback 构建，保留构建的提交号及仅绑定 `127.0.0.1` 的改动。上游原版按端口监听所有网卡，单纯用 `127.0.0.1` 访问原版不改变它的监听范围。
- **应用进程**。首版在现有 FastAPI 进程中运行一个受 lifespan 管理的异步任务，使用单个 Uvicorn worker。FastAPI 建立下游客户端连接，采集进程由部署侧单独启动和停止。容器化时让二者在同一网络命名空间使用 loopback，或使用专用内部网络与鉴权，只开放后端面向运营的必要接口。
- **存储进程**。复用已有 SQLite／SQLCipher 本地部署方式及 PostgreSQL 选项。开发用临时 SQLite，生产沿用当前实例的 DB 配置，每个用例使用短事务。接收任务和请求路由共享数据库连接工厂，每次事务创建和关闭自己的 ORM Session。
- **运行方式**。默认关闭采集，运营显式开启当前会话后才订阅。采集异常能在直播状态查看，现有 `/health` 仍反映 Datahub 自身存活，已有业务可独立运行。douyinLive 遇到端口占用会尝试后续端口，启动时核对实际监听地址和端口，配置不符时记录诊断。后续确有多 worker 或多房间需求时，再将采集任务移到独立 worker 并实现跨进程任务所有权。

[douyinLive v2.3.2 发行说明](https://github.com/jwwsjlm/douyinLive/releases/tag/v2.3.2) · [原版监听实现](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/internal/server/app.go#L218-L235)

## 3. 与现有仓库衔接

| 路径 | 现状与拟新增内容 |
| --- | --- |
| `backend/app/main.py` | 已有 FastAPI lifespan 和数据库初始化。在启用采集时创建会话管理器，关闭时停止采集，等待限时收尾。 |
| `backend/app/api/router.py` 与 `backend/app/core/deps.py` | 已有统一前缀和 `CurrentUserId` 鉴权。拟增 `app/api/live.py`，挂到 `/live`。所有会话读写按登录用户校验归属。 |
| `backend/app/adapters/douyin_live.py` | 拟新增，只处理鉴权、WebSocket 生命周期、上游 JSON 解析和状态事件。用可替换的异步迭代流供服务层消费。可使用 `websockets` 的 asyncio 客户端。 |
| `backend/app/services/live_capture.py` | 拟新增，负责启停、当前场次、掉线恢复、写入及查询规则。适配器和存储均由它调用。 |
| `backend/app/models/live.py`、`backend/app/schemas/live.py` | 拟新增 SQLAlchemy 模型与 Pydantic 输入输出。模型须在 `backend/app/models/__init__.py` 导入。 |
| `backend/app/core/database.py` 与 `backend/alembic/versions` | 已有同步 `SessionLocal`、`UtcDateTime` 和迁移。新增迁移从当前 `0012_memories` 接续，实施前确认实际 head。 |
| `backend/app/core/config.py`、`backend/.env.example` | 增加采集配置。按 `backend/pyproject.toml` 和 `backend/requirements.txt` 的两条安装路径显式声明所选 WebSocket 客户端。 |
| `backend/app/core/openapi_text.py`、`backend/app/core/errors.py` | 注册 `live` 中英说明，复用既有错误响应和稳定错误码。 |

同步 DB 调用通过线程池执行，网络等待不持有数据库事务。每次写入在同一个线程内完成 Session 创建、提交和关闭。原有 `USE_DATABASE=false` 的运行方式保持可用，启用采集但 DB 未配置时，采集接口返回明确的不可用错误。已有部署启用 SQLite 的方式以实际配置为准。

## 4. 服务配置与协议

### 配置

| 变量 | 默认或示例 | 用途 |
| --- | --- | --- |
| `DOUYINLIVE_ENABLED` | `false` | 控制新建采集和任务。关闭时继续提供历史查询和会话收尾。 |
| `DOUYINLIVE_WS_BASE_URL` | `ws://127.0.0.1:1088/ws` | 内部固定地址，应用按配置拼接房间标识。 |
| `DOUYINLIVE_HTTP_BASE_URL` | `http://127.0.0.1:1088` | 服务诊断和实际平台场次核对。 |
| `DOUYINLIVE_API_KEY` | 运行环境提供 | 用于后端到本机服务的 Bearer 鉴权，和运营登录令牌独立。 |
| `DOUYINLIVE_ALLOWED_ROOM_IDS` | 空 | 服务端配置经确认的房间标识。首版用 6–25 位数字字符串，原样保存。 |

业务 API 只接受房间标识，服务地址和鉴权由服务端设置。首版按一个进程、一个采集会话验收。采集服务端口及访问范围启动后查实，再由运营打开会话。

### 读取上游

| 数据 | 字段与行为 |
| --- | --- |
| 实时帧 | 后端以异步 WebSocket 客户端连接 `ws://127.0.0.1:1088/ws/{room_id}`，握手携带本机服务凭据。事件是 JSON 文本。 |
| 文本评论 | 接收 `method=WebcastChatMessage` 的非空字符串 `content`。保留有效文字和标点，使用 Pydantic 验证长度，首版建议限制 1,000 字符。总帧大小建议 64 KiB，超限帧以分类错误诊断。 |
| 系统状态 | `type=system` 且 `event=live_status` 时读取 `code`。状态用于看板和会话控制。推送里的 `room_id` 是请求标识。 |
| 实际场次 | 用 `GET /api/v1/rooms/{live_id}` 的成功响应 `data.room_id` 读取平台当前场次 ID。此前实测该值与分享链接的长场次 ID 一致。分别保存平台场次 ID 与网页房间标识。 |
| 消息 ID 和来源时间 | 候选路径是 `common.msgId`、`common.createTime`，取决于固定版本与实际消息。开发时先用脱敏真实帧固定字段与单位。有效消息 ID 转字符串，来源时间无法证明单位和含义时置空。 |
| 接收时间 | 应用读到帧时记录带时区的 UTC `received_at`。数据库存 UTC，后台展示北京时间。文本解析、DB 提交和接口展示各有独立时间边界。 |
| 其它帧 | 点赞、进房、礼物、心跳和无法识别的帧走状态或诊断计数。评论正文和明文凭据均避免进入诊断日志。 |

评论入库只保留源、会话、房间、可用的上游标识、正文、来源时间及接收时间。昵称、头像、账号标识及原始帧不在首版字段内。

[固定版本 WebSocket 协议](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/websocket-client.md) · [固定版本 HTTP API](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/http-api.md)

## 5. 会话、断线与幂等

业务保存三个可独立观测的状态。下游 WebSocket 握手成功只更新连接状态。收到 `ROOM_ONLINE` 且核对平台场次后，才开始写入当前会话的文本。

| 状态维度 | 值 | 处理 |
| --- | --- | --- |
| 会话 | `starting`、`active`、`stopping`、`stopped`、`failed`、`interrupted` | 由用户启停、生命周期与异常驱动。终态保留查询。 |
| 下游连接 | `connecting`、`connected`、`reconnecting`、`disconnected` | TCP／WebSocket 波动不直接推断平台下播。 |
| 房间 | `unknown`、`offline`、`online`、`ended`、`not_found` | 状态不明时暂停写入，待重新确认当前场次。上游的 `ROOM_ENDED` 也可能由上游连接结束触发，先暂停并记为待核。 |

1. 创建会话时将 `active_slot` 设置为 `douyinlive`。复用请求的 `Idempotency-Key` 避免创建重复场次。应用用锁串行化启停，数据库唯一约束兜底，事务提交后再建立连接。
2. 未开播或状态不明时维持已连接的本地 WebSocket，由 douyinLive 探测当前房间。接收方只在连接实际中断后按 1、2、4、8 秒退避，最高 30 秒并附少量抖动。鉴权错误或明确无效房间进入失败态，等运营修正后重开。
3. 本机连接恢复或上游重新发出 `ROOM_ONLINE` 后，重新核对实际平台场次 ID。确认同场后继续。平台场次已变化时关闭旧会话，由运营创建下一场。未提供可核对的长场次号时维持暂停。断线期间无法确认的数据覆盖，登记为观测缺口。
4. 若脱敏样本确认 `common.roomId` 是实际平台场次号，逐帧丢弃与本场 `platform_room_id` 不符的事件。字段缺失时使用连接代次和已确认的房间状态，并记录无法逐条证明场次归属的情况。上游消息 ID 有效时按 `(session_id, upstream_message_id)` 去重。ID 缺失时保留记录并累计缺失量，正文相同仍可能是不同评论。
5. 收到 `ROOM_ENDED` 先暂停写入，结合运营确认或已验证的场次变化判断是否关闭本场。运营停止、确认下播或进程关闭时关闭本场订阅并拒收新帧。把已提交给线程池的 DB 写入任务交给单独的收尾流程跟踪。等待 3 秒时通过 `asyncio.shield` 或等效方式保护任务，超时仅结束 API 等待，状态保持 `stopping` 且仍占用槽。实际写完再标记终态并释放。
6. 进程异常重启后，确认部署是单实例且数据库可用，将上一实例未关闭的会话标记 `interrupted` 并释放占用槽，即使新建采集已关闭也执行清理。运营可查历史并显式重开。升级到多实例前需引入独立 worker 或跨进程所有权，避免一个实例误清理另一个实例的会话。

首版逐条入库，DB 写入完成后才读下一条有效文本，避免堆积无界任务。短暂 DB 异常只重试当前写入的可确认失败，保留错误计数。达到重试上限后将会话置失败。对提交状态不明且没有稳定去重键的消息记录为不确定，避免盲目重放。上游可因客户端过慢关闭连接，观测缺口需要单独告警。

## 6. 数据表与 API

### 数据表

| 表 | 主要字段 | 约束 |
| --- | --- | --- |
| `live_sessions` | `id`、`user_id`、`start_key`、`source`、`room_id`、`platform_room_id`、`state`、`connection_state`、`room_state`、`active_slot`、`started_at`、`ended_at`、`last_received_at`、`last_error_code` | `id` 为 UUID 字符串，`user_id` 对应现有账号。唯一约束 `(user_id, start_key)` 和可空唯一列 `active_slot`，终态将槽清空。 |
| `live_comments` | `id`、`session_id`、`upstream_message_id`、`text`、`source_time`、`received_at` | `id` 为递增整数，跨 SQLite／PostgreSQL 测试，`session_id` 外键。索引 `(session_id, id)` 用于游标，唯一约束 `(session_id, upstream_message_id)`。 |

评论记录通过会话继承来源与房间，API 可按需展开。SQLite 的自增主键使用 `Integer`，PostgreSQL 可用 `BigInteger`。首版建议将正文保留期开成可配置运维项，联调默认只在测试库保存，正式保存期限由运营和数据授权确定。删除或归档必须保留已有用户数据的隔离，正文与诊断日志分开管理。

### REST 接口

路径以下按默认前缀 `/api/v1` 展示。沿用现有登录态，查询和停止通过数据库核对会话 `user_id`。他人会话按 404 处理。

| 方法与路径 | 输入 | 结果 |
| --- | --- | --- |
| `POST /api/v1/live/sessions` | `Idempotency-Key` 请求头填客户端生成的 UUID，正文为 `{"room_id":"123456789012"}` | 新请求返回 201 和 `starting` 会话。相同用户、key 和房间重试返回 200 和同一会话。更换房间复用旧 key 或已有活动场次时返回 409。 |
| `GET /api/v1/live/sessions/{id}` | 会话 ID | 200，返回会话、连接、房间三组状态、累计录入量、最近收到时间及简短错误码。 |
| `GET /api/v1/live/sessions/{id}/comments?after=0&limit=50` | `after` 为上次看到的评论 ID，`limit` 范围 1–100 | 200，按递增 ID 返回 `items`、`next_after` 和 `has_more`。空页保持原游标。 |
| `POST /api/v1/live/sessions/{id}/stop` | 会话 ID | 200，收尾完成或此前已停止。超过 3 秒仍在等待进行中的收尾时返回 202，后续查状态。 |

请求体和房间标识格式错误返回 422，房间未授权返回 403。采集关闭时新建返回 503，历史查询与收尾仍可用。数据库不可用时涉及存储的接口返回 503。错误走已有统一响应结构。后台首版每 1–2 秒拉取状态和新增评论，列表以评论 ID 续读。启动或停止后立即刷新一次。网络抖动时保留最后一次成功数据并提示连接状态。

以下为构造的评论分页样例，`received_at` 采用 UTC。

```json
{
  "items": [
    {
      "id": 42,
      "text": "离地高度是多少？",
      "received_at": "2026-11-29T05:35:45.734Z",
      "source_time": null
    }
  ],
  "next_after": 42,
  "has_more": false
}
```

## 7. 实施顺序与验收

### D1 适配器与本机联通

- [ ] 添加配置和 `douyin_live` 适配器，依赖按现有两套安装入口声明，使用独立本机 WebSocket 夹具，不依赖外部开播测试。
- [ ] 先验状态、文本、Unicode、ID 字符串、缺失时间、空串、异常 JSON、大帧及 401 终止。真实评论只走 `WebcastChatMessage`。
- [ ] 在一场允许联调的直播中验证服务状态和首条普通评论，保留脱敏字段结构、版本和房间及收到时间。仅收到在线、房间统计或进房事件，仍需等文本评论确认。

### D2 会话、入库与控制

- [ ] 新增模型与下一版迁移，在临时 SQLite 验证新库迁移和旧库升级，检查列约束与索引。
- [ ] 接入 lifespan 与启停，调用已有鉴权。使用短事务写入，按场次去重与分页。
- [ ] 自动化覆盖同时发起两次启停、同 key 重试、按 ID 去重、同文不同 ID、无 ID、未知状态、接收与停止竞态、DB 写入失败、退出及重启中断恢复。
- [ ] 验证两账号隔离、401／403／404／409／422／503、OpenAPI 中英说明。现有普通 ASGI 测试夹具不自动运行 lifespan，有生命周期的测试显式进入或退出 lifespan。

### D3 联调验收

- [ ] 选择一个允许联调的直播间，用固定 v2.3.2 和单 Uvicorn worker 验证接收。后台或命令行发起一个会话，看到 `connected` 和 `online`，查到首条正文及准确的后端接收时间。
- [ ] 经授权用 20 条可识别评论对照客户端可见数和后端保存数。建议门槛至少 19 条。当前普通评论样本可证明连通，若无可确认的发出时间，端到端 P95 标为未测。具备可信发出时刻时，先以 P95 ≤3 秒作为目标，同时单独统计读帧到入库完成的内部耗时。
- [ ] 断开并恢复本机服务。验证连接状态变化、缺口计数、同场续收、停止后无新写入，以及重新开播时新旧会话隔离。
- [ ] 记录每轮证据，包括服务版本、场次、对齐后的样本数、状态、错误码和验收时间。测试按仓库要求运行聚焦 pytest 与迁移验证，跳过整项目打包构建。

实现后从 `backend` 目录用项目虚拟环境运行以下验证，采集相关测试文件随实现新增。真实接入的联调单独进行，测试配置使用临时数据库和本机模拟服务。

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_douyin_live_adapter.py tests/test_live_capture.py tests/test_database_mode.py tests/test_openapi_bilingual.py -q
```

本机联调的顺序为启动独立服务并核对监听、启用后端数据库和采集配置、对测试库运行 `alembic upgrade head`、以单 Uvicorn worker 启动 Datahub、用现有登录接口获得令牌，再创建和停止一次会话。调用方通过现有登录态使用业务 API，采集进程凭据由 FastAPI 从后端配置读取。

## 8. 运维与后续

| 现象 | 首先检查 |
| --- | --- |
| Datahub 正常，但采集未连接 | 功能开关、数据库设置、douyinLive 本机 `/health` 与端口、WebSocket 鉴权。401 时检查两侧凭据是否一致。 |
| 已连接，状态不明 | 房间网页标识及当前场次。保持正常轮询，查看服务最新状态和限次重试结果。 |
| 已上线，评论数为零 | 对照直播画面能否看到普通评论、上游收到的事件类型、正文过滤、数据库写入和会话是否暂停。 |
| 同房重连后看见新场 | 用实际平台场次 ID 确认换场，结束旧会话。 |
| 采集影响现有主服务 | 停止采集会话和独立进程，关闭功能开关，保留历史以便诊断。后续恢复由运营重新开启会话。 |

本机验证通过后，才接回复规则、TTS 与设备通道。已存在的 onboarding 语音能力可评估复用其提供商适配，但直播的音频格式和播放任务另行验收。将采集结果打通与能否正式运营分别确认，生产还需核对评论数据使用范围、语音回复和播出许可。
