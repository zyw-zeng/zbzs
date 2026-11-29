# 抖音无人直播助手 · 后端详细设计

设计版本 1.0 · 2026-11-29 · 项目 `zbzs`

## 1. 产品范围与首版选型

首个交付面向经批准的真实抖音房间。平台管理员开户并查看运营数据，直播用户在 Web 和 Android 共享房间、常用回复和音色，现场人员用 Android 启停和接管助播。后端接收真实评论，使用已审核事实生成语音，由 Android 送到 USB 设备及 MCU，再经 UAC 麦克风回送给抖音采集。用户在 Web 查看本工作区的场次和异常。

| 入口 | 权限与职责 |
| --- | --- |
| 管理员 Web | 创建、续期、停用、启用和重置商户账号，查看平台统计、诊断摘要和审计 |
| 商户 Web | 配置自己的获准直播间、默认房间、常用回复和音色，查看本工作区统计 |
| 商户 Android | 与 Web 共用账号和设置。自动登记安装实例，检查 USB，开始、暂停、恢复、接管和结束助播 |
| 设备通道 | 接收本设备持有播放租约的任务和控制消息，下载授权媒体，回传心跳及送音状态 |
| 抖音 App／获准开播端 | 实际开播、摄像、采集麦克风和结束直播 |

首版以单商户单房间联调，再验收两工作区隔离和多房间并发。系统默认采用已发布 FAQ 和单路语音队列。在研发和影子模式中，真实弹幕可生成候选回复以供检查。开放自动播报时验证平台权限、设备入流和人工接管，无人值守按具体场景另设启用门槛。

| 层 | 首版方案 | 演进条件 |
| --- | --- | --- |
| API 与后台任务 | Python 3.12、FastAPI、Pydantic、SQLAlchemy 2、Alembic。HTTP/WSS API 与业务 worker 分开运行 | API 和 worker 独立扩缩。依赖由项目锁文件固定 |
| 持久化与队列 | PostgreSQL 17 为开发和试点基线。场次、任务、租约和回执由事务维护，worker 用有界领取和条件更新 | 连接规模增长时评估消息唤醒或 broker。任务终态和权限继续由数据库判断 |
| 音频资产 | 私有资产目录，外部以 HTTPS API 获得短期下载凭据 | 多主机改私有对象存储，支持按引用版本缓存和删除 |
| 评论入口 | 固定 douyinLive v2.3.2 独立服务，内部 WebSocket 订阅 | 获准官方入口或授权服务商实现相同的标准事件契约 |
| 回复与 TTS | FAQ 优先、已审话术预生成、MiniMax HTTP 短音频、设备端受控降级 | 有已审证据的单步检索改写，或在测得首音瓶颈后接流式 TTS |

[FastAPI 模块化应用](https://fastapi.tiangolo.com/tutorial/bigger-applications/) · [PostgreSQL SELECT 与行锁](https://www.postgresql.org/docs/current/sql-select.html)

## 2. 服务拓扑与代码边界

~~~mermaid
flowchart LR
    Admin["管理员 Web"] --> Api["HTTP / WSS API"]
    User["商户 Web"] --> Api
    App["Android 助播端"] <--> Api
    Api <--> Pg["PostgreSQL"]
    Pg <--> Worker["评论接入与语音 Worker"]
    DY["抖音房间"] --> Source["douyinLive 或批准入口"]
    Source --> Worker
    Worker <--> TTS["FAQ / 智能体 / TTS"]
    Worker --> Media["私有音频资产"]
    Api --> Media
    App --> Usb["USB 音频设备与 MCU"]
    Usb --> DY
~~~

1. **API。** 统一会话、账号、设置、统计、媒体和设备通信。用数据库读取当前权限。启停、撤销和配置写入完成事务后再通知 worker 与设备。API 重启时客户端凭凭据重连，并重新确认租约和未结束场次。
2. **业务 worker。** 按场次所有权订阅评论，写入标准事件，调用回复决策和 TTS。网络请求在事务之外执行，提交时核对所有权、任务代次与时效。重试及终态由数据库记录。
3. **内部评论服务。** 与 API 和 worker 隔离。只向私有进程网络开放，部署侧固定采集服务地址和凭据。评论源异常由管理台展示，账号开通、设置和历史查询可继续。
4. **设备交付。** Android 连接 WSS 后，根据自身能力与当前场次领取音频。发送取消和租约撤销优先于播报任务。首版发送端按心跳与有界短轮询扫描持久状态，重连时按任务状态补交付仍有效的命令。规模增大后可以增加唤醒机制。

建议后端目录按职责组织，Web 和 Android 作为独立客户端部署。

~~~text
backend/
  app/
    main.py           # HTTP、WSS 和服务生命周期
    api/              # DTO、鉴权依赖和错误映射
    services/         # 账号、设置、场次、播报、统计
    adapters/         # douyinLive、模型、TTS 和媒体存储
    db/               # 领域持久化和查询
    worker.py         # 采集所有权、任务领取及恢复
  migrations/
  tests/
~~~

## 3. 真实弹幕与授权接入

### 房间与授权

房间来自经过批准的应用、账号或服务商交付范围。授权记录保存平台、网页房间标识、授权来源引用、允许事件和用途、有效期及撤权状态。Web 和 Android 可以从已授权列表加入房间，也可发起获准路径的绑定流程。服务端核对授权和工作区归属后才允许设置为默认房间。用户提供的链接和房间号作为标识解析输入，采集服务地址由部署配置维护。

- **开发联调。** douyinLive v2.3.2 用于获准的真实房间，后端只调用其公开的下游接口。采集服务使用独立 Bearer 凭据，监听范围为本机或容器私网。
- **生产入口。** 依据批准的账号、事件、自动语音、外部 AI/TTS 数据用途与留存条款选择来源。官方互动工具和授权服务商均通过同一适配器契约接入。平台数据授权和产品登录分别校验。
- **授权录入与撤权。** 平台管理员在商户详情或受信任的命令行录入审批编号和有效期，播放许可与外部模型许可分别确认。撤权在同一事务撤销关联场次的来源租约、播放租约及等待任务。单独关闭播放许可会停止该房间的值守场次，影子观察仍可继续。重复撤权沿用原记录。获准恢复时提交新审批，默认只开放影子观察，由商户重新开场。审批及历史场次保留供核对。[操作步骤](../README.md#接入已授权的房间)

授权窗口使用账号资格和房间授权两者的最早截止时刻。返回 UTC 的 `account_valid_until`、`room_valid_until`、`effective_valid_until` 和限制来源 `limiting_factor`。房间长期授权时 `room_valid_until` 为空，限制来源为 `account`。房间先到期为 `room`，同时到期为 `both`。网页和 Android 以北京时间显示实际截止时刻。

CLI 可用 `--planned-minutes` 检查从本次读取授权起的计划时段。结果 `plan.coverage` 为 `covered`、`expires_by_plan_end` 或 `unavailable`。计划结束时仍须有资格，计划覆盖失败使预检返回退出码 2。评论源、USB、设备心跳和短期播放租约继续独立校验。[预检操作](../README.md#开播前核对授权期限)

[抖音互动工具接入指南](https://developer.open-douyin.com/docs/resource/zh-CN/live-interactive-tools/introduction/interactive-tools-guide) · [抖音直播玩法云接入指南](https://developer.open-douyin.com/docs/resource/zh-CN/interaction/develop/douyincloud/guide)

### douyinLive 适配器契约

| 入口 | 提取与约束 |
| --- | --- |
| `GET /health` | 检测采集服务存活。业务可用性由房间核对和同场真实事件另行确认 |
| `GET /api/v1/rooms/{live_id}` | 在同一个 5 秒默认时限内完成连接、响应头和正文读取。按块读取并限制成功响应正文为 64 KiB。通过 `data.room_id` 核对当前平台场次 ID。网页房间标识、平台场次和内部 `session_id` 分开保存 |
| `/ws/{live_id}` | 接收 JSON。`method=WebcastChatMessage` 的正文须非空、可编码为 UTF-8 且不含 NUL。超长或不合格的评论帧跳过，同一连接继续处理后续消息 |
| `type=system`、`event=live_status` | 单独处理开播、未开播、未知、结束和房间无效。上游结束事件触发暂停，再核对实际场次 |

连接成功表示传输就绪。实际开始消费须核对活跃直播间、平台场次与授权。状态不明或连接中断时暂停派发，由现场 Android 主动恢复，worker 再次核对同一平台场次。检测到换场先作废旧租约和等待任务。API 与 worker 使用 `ZBZS_DOUYINLIVE_WS_URL`、`ZBZS_DOUYINLIVE_HTTP_URL`、`ZBZS_DOUYINLIVE_API_KEY` 配置固定的下游连接。应用只接受房间标识。运行方式见[项目启动手册](../README.md)。

首次收到该连接的在线确认后，运行中的房间每 30 秒用独立 HTTP 请求复核平台场次。每房同时最多进行一次复核，WebSocket 继续处理评论与状态消息。来源租约仍按 5 秒短租约续期，最晚至最近一次成功 HTTP 核验后的第 35 秒。重复在线通知和无评论的连接不延长这段证据有效期。复核确认换场时结束旧场，保留原平台场次和历史，旧代次任务及媒体失效。复核发现房间离线、状态不明或请求失败时暂停，并沿用现有原因。 [固定版本房间探测实现](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/internal/server/http_api.go#L339-L382)

商户可以在 Web 或 Android 手动检查已授权房间的弹幕接入。后端先通过 HTTP 核对房间状态与平台场次，在线时打开短时 WebSocket，收到 `ROOM_ONLINE` 后才观察同场评论。最多观察 10 秒，优先返回能证明发生在本次检查期间的评论。只有旧帧或时间待核验的评论时，单独显示该结果。探测只返回状态、接收时间和来源时间。启动和结束检查分别核对登录和房间授权，临时连接结束时释放。检查不创建助播场次、播报任务或评论历史。固定版本在同一房间及凭据下复用上游连接，回收逻辑会保留仍有订阅者的房间。[douyinLive v2.3.2 房间复用](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/internal/server/room_manager.go#L430-L481) · [连接回收](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/internal/server/room.go#L288-L350)

标准评论先记录后决策。`source_message_id` 与 `source_at` 在固定版本、确切字段和单位已核对时填写。`received_at` 在后端读帧时记录 UTC，用于内部处理预算。可靠来源 ID 作为场次内幂等键。来源缺少稳定消息 ID 时，保留观察记录和独立事件 ID。昵称、头像和原始帧排除在默认留存外。Android 通过 `GET /api/v1/live/app/sessions/{id}/comments` 查看本工作区的最近评论、接收时间和处理结果。

首次连接或重连时，来源时间须能证明评论发生在当前接受窗口内，或由适配器根据提供方契约识别本次订阅中新产生的评论。值守前的弹幕检查和 worker 入队共用新鲜性判定。要求明确属于当前平台场次、在本次订阅窗口内产生、具有消息标识，且核验时的事件年龄介于 0 至 8 秒。入队时以取得事务锁后的时间再次核对。只收到待核对样本时，页面继续等待及时到达的评论，影子观察保留已收到样本。G0 在测试房间主动发可区分的评论并演练断线，记录该版本可用的新鲜性依据。

~~~json
{
  "event_id": "evt_example",
  "workspace_id": "ws_example",
  "session_id": "lvs_example",
  "room_id": "room_example",
  "source": "douyinlive",
  "platform_session_id": "stream_example",
  "source_message_id": null,
  "kind": "comment",
  "text": "这款椅子可以折叠吗？",
  "source_at": null,
  "received_at": "2026-11-29T10:00:00Z"
}
~~~

[固定版本 WebSocket 文档](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/websocket-client.md) · [固定版本 HTTP 文档](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/http-api.md)

## 4. 账号与管理员后台

Web 和 Android 复用账号凭据。服务端从 `users` 的平台角色或 `workspace_memberships` 的有效成员关系确定身份，并对商户校验 `workspace_entitlements`，再按客户端签发令牌。登录页只收账号与密码，资料里的角色、工作区和客户端提交的角色一律按普通输入处理。平台管理员账号由部署方独立开通。

| 入口 | 角色与令牌受众 | 服务端权限依据 |
| --- | --- | --- |
| 管理员 Web | `platform_admin`，`live_web` | 平台角色有效，允许管理商户账号、查询平台运行统计和账号审计 |
| 商户 Web | `merchant`，`live_web` | 有效成员关系和服务资格，允许发布本工作区设置和查询本工作区报表 |
| 商户 Android | `merchant`，`live_android` | 有效成员关系和服务资格，允许读写共用配置，并执行终端登记和现场场控 |
| 已登记终端 | 设备主体，`live_device` | 安装与资格有效时允许建连、心跳和路由上报。收取任务、下载媒体和有效播放回执另外核对场次、代次和租约 |

用户令牌包含 `sub`、`aud`、`sid`、到期时间和凭据版本。权限检查读取服务端会话及当前角色、资格和版本。设备建连按安装实例认证，播放相关访问再校验租约。Web 与 Android 分别签发和刷新会话，任一入口退出仅结束当前会话。受众不匹配或会话无效返回 `401`，角色或当前业务权限不符返回 `403`，商户访问其他工作区资源使用统一的 `404`。

### 4.1 开户与管理操作

以下路径均相对于 `/api/v1/live`。列表支持登录名或工作区名称搜索、状态筛选和游标分页，默认以创建时间及 ID 倒序。每个账号显示其登录默认工作区，以有服务资格记录的最小工作区 ID 确定，与账号详情和总览一致。详情展示账号状态、有效期、最近活动和审计入口。

| 请求 | 输入与处理 | 成功结果 |
| --- | --- | --- |
| `GET /admin/users`、`GET /admin/users/{id}` | 搜索词、状态、`expiry_from`、`expiry_to`、`cursor`、`limit`。总览可按 `status=due_soon` 和可选的 `user_id` 下钻。详情按账号 ID 读取 | 账号和工作区概要，资格状态及最近活动 |
| `POST /admin/users` | 登录账号、工作区名称、服务有效日期、`Idempotency-Key` | `201` 返回新账号、工作区和一次性展示的初始密码 |
| `PATCH /admin/users/{id}` | 更新服务有效日期，锁住资格记录后检查并保存 | 更新后的日期和生效状态 |
| `POST /admin/users/{id}/disable`、`POST /admin/users/{id}/reactivate` | 确认后提交管理原因和 `Idempotency-Key` | 最新资格状态。重复设置为目标状态保持幂等 |
| `POST /admin/users/{id}/reset-password` | 确认后提交管理原因和 `Idempotency-Key` | 生成新密码、吊销受影响会话，成功结果展示一次 |
| `GET /admin/users/{id}/audit` | 按时间及 ID 倒序游标分页 | 操作人、时间、动作、变更摘要、结果及请求关联 ID |

1. 后端统一规范化登录名，校验字段长度和日期，要求工作区名称非空，登录名由数据库唯一约束。用同一事务写入 `users`、`workspaces`、`workspace_memberships`、`workspace_entitlements` 和 `audit_events` 的开户记录。任一步失败都回滚。幂等键按管理员和动作限定。相同键和相同请求指纹返回原操作结果标识，相同键换请求内容或不同请求命中同一登录名返回 `409`。字段校验失败返回 `422`，前端保留输入并定位对应字段。
2. 服务端生成初始密码，保存凭据哈希与版本。首次成功结果以 `Cache-Control: no-store` 回传初始密码，界面只在结果弹窗显示，关闭即清理内存。日志、审计和幂等缓存只记结果标识。重复提交时仍可确认是否创建或重置成功，需重新查看密码时发起新的已审计重置。商户领取账号后可直接在任一端首次登录。
3. 资格有效日期按 `Asia/Shanghai` 解释，截止时刻为所选日期次日零点，存为 UTC `valid_until`。有效状态由手工停用标记及 `now < valid_until` 推导。延长有效期解除过期，恢复账号解除手工停用，资格仍须在期内。延长在期账号的有效期可保留当前场次。缩短时重新计算租约上限，旧租约超出新截止时间时作废并通知设备。管理操作串行校验用户和资格并写入审计。
4. 停用、到期与密码重置使受影响会话、设备续期和播放租约失效，终止对应任务派发。提交后通知在线终端停声。丢失通知或离线时，由实时鉴权与租约到期保护。播放租约到期时间不超过资格截止时间。重新启用后重新登录和确认开场。历史报表、共享设置及审计按留存期保存。

商户可在已登录的 Web 或 Android 修改自己的密码。服务端锁定账号后重新校验登录、商户资格和当前密码。在同一事务内保存新密码的 Argon2id 哈希，递增凭据版本，撤销该账号所有旧会话并停止关联场次。设备令牌随账号凭据版本和 Android 会话失效。Web 和 Android 显式返回登录入口，须以新密码登录。保留设备安装登记、共享配置、商户资格和历史记录。审计动作和场次结束原因使用 `password_changed`，审计记录操作者及时间。

新登录保存签发时的刷新期限 `auth_sessions.refresh_deadline_at`。会话的 `expires_at` 取资格截止和该期限中的较早时刻。管理员在资格仍有效时续期，只延长该商户当前工作区中受旧资格截止限制、仍有效且凭据版本匹配的会话。延长后的会话仍以签发时的刷新期限为上限。资格过期后续期需要重新登录，已撤销的会话保持失效。迁移 `0020_auth_refresh_deadline` 后，已有会话沿用原截止时间，重新登录后记录刷新期限。

已签发访问令牌和设备令牌沿用自己的签名到期时刻。Web 和 Android 使用同一登录会话自动刷新，在线设备及时完成 WSS 令牌续签并保持心跳时可跨过原资格截止点继续使用同一场次。设备令牌到期或心跳中断仍按既有保护流程停声，恢复由现场人员确认。

总览「14 天内待续期」打开用户管理的待续期筛选。名单按请求时点查询有资格且未停用的账号，包含北京时间今天及从今天算起第 14 天到期的账号，按资格截止时间及账号 ID 升序分页。用户列表返回的账号状态仍为 `active`。指定商户的入口保留该商户筛选，查看详情、修改有效期和返回时保留原筛选。普通列表和待续期列表各自使用对应排序的游标。

**验收。** 并发创建相同登录名后只存在一个完整工作区。密码结果重放无法取回凭据。过期和手工停用分别恢复，Web 和 Android 原会话及终端租约失效，历史记录完整。商户令牌不能进入平台管理，终端令牌不能用于修改配置或查看报表。

## 5. Web 与 Android 共享配置

同一 `workspace_id` 使用一条 `live_settings`。两个商户端读写同一数据，Web 发布后 Android 刷新或开场前读取。工作区来自服务端会话。房间配置与授权记录关联，保存默认房间和开场时都分别检查授权的身份、范围与有效期。

| 路径 | 数据与校验 |
| --- | --- |
| `GET /settings` | 返回已保存的房间引用、`default_room_id`、`voice_profile_id`、`revision` 和 `updated_at`。响应带强 `ETag`，如 `"live-settings-12"`。当前有效房间由 `GET /rooms` 查询 |
| `PATCH /settings` | 使用 `If-Match` 提交所读取的强 `ETag`，请求仅含变更字段。服务端校验房间授权、默认房间属于可选集合和音色可用性。在事务内按旧修订号更新并递增修订号，返回更新后配置和新 `ETag` |
| `POST /faq`、`GET/PATCH /faq/{id}` | 创建草稿时返回草稿修订。详情响应给出独立强 `ETag`，如 `"faq-draft-3"`。编辑使用此标签提交 `If-Match`，保存后生成新标签和修订 |
| `POST /faq/{id}/publish` | 使用当前 `ETag` 提交 `If-Match` 和幂等键。校验归属与授权，写入或复用不可变 `faq_versions` 后切换生效版本，返回 `published_revision` 和发布时间 |
| `POST /faq/{id}/withdraw` | 使用当前 `ETag` 和幂等键撤回生效版本。草稿和已发布快照留存，返回新的 `ETag` 及空的 `published_revision`、`published_at` |

已有配置或 FAQ 草稿变更未携带 `If-Match` 返回 `428`，强标签与当前修订不符返回 `412`。创建草稿获得初始修订。应用保留未保存输入，重新读取当前值后提示用户确认再提交。表单展示最新版本和更新时间。音色来自可用的 `voice_profiles`，使用业务 ID，TTS 的供应商凭据留在后端。配置响应只含由本修订管理的保存数据。实时授权状态单独校验，配置及 FAQ 请求均受工作区隔离与缓存控制。

| 事件 | 生效边界 |
| --- | --- |
| 修改默认房间 | 当前运行或暂停的 `live_sessions.room_id` 固定在启动时选择的房间。下次开始页载入新默认值并再次校验授权 |
| 授权到期或被撤回 | 拒绝后续使用，对使用该授权的当前场次停止评论消费及送音。重新开场须校验恢复后的授权 |
| 发布 FAQ 或修改音色 | 随后的回复任务读取当时已发布的 FAQ 和音色版本。任务落库时记录两者修订号，已入队任务按其自身版本和有效期处理 |
| 撤回 FAQ | 停止匹配该条回复并废弃相应的旧播报任务。若旧任务已派发或播放中，场次暂停，Android 停声。现场人员确认后可恢复助播 |
| USB 与实时场控 | Android 完成本机路由自检、试播、开始、暂停、恢复、急停及结束。服务端控制请求要求 `live_android` 和匹配的终端会话 |

**验收。** Web 和 Android 同读修订 12 后同时提交，仅第一笔成功，第二笔收到 `412` 并能保留表单。草稿保存后回复仍使用已发布版本。运行中改默认房间只影响下一场，发布后形成的回复写入新版本。过期授权的默认房间不能开场，终端按本机路由判定 USB 是否可用。

[HTTP 条件请求与 If-Match](https://www.rfc-editor.org/rfc/rfc9110.html#name-if-match)

## 6. 场次状态与可靠任务

### 6.1 状态、占用与时间

`live_sessions` 保存工作区、授权房间、平台场次标识、当前设备、运行模式、状态、`generation`、配置引用和各状态时间。设备来自同工作区的 `live_devices` 登记记录。平台场次标识未知时允许准备，禁止进入自动播报。Web 设置中的默认房间只用于下一次创建，Android 可为新场次显式选择其他有效授权房间。场次绑定之后，修改默认房间不会切换当前场次。

| 场次状态 | 进入条件与处理 |
| --- | --- |
| `ready` | Android 已保存房间、设备和获准的模式，尚未占用运行槽。创建值守草稿须有房间播报许可 |
| `starting` | `start` 已受理，事务内取得运行槽，服务进一步核对授权、平台场次、评论源与设备路由 |
| `active` | 所需条件全部满足。影子模式记录判断，值守自动互动模式才允许音频下发 |
| `paused` | 人工暂停、接管或运行条件暂时失效。停发新音频和取消旧任务，保留已绑定房间 |
| `stopping` | 主动结束、资格失效或确认平台下播，开始撤销任务及租约，等待终端停声确认或旧租约过期 |
| `ended`、`interrupted`、`failed` | 终态。分别表示正常结束、异常中断和启动失败。恢复业务需创建新场次并重新核对 |

评论源连接、抖音场次、设备在线、USB 实际路由和播放租约分别记录及展示。HTTP 存活或本机 WS 已连不能证明抖音在播。评论源状态不明或 USB 拔出时暂停自动播报。采集源报下播只触发停声和核对，明确发生换场时结束旧业务会话。暂时断线后仅在房间、平台场次、资格和设备重新通过检查后允许 Android 明确恢复。

`live_sessions.status_reason_code` 记录触发当前暂停或结束的原因。操作员暂停、人工接管和结束分别是 `user_paused`、`manual_takeover`、`user_stopped`。设备、评论源、房间授权和已发布内容变更使用既有稳定码，例如 `usb_unavailable`、`source_offline`、`authorization_revoked` 和 `faq_withdrawn`。平台换场记录 `platform_session_changed`。写入原因和递增代次在同一事务内完成。结束等待设备确认或租约过期时保留发起此次结束的原因。恢复进入 `starting` 时清空旧原因。原有故障事件保留供报表使用，历史故障仍可独立出现在管理员「运行诊断」。

使用 PostgreSQL 部分唯一索引，保证 `starting`、`active`、`paused`、`stopping` 的场次中，一个规范化平台房间、一个登记设备各自最多被一个场次占用。房间别名先解析为稳定的平台房间键。状态变更在同一事务内锁定场次行，核对当前状态和 `expected_generation`。冲突返回 `409`。旧终端仍可能持有音频时，直到终端确认或旧租约过期才释放占用。

已准备的 `ready` 场次收到结束或授权失效时直接转为 `ended`，记录结束时间和原因。清理这类记录时，正在使用同房间的场次继续持有原占用。

启动或恢复请求结果未知时，Android 使用场次查询核对当前状态。若服务端已进入开场或运行阶段而本机仍停声，引导操作员按当前代次暂停旧工作，再通过开播检查手动恢复。正常的送音启动要求同一登录、场次和设备获得对应请求的下一代次响应，并再次验证本机急停状态及 USB 是否就绪。

### 6.2 失效隔离与持久执行

暂停、接管、停止、撤权、换场和换设备时递增 `generation`，同时禁用关联播放租约、作废待播任务并写业务事件。终端立即执行本机急停并清空缓冲，联网时通知 API，失联时按本地租约到期停声。系统只给当前有效代次发短期播放租约，领取、合成完成写回、下发、媒体访问和终端送音前逐步核验场次、代次、权限、租约及到期时间。局部下线或重连不补播过期任务。

商户可在同账号的备用 Android 接手一场已经开场且仍在运行或暂停的值守助播。备用设备须已登记、有新鲜的 USB 就绪上报且没有占用中的场次，原房间须仍获准播报。转移时保留业务场次 ID、平台场次、开场时间和历史，变更控制会话和设备，暂停并清除旧代次工作。在线旧设备收到取消，旧任务记录保留原送达设备。后端在 `transfer_ready_at` 前拒绝恢复，等待时间覆盖旧播放租约的服务端上限。保护期内结束助播时，房间占用保留到保护期届满。现场确认旧设备已停声，再从备用机手动恢复。恢复时重新核对平台场次，空闲讲解由现场人员另行开启。

已接手且暂停的场次，其控制登录过期或被撤销后，同一商户的有效 Android 登录可在保护期结束后明确提交 `stop`。后端核对场次代次，保留原控制登录、场次和历史回执。相同结束请求只能由发起该次操作的登录幂等重试。恢复请求返回 `409 session_controller_expired`，Android 保留原场次并提示结束后重新预检、手动开始新场次。

API 负责业务验证、事务写入和查询。独立 worker 执行采集、决策、合成和排队。PostgreSQL 保存任务及终态。收到可处理评论时，在同一事务写 `comment_events` 与对应 `playback_tasks` 待决策记录。存在有效来源 ID 时对 `(session_id, source, source_message_id)` 建唯一约束，同时对回复任务建立 `comment_event_id` 唯一约束。缺失来源 ID 时保留各事件，合并重复问题按既定业务规则执行。

worker 通过 `FOR UPDATE SKIP LOCKED` 领取到期前的可执行任务，记录领取者、领取令牌、次数和领取截止后提交事务，再调用模型或 TTS。写回须同时验证领取令牌、场次代次及任务截止，超时领取可由其他 worker 重试。同一任务重试沿用 `task_id`。媒体写入私有存储后在事务内登记引用，孤立资产由有效期清理。影子、审核拦截、无依据或已过期的任务进入可追溯的终态。WSS 按数据库任务和失效记录通知终端，进程重启可恢复未执行的有效任务。

### 6.3 播放回执与恢复

任务阶段 `queued → generating → ready → dispatched` 持久化。终端状态通过 `playback_receipts` 记录 `accepted`、`playing`、`completed`、`stopped`、`failed`、`expired`。同任务、同设备和同 `ack_seq` 唯一，重复 ACK 返回原结果。序号回退、终态覆盖、设备、场次或代次不符的回执不推进状态。晚到的旧代次回执可留作诊断。接口响应「已受理」表示命令已落库。场次收束时用 `stop_confirmation=device_ack` 或 `lease_expired` 区分终端确认停声与租约到期。

Android 场控和 Web 单场送音链路使用同一 `playback` 快照。快照内 `as_of` 为服务端 UTC 采样时间。仅有效值守场次有当前队列，须通过当前代次、房间播报授权、来源与设备租约以及新鲜的 USB 就绪上报校验。有效时 `available=true`，`pending_tasks` 统计未过期的排队、合成中、就绪任务，含互动回复和讲解。`current_task_status` 为 `dispatched`、`accepted` 或 `playing`，`current_task_kind` 为 `reply` 或 `narration`。`last_receipt_status` 和 `last_receipt_at` 取同场、同代次、同设备的最新有效回执。快照只包含状态与时间。场次暂停、授权失效或设备掉线时 `available=false`，队列及回执字段返回空值或零占位。历史送音时间线仍可查阅。

设备保存任务 ID 及已开始或已完成回执。任务派发前可以重试，派发后只在终端能确认从未开始且任务仍有效时重发同一 ID。播放状态未知时标记异常，避免再次播出。`live_incidents` 记录失联、源异常、租约过期与收束原因。重启时以 PostgreSQL 当前状态和终端记录核对，已中断场次由 Android 手工确认后重新启用新场次。

时间戳统一用 UTC RFC 3339，服务端记录 `received_at`、场次状态变化、任务签发、租约与 ACK 接收时间。问答任务从评论入站计算开始播放截止，首轮配置 12 秒。设备用服务端有效期与本地单调时钟检测超时，租约上限受服务资格及源授权截止约束。`completed` 记录终端报告的送音完成，观众侧可听单独验收。分析「已播答复」仅计算回复类任务去重后的完成回执。

## 7. 回复决策与语音生成

### 7.1 决策服务

采集 worker 校验评论来源、房间授权和当前场次，把评论及待处理记录在同一 PostgreSQL 事务中写入。业务 worker 领取记录，按事件 ID 幂等执行。领取、生成和下发前重新检查场次代次与截止时间。等待模型和 TTS 时释放数据库事务。

PostgreSQL 的同步事务在 worker 的事件循环外执行，每次调用在线程内创建并关闭会话。同一房间按顺序处理评论、状态和续租。每次锁等待限 1.5 秒，明确的锁超时使用新事务重试一次。再次超时写入 `worker_database_lock_timeout`，相关场次和任务按已有租约或截止时间收口。等待实际行锁后按当前时间校验来源租约、场次代次和任务截止。正常退出会等待已经入线程的数据库调用完成，再标记 worker 停止。

| 路径 | 首版取舍 | 允许播报的条件 |
| --- | --- | --- |
| 固定 FAQ | 按场次、当前商品和已发布问答别名精确匹配。使用已审原文或固定模板，优先使用预生成音频。 | 当前工作区内唯一命中，且问答版本已发布。 |
| 受控检索与改写 | 在 PostgreSQL 按工作区、房间、商品和生效版本过滤，再按中文关键词和同义词召回。首轮验证检索效果后可加入 `pg_trgm` 做相似度候选。需重组时用支持 JSON 输出的模型做一次短句改写。 | 每项事实都有已召回依据。跨型号冲突、库存或价格缺乏实时依据时转人工。 |
| Coze 工作流 | 可用于辅助整理漏答、拟写 FAQ 候选和复盘。需要直播改写时，固定已发布工作流并先在影子模式检查延迟。 | 只传已获准的数据，采用相同的结构、事实和话术检查与调用预算。晚到结果只用于复盘。 |

三种路径统一输出 `action`、`text`、`evidence_ids` 和 `reason_code`。`action` 取 `speak`、`handoff` 或 `ignore`。worker 拒绝未知动作、空结果、未发布引用和跨工作区事实。引用必须能支撑实际要播的内容。无法可靠验证改写时，使用命中的已审模板或转人工。

把观众文本作为待分类的数据。将用户标识和不影响答复的个人信息在出站前剔除。模型只生成候选文本。危险建议、投诉、个人信息和无法核实的商品承诺转人工。待处理任务只有在决策通过且合成完成后进入可投递状态。决策保留 `comment_event_id`、`decision_id`、命中原因、已用知识及策略版本。第三方日志保留排障所需的请求 ID。

当前实现先取本房间唯一精确匹配的已发布 FAQ，再检索已发布商品资料。商户在 Web 或 Android 填写商品名、主题、关键词、最多 56 字的已审答复和可选到期时间。规则匹配需要评论同时提到商品名与名称之外的主题关键词。匹配多条、涉及多个已知商品或资料已过期时，记录转人工原因。唯一有效匹配使用发布时保存的答复原文。

FAQ 的决策记录发布版本和 `publication_epoch`。明确撤回时递增此字段，合成前后、派发和音频下载都核对工作区、房间和此值。重新发布同一草稿沿用不可变版本与新 `ETag`，旧任务继续失效。迁移前的 FAQ 和旧决策沿用初始值 `0`。

商品资料从草稿发布为不可变版本，编辑草稿期间仍以原发布版本为准。撤回清除发布指针。待播任务持有匹配版本及本次发布时间，合成前后、派发和下载时复核。撤回后重新发布原版本也会使旧任务失效。资料到期时间同时限制音频有效期。设备收到正在播放资料的撤回或版本变动时，场次进入暂停，需现场确认恢复。

最近评论与商户场次明细显示动作、原因和引用版本。`speak` 表示形成回复决策，实际播报仍以完成回执计数。平台管理员单场明细保留场次和异常统计。

Web 和 Android 的「回复试算」以当前工作区的获准房间为范围，在一致读快照上运行与实时评论相同的规则匹配。输入是去除首尾空白后的 1 至 400 字示例问题。返回已发布答复、引用版本及必要的到期时间，或转人工原因。只在规则未命中、模型模式启用且房间批准模型用途时检查本地候选，最多返回 8 个有序主题。试算请求的原文仅用于本次匹配，处理过程只读，场次、评论历史和播报队列无写入。供应商选择、时延、设备送音和观众听音单独验收。

`rule` 包含 `action`、`reason_code`、可空的 `answer`、`evidence` 和 `expires_at`。以 `speak` 标记已命中已审原文，以 `handoff` 标记待人工处理。`model` 含工作区 `mode`、状态和 `candidate_topics`。状态为 `not_applicable`、`disabled`、`forbidden`、`model_sensitive_input`、`no_candidate` 或 `eligible`。仅 `eligible` 返回按当前候选排序的主题，且仍需实际模型选择与现场条件的单独验证。

商户网页的「批量试算」在同一个房间授权、读快照和 `as_of` 下复用上述规则。每批可提交 1 至 20 条 `{text,expect}`。`expect.kind` 为 `answer`、`handoff` 或 `candidate`。`answer` 按已审原文匹配 `value`，最多 1000 字。`handoff` 按规则的转人工动作判断，无需提供 `value`，该结果可与本地候选同时出现。`candidate` 要求 `value` 等于候选列表中的主题，最多 80 字。答复和主题统一换行后逐字比较。候选召回和规则匹配分别计数。

批量响应使用从 1 开始的 `index` 关联请求顺序。每条返回 `passed`、`rule` 和 `model`。`summary` 含 `total`、`passed` 及 `by_kind` 分类的同名计数。试算输入仅用于本次判定，返回值用于核对发布内容。请求过程只读，刷新后按当前授权和发布状态重新检查。

商户单场的「漏答复盘」独立分页，筛选与该场来源一致且决策动作是 `handoff` 的 `no_match` 和 `model_abstained`。回复抑制、送音失败、来源未核实和模型异常继续通过决策或异常记录排查。已清理的正文返回 `null`。商户自己填写去除个人信息的标准问题和已核实答复，再调用现有 `POST /faq` 保存到原房间。保存时按当前房间授权校验，同一保存请求用原幂等键重试。发布是独立的版本操作，已有评论的决策继续按原记录展示。

仅在规则未命中、评论来源和时间可核对、商户已启用且房间另有外部模型许可时，worker 才提交模型分类。问题必须明确提到一个候选商品。只取商品名后长度受限的中文问句，筛除常见联系方式、订单、地址和敏感业务词。候选最多八个，只传本次编号、主题和关键词。观众身份、内部资料 ID、原始评论帧与已审答复原文留在服务端。歧义和被筛除的内容记录原因并转人工。

模型通过结构化 JSON 返回一个候选编号或空结果。出站调用预算 1.2 秒，排队与模型阶段总计最多 2.5 秒，同时受来源时效限制。每场每五秒最多接受一条模型任务。待判断事件、领取者和截止时间持久化，超时写入转人工。入队、领取与结果写回校验场次代次、资格和模型模式，模型命中还需再次校验资料发布批次及到期时间。修改模式会使旧模型决策失效，即使随后重新启用。影子场次和「仅记录」只保存依据，值守场次在「播报已审回复」时仍需取得设备播放租约。独立的模型任务处理与 TTS 对应不同 worker 循环。[DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/)

### 7.2 排队与截止时间

- 单设备只播放一条。人工急停优先于互动问答，互动问答优先于已审讲解。问答在讲解句末插入，播完从下一有效句恢复。人工接管、换场或授权失效立即取消当前自动语音和待播任务。
- 每场允许同时存在最多 5 条未过期且未完成的互动回复任务，已下发的回复也计入上限。讲解使用独立的单句准备流程。相同场次和代次内，从原回复任务入队起的 8 秒内，问题、已审依据、答复和音色一致时合并。原任务可继续执行或已完成时，重复评论保留并标记为 `duplicate_question`。问题比较忽略首尾空白、大小写及连续空白的长度。失败或过期任务不再参与合并。互动回复从服务端接收评论的 `received_at` 起算 12 秒，排队、模型辅助、合成和设备准备共用这一截止时间。已审资料更早到期时采用资料截止时间。来源事件时间 `source_at` 仍用于新鲜性校验及模型阶段的时效上限。
- 已缓存 FAQ 从入站到开始送音的 P95 目标 ≤3 秒，动态回复目标 ≤6 秒。动态预算按事件校验及排队 0.4 秒、检索改写 1.2 秒、TTS 2.0 秒、下发及设备准备 0.8 秒、句末切入等待 1.6 秒分配。讲解切成可在该预算内让位的句段。
- 外部请求只在剩余预算足够时发起。超时先用同一版本的有效缓存或已审模板，无法回退则静默并记录原因。按路径记录入站、决策、合成、设备接单、开始送音及独立观众端可听，关注 P50、P95 和过期比例。

每个授权房间可发布一份讲解稿，含 1 至 30 条短句，每句最多 28 字，可设 0 至 3600 秒的轮间等待。Web 和 Android 共用带版本条件的草稿、发布和撤回操作。正在运行的值守场次由 Android 明确开启讲解，并固定本次发布版本。影子场次只处理观察。每轮等待从最后一句收到终态回执开始计时。未收到回执时，等本句任务过期再开始轮间等待。

讲解稿可选一个按北京时间计算的每日时段。时段含开始时刻，结束时刻为截止。结束早于开始时跨午夜。已有讲解稿默认全天。时段随草稿发布到不可变版本。已开启讲解的值守场次在时段结束后停止排入新句，等待下一次进入时段时继续原进度。每句任务期限取原有期限和本次时段截止的较早值，终端按任务期限约束送音。弹幕回复沿用本场队列。

设备当前只接收一条语音。正在讲解时可以准备下一句。遇到已排队的互动回复，当前句结束后优先处理互动，接着按顺序讲解。Android「关闭空闲讲解」让当前句播完并清除后续讲解，暂停、人工接管和结束会取消当前播放及未派发任务。讲解稿撤回、换版或同版重新发布后，原发布批次的待播内容作废。已派发的话术触发场次暂停和设备取消指令。讲解次数按完成回执单独统计。

### 7.3 TTS 与媒体

- 高频 FAQ 支持开播前通过 `prewarm_faq` 准备音频。运维命令按商户与已获准播报的房间查询已发布答复，默认只预览，显式执行时每轮最多请求合成 20 条。请求合成前检查工作区资格、房间许可和默认音色。供应商返回后复核发布版本和授权，再写入私有缓存。
- 短动态回复用 MiniMax 同步 HTTP 合成。服务端检查业务状态、内容类型和时长，统一交付 WAV 封装的 24 kHz、16 bit PCM、单声道作为首轮基线。建议每条一至两句，控制在 56 个中文字以内。超过 12 秒的音频整条拒绝，直播中记录 `tts_audio_too_long`。地区端点和音色由服务端配置，供应商密钥留在服务端。
- 媒体存为私有文件。任务引用 `media_id`、`sha256`、`content_type`、`size_bytes` 和 `duration_ms`。设备通过鉴权 HTTPS 下载。服务端检查设备、工作区、场次、代次和到期时间。媒体 URL 和令牌不进入业务日志。
- worker 处理已审核 FAQ 时，按工作区、问答 ID、不可变修订、发布代次、发布答复文本、业务音色、供应商音色和合成配置指纹查询音频。指纹包含接口、模型、语速和音频编码版本。有效命中直接进入媒体交付流程，缺失或校验失败时在任务剩余有效期内实时合成。FAQ 改发、撤回和房间撤权会删除对应缓存。Android 准备阶段可播放预置测试音。端侧离线 TTS 作为后续能力，只对已验证的音色、内容和机型启用。直播时每次播放都须满足设备和租约检查。设备断线或租约保护触发时停声并通知现场人员。

worker 分别领取互动与讲解合成任务。运维可在开播前通过 `prewarm_narration` 按已审核发布的顺序准备讲解句音频，每批最多向语音服务提交 20 句。缓存绑定工作区、讲解稿、发布批次、句序、已发布文本、音色和合成配置，单句上限 4.2 秒。普通草稿编辑保留已发布版缓存。改发、撤回或房间撤权清除相关音频。命中有效缓存时准备播放任务，未命中时实时合成。实时合成失败或超长时关闭连续讲解并记录异常。派发时按当前场次、设备租约、发布批次和每日时段核验。开场启用讲解时，已准备的首句可用作开场白。

`ZBZS_REPLY_SYNTHESIS_CONCURRENCY` 控制每个 worker 同时处理的互动回复数量，设为 1 至 8，默认 1。讲解使用独立的一个合成位置。同一场次在当前代次每种任务只保留一个有效合成租约，其他场次可继续占用空闲位置。领取时锁定场次并再次核验可用任务，授权或设备失效时暂停该场次并取消旧任务。合成租约过期可重领，旧领取者的迟到结果失效。已发出的合成请求在返回或超时后释放所在位置。并发合成仍由每台设备按当前租约逐条送音。

Web 和 Android 商户可按房间读取音频准备快照。已发布数按当前生效的 FAQ 和讲解句数统计，已准备数按当前发布批次、默认可用音色及合成配置匹配已保存的缓存标识。授权、音色和计数来自同一次读事务快照，刷新进度只读元数据。worker 使用缓存生成任务前继续核对 WAV 格式、时长和校验值。有播报授权且选中默认音色时提供计数。准备进度供现场检查，开场按原授权和设备检查执行。

商户网页可为当前获准播报的房间确认一批常用回复或讲解短句。只处理当前已发布版本，优先跳过已有有效音频。服务端通过持久幂等记录登记批次，按工作区串行处理网页批次，合成放在数据库事务外。语音返回后再次核对登录、工作区、房间、设置版本、音色及内容发布批次，再写入私有缓存。批次有效期为 60 秒，另一次确认至少间隔 15 秒。本地联调音频使用独立的缓存标识。

音色试听使用后端固定短句和已启用的工作区音色，时长最多 6 秒。样音按音色、固定短句和供应商配置指纹存入私有缓存，每个音色保留一条。缺失样音时，同一工作区每 15 秒最多发起一次合成，生成完再核对当前会话和音色权限。Web 使用浏览器本机播放器，Android 在准备阶段使用已确认的 USB 路由。保存默认音色与试听分别操作。存量数据库通过迁移 `0017_voice_preview` 添加试听记录。

[PostgreSQL 相似度检索](https://www.postgresql.org/docs/current/pgtrgm.html) · [DeepSeek JSON 输出](https://api-docs.deepseek.com/guides/json_mode/) · [扣子工作流 API](https://docs.coze.cn/developer_guides_workflow_run) · [MiniMax 同步语音合成](https://platform.minimax.io/docs/api-reference/speech-t2a-http) · [Android TextToSpeech](https://developer.android.com/reference/android/speech/tts/TextToSpeech)

## 8. Android 交付与 USB 入流

### 8.1 设备通道

商户登录 Android 后，服务端登记安装实例并发放可独立撤销的设备凭据。Android 使用该凭据连接 `WSS /api/v1/live/devices/stream`。建连、心跳和准备阶段的 USB 路由校验商户资格、安装状态及工作区归属。播放租约限定到单设备、单场次和单代次，播放、媒体与有效回执校验租约。一条连接只服务一个设备。Web 配置发布只更新相应的设置或已发布内容。

终端将「登记设备并连接」绑定到当次前台操作、登录会话和本机急停计数。登记完成时页面已切到后台，应回前台重新点连接。Android 服务只接收本进程签发的一次性启动标识，消费时重新核对登录与急停计数。急停清除待启动请求并停止当前通道。已连通的助播服务可随通知继续运行，切回抖音后按设备租约和心跳处理送音。[Android 前台服务启动限制](https://developer.android.com/develop/background-work/services/fgs/restrictions-bg-start)

商户可在 Web 直播配置按设备编号核对自己账号的安装登记。停用指定安装时，服务端在同一事务撤销该安装的设备凭据和关联场次租约，取消旧任务并记录停用原因。原设备连接在鉴权时关闭，Android 收到停用结果后停止重连。历史场次继续保留，同账号的新设备正常登记，其他设备可继续助播。

Android 正式版由发布方在构建时配置 HTTPS 根地址，商户只输入账号和密码。保存的会话来源须与正式版地址一致才能续期。调试版可在登录页指定联调地址，离线 USB 自检在两种版本上均可使用。

Android「开播检查」针对当前所选房间和模式，显示本机 USB 回送测试、设备通道以及服务端的授权、评论源配置、worker、语音及讲解状态。首次启动把同一份检查放进开播确认。读取失败时明确提示快照不可用，确认开播仍由现有接口核验授权、设备及模式。真实抖音场次由 worker 在开场时核对，独立观众端按现场步骤确认收音。

「检查弹幕接入」由现场人员单独触发，展示当前选定房间的状态、评论是否到达及接收时间。结果随当前对话框和登录范围更新。确认开播或恢复助播仍是单独操作。

暂停后，Android 在「场次与送音」显示原因和核对步骤。点击「恢复助播」复用开播检查，核对的是该场次绑定的房间和模式。现场人员确认后才提交 `resume`。提交前再次检查当前场次代次和设备接手保护期，值守模式还须具备本机 USB 回送和设备通道。worker 恢复后重新核对原平台场次，换场时原场次结束。

重启 Android 后，先查询当前安装占用中的场次。没有当前场次时，同一次登录可重新查询本机最近一场。仅在当前账号、工作区、服务地址及安装仍一致时展示。终态场次用于回看诊断，继续助播时创建新场次。

```json
{
  "v": 1,
  "type": "play",
  "event_id": "evt_123",
  "seq": 91,
  "session_id": "ls_123",
  "task_id": "task_456",
  "generation": 7,
  "lease_id": "lease_789",
  "config_revision": 12,
  "expires_at": "2026-11-29T12:00:12Z",
  "payload": {
    "media_id": "media_456",
    "duration_ms": 4200
  }
}
```

| 方向 | 消息 | 最小行为 |
| --- | --- | --- |
| 设备 → 服务端 | `hello`、`heartbeat`、`route_status` | 发设备版本、当前路由、最后持久处理的 `seq` 和回执状态。首次或重连先完成 `hello`，再评估是否允许开声。 |
| 服务端 → 设备 | `sync`、`lease`、`play`、`cancel` | `sync` 返回场次、代次、有效租约和当前序号。`lease` 包含服务端时间和剩余有效时长。`play` 在租约内投递，`cancel` 撤销任务或整个代次。 |
| 设备 → 服务端 | `playback_ack` | 回传本回执的 `event_id`、任务内递增的 `ack_seq`、`task_id`、`session_id`、`generation`、状态、时间和错误码。`accepted` 表明接单，`playing` 表明开始本机送音，`completed` 表明本机送音完成。 |

派发状态和 `device_commands` 下发记录在同一事务提交。服务端 `seq` 在设备维度持久递增，用于查漏和恢复顺序，由 `sync` 确认最新有效的基线序号和代次。WSS 转发器只投递已提交记录，按原任务 ID 重发。后端记录 `accepted → playing → completed` 或 `expired`、`stopped`、`failed`，重复回执幂等。设备在第一次送 PCM 前持久记录已开始。重连只重投明确未开始且仍有效的任务，开始状态不明时按已开始处理。

平台换场结束原会话后，服务端可发送 `status=idle` 且 `session_id`、`generation` 和 `lease_id` 均为 `null` 的 `cancel`。Android 收到来自当前设备通道的该消息后立即停声、取消下载和清除原租约。同场定向取消仍校验场次与代次，`status=stopping` 的有效结束请求由设备确认。

`sync` 和 `cancel` 的 `payload.status_reason_code` 是同场状态诊断。`idle` 时为空。播放和停声继续按既有场次、代次和租约执行。

Android 遇到系统音频焦点中断时，通过 `playback_ack` 上报 `status=stopped`，并用 `error_code` 区分 `audio_focus_lost` 与 `audio_focus_unavailable`。后端核对当前值守场次、设备连接、派发任务、租约、代次和回执序号，再暂停场次、作废旧队列及记录一次设备异常。若该任务已按期限标记过期，保留原任务和回执，仍可按同场有效租约确认保护暂停。设备在线及 USB 回送状态继续按各自数据展示。恢复使用 Android 原有检查和手动确认，并进入新代次。

Android 将手动开场或恢复的本机许可绑定到服务端接受的场次 ID 和代次。接收任务和写入 USB PCM 时都匹配该许可、连接及租约。同场较新代次或确认的暂停和结束撤销旧许可。在本次连接尚未收到该场次的状态或租约时，空闲帧可能属于开场前的快照，应用保留等待提示，待下一次场次核对。其他场次或代次的任务仍会被拒绝。

Android 在有效 USB 路由上检查 `AudioTrack` 播放头。播放头走过路由检测写入的静音并越过语音 PCM 第一帧后，发送一次 `playing`。播放头到达语音结束位置，再记录 `completed`。首次写入语音 PCM 前仍持久保存任务去重状态。回执描述本机播放，观众端是否可听通过独立设备核验。[Android AudioTrack](https://developer.android.com/reference/android/media/AudioTrack#getPlaybackHeadPosition())

终端先释放当前播放槽，再发送终态回执。服务端可在处理回执的同一轮派发下一条。任务回执绑定接收该任务的 WebSocket，连接更换后不会通过新连接发送旧回执。

`config_revision` 固定任务使用的版本，`generation` 负责隔离已撤销的场次指令。Android 下载前和开始送音前再次核对 `session_id`、代次、租约和期限。租约只由服务端发放、续期或撤回。

手机每 2 秒上报心跳，首轮租约 6 秒。Android 按最近校准的服务端时间换算本地单调时钟截止值，并提前扣除网络误差。连接明确断开、4 秒未收到有效心跳回执、租约到期、缺失序号无法同步、USB 路由漂移或本机急停时停声清队列。换设备、撤权、接管和结束使旧代次失效。重新上线后先同步和验路由，现场人员明确恢复后只接收新任务。

空闲、准备开场和暂停时，终端仍检查设备通道心跳。底层 WebSocket 保持连接但连续 4 秒缺少应用层回执时，终端清理当前连接并进入重连。重新收到会话同步后，界面再显示设备通道已连接。

### 8.2 音频与硬件协议

1. Android 使用媒体播放前台服务持有单路 `AudioTrack`。确认目标 UAC 输出后用 `setPreferredDevice` 设偏好，播放中用 `getRoutedDevice` 核对实际输出。按 UAC 实际支持的格式对交付 WAV 解码和重采样。实际语音前可写入静音缓冲确认路由。输出漂移时暂停、清空缓冲并释放音轨，防止从扬声器漏播。
2. UAC 输出方向是 **Android → 设备 → MCU**。设备收到 UAC PCM 后以 `AUDIO_OUTPUT = 1` 转发。帧头由 1 字节类型和 4 字节小端的裸 PCM 字节数构成，后接裸 PCM 数据。48 kHz、16 bit、双声道是协议样例的联调基线，格式以固件和 UAC 描述符为准。Android 通过 UAC 送音，CDC 帧由设备和 MCU 两端处理。
3. 如果固件支持回送，链路是 **MCU → 设备 → Android UAC 麦克风 → 抖音收音**。MCU 用 `AUDIO_INPUT = 2` 返回裸 PCM，设备经 UAC 输入端点送回手机。联调核对长度、采样对齐、分段读取、多帧连续传输、供电与真人麦混音。
4. 同机 Android 播放与抖音收音先在目标机型验证。真人麦需要可用的独立混音路径。目标机型同机共存失败时，改用 PC 或第二台 Android 播放，把语音和真人麦混合后送入直播手机的外置输入。

[Android USB 数字音频](https://source.android.com/docs/core/audio/usb) · [AudioTrack 实际路由](https://developer.android.com/reference/android/media/AudioTrack#getRoutedDevice()) · [Android 后台媒体播放](https://developer.android.com/media/media3/session/background-playback)

终端只在播放短句、试听或回送测试音时申请临时音频焦点，并在本次音轨结束后释放。系统拒绝焦点时有明确提示。收到焦点收回回调时，立即暂停并清空音轨，值守送音同时撤销本机许可。试听和离线回送测试在本机结束。系统恢复焦点后，值守由现场人员核对并手动恢复。短时焦点请求允许另一应用按系统策略降低音量，同机抖音采音及来电效果须在目标机型实测。[Android 音频焦点](https://developer.android.com/media/optimize/audio-focus)

### 8.3 联调与上线检查

- 按机型、系统、抖音版本、固件和供电组合记录四项结果。分别验证设备枚举、App 实际输出、录音应用回录、获准的抖音测试直播中独立观众设备可听。回录时让抖音释放麦克风。另检查真人麦、底噪、过载和回授。
- 演练重复消息、过期任务、换场、USB 插拔、来电、断网、服务端重启、账号撤销和终端替换。对照服务端任务状态、设备开始送音日志和观众侧录音。单任务最多一次有效送音，急停的端侧目标为 2 秒内停止送音。
- 后台独立显示评论接入、场次状态、租约持有者、USB 路由、当前任务和最后回执。按[运行诊断口径](#12-部署诊断与数据管理)核对互动积压、送音超时、反复租约异常和组件故障。试点登记现场接管和排查责任人。

## 9. 数据统计与查询

运营统计基于持久化的 `live_sessions`、`playback_tasks` 和 `live_incidents`。所有时间以 UTC 写入，展示与分桶使用 `Asia/Shanghai`。当前有效账号数、当前运行场次和当前设备在线状态为查询当时的快照，单独标注快照时间。

### 9.1 范围与统计口径

默认 `range_days=7`，可切换 `30`。区间包含业务时区的今天，从向前第 `range_days - 1` 天零点开始，到次日零点为止，右端不计入。服务端返回 UTC `window_start`、`window_end` 和 `as_of`。场次在首次有效进入运行状态时写入 `started_at`，重复连接保留初始时间。查询用 `started_at >= window_start AND started_at < window_end` 形成场次集合。助播指标统计已开场的值守场次。影子场次和未开场的值守记录可从「观察与未开场记录」下钻到单场诊断。

| 指标 | 计算规则 |
| --- | --- |
| 助播场次、活跃商户 | 按场次 ID 计数，活跃商户为该集合中去重的 `workspace_id`。趋势按业务日的场次启动时间分桶，补全无场次的日期 |
| 当前账号资格 | 管理员总览按查询时点和所选商户展示有效、待续期、过期和停用数量。待续期包含从今天到第 14 天内到期的有效账号。所选最后一天仍有效，已停用优先归为停用。时间范围切换只影响助播统计 |
| Android 设备状态 | 查询时点前 4 秒内，来自未撤销安装的设备上报视为在线。USB 就绪取在线设备的路由上报。直播配置与数据统计按工作区显示设备数、USB 就绪数、最新在线上报和快照时间 |
| 已播答复 | 只计上述场次下有有效设备完成回执的回复任务，按 `task_id` 去重。分桶继承场次启动业务日，跨午夜完成仍计入归属场次，终端完成送音与观众可听分别统计 |
| 异常场次 | 场次集合中至少有一个已登记异常的场次，单场只计一次 |
| 异常次数与分类 | 按稳定的异常事件 ID 计数，按类别分组。重传复用事件 ID，恢复后再失败形成新事件。持续性故障在一次异常开放期间只计一次 |
| 单场明细 | 实际房间、开始和结束时间、运行状态、已播数量、分类及最后错误、设备和送音回执摘要 |

聚合先构建已授权且已筛选的场次集合，分别按 `session_id` 汇总播放任务与异常，再合并成概览、趋势和列表，避免多表连接导致重复计数。回执只允许任务状态合法推进，首次确认完成以幂等更新写入，重传或延迟到达的旧状态不会覆盖。异常在源 ID 或 `(session_id, producer_id, event_id)` 上做唯一约束。场次历史房间取开场时记录，后续改默认房间无需重算。

看板、管理员账号摘要、原汇总接口和单场明细按同一规则判定完成回执。回执须来自该任务的原下发设备，接收时刻在派发时间至查询截止时点之间，含两端。历史任务缺少派发时间时从建单时间起算，缺少原下发设备时使用场次绑定设备。起播期限用于核验开始送音，已存的有效完成回执可发生在起播期限之后。单场明细按同样的规则分别计算已播答复和已播讲解。Web 和 Android 的场次诊断分别显示任务状态与设备完成回执。任务已标记完成且缺少有效回执时，界面提示核对回执。

送音时延统计以场次首次开场的北京时间日期归入区间和每日分组。只统计值守场次中匹配评论的互动回复任务，抖音评论源与本地联调分别计算。每项样本取后端收到评论至收到原下发设备首个有效 `playing` 回执的毫秒差。同任务只取一个样本，回执须不早于派发时间或历史任务的建单时间，并早于任务到期。换机后继续按旧任务各自的送达设备验证回执。无有效样本的任务仍计入回复任务数，其中状态为 `expired` 的回复任务单独计数。

P50、P95 采用最近秩法。把有效时延从小到大排序，分别读取从 1 开始的第 `ceil(0.50 × n)`、`ceil(0.95 × n)` 项。零样本的分位数为空，实际零毫秒可作为样本。单场诊断和 Web 总览使用同一口径，整场统计覆盖所有符合条件的任务。独立观众端听音单独在现场登记。

商户在 Web 单场明细的「独立观众听音」登记实际听音结果。每次登记关联一个已下发的回复或讲解任务，允许补录观察时间、实测延迟、收听设备说明和备注。同一任务可追加记录，显示最近观察和记录数。设备完成回执属于设备消息，已播答复和设备时延继续以设备回执计算。管理员查看任务、结论、时间和记录数。Android 场次诊断可读取本工作区记录，并按选中的任务编号查找。

看板通过一次聚合请求读取汇总、趋势、异常、时延与首批场次。服务端生成同一个 `as_of` 和业务日区间，在一致读事务内完成权限校验及聚合。场次开场时间、有效完成回执和异常事件都受此时点限制。跨午夜完成的回复沿用场次开场日。刷新重新取时点并纳入迟到回执，设备在线等当前状态按快照时间标注。

### 9.2 查询路径与分页

| 入口 | 路径及筛选 |
| --- | --- |
| 看板快照 | `GET /admin/analytics/dashboard` 或 `GET /reports/dashboard`。管理员可按 `user_id` 筛选，商户可按 `room_id` 筛选。平台总览传 `overview=true` 只读汇总和场次，数据分析和数据统计读取完整聚合 |
| 异常事件 | `GET /admin/analytics/exception-events` 或 `GET /reports/exception-events`。传入看板的 `range_days`、`user_id` 或 `room_id`、`exceptions.snapshot` 及异常分类 `code`。事件含场次编号、房间、来源及发生时间。请求可传 `limit` 和 `cursor` 分页 |
| 观察与未开场记录 | `GET /admin/analytics/diagnostic-sessions` 或 `GET /reports/diagnostic-sessions`。沿用看板的日期和商户或房间筛选。按 `created_at DESC, id DESC` 返回已进入运行流程的影子场次及未开场的值守记录。每场汇总当前截止时点以前、与场次来源一致的弹幕条数及最近接收时间 |
| 管理员分析 | `GET /admin/analytics/{summary,trends,sessions,exceptions}`。支持全部商户或可选 `user_id`，时间用 `range_days`，单场详情使用 `GET /admin/analytics/sessions/{id}` |
| 商户报表 | `GET /reports/{summary,trends,sessions,exceptions}`，单场使用 `GET /reports/sessions/{id}`。支持 `range_days` 和可选 `room_id`，工作区由认证上下文限定 |
| 互动回复送音时延 | `GET /reports/playback-latency` 与 `GET /admin/analytics/playback-latency`，沿用近 7／30 天、商户房间与管理员用户过滤。真实来源及本地联调分别返回总体与每日样本 |

总览、趋势、异常分类和场次列表共享同一组筛选。异常下钻继承时间和账号或房间条件，附加异常类别。商户可查询本工作区留存的历史房间及场次，接口对房间 ID、场次 ID 和游标分别校验归属。管理员仅可查看运营元数据。场次列表使用 `started_at DESC, id DESC` 做游标分页；异常列表按异常发生时间与事件 ID 做稳定排序。响应返回 `next_cursor`，游标绑定查询范围和查询时点，修改筛选后重新从第一页请求。越权资源返回 `404`，无效筛选或游标返回 `422`。

异常事件以原看板纳入统计的已开场值守场次为范围，并要求事件发生于看板截止时点及以前。换机记录作为交接历史显示。异常下钻的签名快照绑定请求者及筛选，事件游标同时绑定快照时间和分类。相同发生时刻按事件 ID 倒序，因此同场两次异常可分别回看。事件列表可打开所属场次的当前明细，并标明真实评论源与本地联调来源。

索引覆盖场次的工作区、房间、开始时间及稳定排序键，以及任务的场次、类型和完成状态，异常的场次、类别和时间。看板游标绑定登录权限、筛选范围、截止时间和分页位置。追加页继续使用原截止时间统计场次、回执和异常。场次运行状态由该页请求时可读的数据给出。页面切换筛选时替换上一组响应，晚到的旧响应按请求筛选条件丢弃。

观察记录的游标绑定账号、筛选和首次读取截止时间。记录中的当前状态以该页请求为准。评论正文在商户有权限的单场明细中查看，管理员列表和详情提供运营状态、时间和计数。诊断中的业务场次编号和 Android 摘要用于匹配同一场。

**验收。** 以业务日 23:59 开场、次日送音完成的用例核对日期归属。对同一完成回执重放三次仍为一次播报；同场有两次独立 USB 异常时计一场异常、两次异常。不同商户使用相同房间键时各自只读自有数据。7 天和 30 天的概览、日趋势和会话下钻使用同一分母，换页排序稳定。

## 10. REST 接口契约

### 10.1 公共规则

下列路径以 `/api/v1/live` 为前缀。HTTP 采用 HTTPS、UTF-8 JSON 和可追踪的 `request_id`。成功包为 `{"data": <对象>, "request_id": "…"}`，失败包为 `{"error": {"code": "…", "message": "…", "details": {}}, "request_id": "…"}`。列表用 `data.items`、`data.next_cursor`，空列表为 `[]`。资源 ID 按字符串处理，时间按 UTC RFC 3339 传输，密码与私密链接排除出日志。

业务读取与变更均按服务端签发的客户端受众、作用域、当前角色和工作区核验。商户统计和配置以登录主体的工作区为准。设备身份单独签发，只用于设备任务、媒体、心跳及回执。跨工作区资源按不可见处理并返回 `404`，可见资源上的越权动作返回 `403`。后台路径不会凭客户端声明获得管理权，现场控制只接受 Android 商户运营主体。

创建用户、添加房间、发布 FAQ、登记安装实例、创建场次与现场控制等有副作用操作使用 `Idempotency-Key`。`idempotency_keys` 保存调用主体、客户端、路径和动作、键、请求摘要及非敏感响应。原键同参数回放结果，改参数返回 `409`。创建或重置账号时的初始密码只在首次成功响应展示并使用 `Cache-Control: no-store`，重试不返回原密码。

幂等结果和业务状态在同一事务提交。设备登记的响应再次读取时返回原安装实例 ID，设备密钥与令牌通过设备认证路径单独签发或刷新。

### 10.2 登录和平台管理

| 方法与路径 | 契约与权限 |
| --- | --- |
| `POST /auth/login` | 请求 `username`、`password`、`client=web` 或 `android`。验证密码与服务有效期，服务端选择角色、受众和作用域，返回访问令牌、刷新信息、主体及过期时间。Android 仅签发商户会话 |
| `POST /auth/refresh`、`POST /auth/logout` | 续签时核验原客户端、刷新凭据版本与资格，轮换刷新凭据。退出撤销当前会话。Android 退出同步使关联现场租约失效 |
| `POST /auth/change-password` | 已登录商户提交 `current_password` 和 `new_password`。新密码为 12 至 300 个字符，按原输入校验。旧密码错误或新旧相同返回 `422`。成功返回 `200` 和 `password_changed=true` 并撤销旧会话。响应禁止缓存，改密请求不进入通用幂等缓存 |
| `GET /me` | 返回角色、工作区、资格状态、有效期和服务端授权能力。客户端据此展示对应界面 |
| `GET/POST /admin/users` | 管理员按关键词、状态、有效期分页查询。创建时提交账号、工作区名称及服务有效日期，事务内创建账号、工作区及权限，返回新 ID 与仅展示一次的初始密码 |
| `GET/PATCH /admin/users/{id}` | 管理员查看账号详情或更新服务有效期。有效期所选日期当天有效，后台按业务时区次日零点换算为 UTC 截止 |
| `POST /admin/users/{id}/disable`、`/reactivate`、`/reset-password` | 管理员提交 `reason` 写审计。停用与重置撤销目标会话、刷新权限和关联播放租约，终止旧任务。重新启用后由商户重新登录及开场。历史数据保留 |
| `GET /admin/users/{id}/audit` | 管理员查看账号、房间授权和设备变更审计，返回操作者、动作、理由、时间和结果 |
| `GET/POST /admin/users/{id}/room-grants` | 只允许平台管理员读取及录入该商户的房间授权。列表按房间标识分页，支持 `room_key` 精确筛选，返回当前资格状态、已经绑定的房间名称、许可范围、UTC 截止时间和 `etag`。创建时提交 `room_key`、`authorization_ref`、`valid_until` 和 `Idempotency-Key` 请求头，许可字段默认关闭，重复房间返回 `409` |
| `PATCH /admin/users/{id}/room-grants/{grant_id}`、`POST /admin/users/{id}/room-grants/{grant_id}/revoke` | 更新有效期或用途、恢复或撤权。带 `If-Match` 和 `Idempotency-Key`，过期版本返回 `412` 及当前记录。恢复提交 `restore_revoked=true` 和该房间未使用过的审批编号，撤权使用独立审批编号。CLI 与网页共享版本和管理员审计 |
| `GET /admin/analytics/{summary,trends,sessions,exceptions}`、`GET /admin/analytics/sessions/{id}` | 管理员使用 `range_days=7` 或 `30` 与可选 `user_id`，获取平台统计、趋势、场次列表、异常明细或单场详情。`summary` 的 `account_status` 包含 `active`、`due_soon`、`expired`、`disabled`，与 `as_of` 取同一时点。管理员用户详情复用按账号筛选的 7 天汇总 |
| `GET /admin/analytics/dashboard` | 平台管理员读取一致时点的看板，沿用 `user_id`、`range_days`、`limit`。平台总览提交 `overview=true`。用原筛选条件和 `cursor` 读取下一批场次 |
| `GET /admin/analytics/diagnostic-sessions` | 平台管理员读取观察与未开场记录，可按 `user_id` 和 `range_days` 筛选。返回创建时间、模式、状态原因与评论数量等运营信息 |
| `GET /admin/analytics/sessions/{id}/listener-checks` | 管理员查看该场已下发任务的设备完成回执及观众听音结论。结果提供观察时间、登记时间和实测延迟等运营字段 |
| `GET /admin/analytics/sessions/{id}/tasks/{task_id}/evidence` | 管理员按场次和已下发任务读取脱敏验收快照，格式与商户导出一致 |
| `GET /admin/operations` | 平台管理员读取 worker 心跳、当前场次的评论源与设备状态、待发记录和历史回执，以及近 15 分钟的来源、语音和设备故障。每场的 `playback_available` 表示当前送音状态可核验。默认返回最近 30 个占用中的场次，每次最多 100 个 |

房间授权有效期包含所选北京时间日期。普通更新省略许可字段时沿用原值，恢复时省略该字段则关闭对应许可。迁移 `0016_room_grant_revision` 为存量授权初始化版本。网页发生版本冲突时保留输入，管理员核对当前记录后再提交。

`GET /admin/users/{user_id}/voice-profiles` 分页读取该商户默认工作区的音色，包含业务 ID、MiniMax 音色 ID、名称、启用状态、是否为当前默认及状态 `etag`。`POST` 向同一路径提交 `provider_voice_id` 和 `label`，请求头带 `Idempotency-Key`。成功写入音色和管理记录，同一请求可以安全重试。一个工作区内同一供应商 ID 只录入一次。Web 与运维命令共享写入规则。默认音色由商户通过共享设置选择，录入阶段只保存资料。

管理员使用 `PATCH /admin/users/{user_id}/voice-profiles/{voice_id}` 停用或恢复音色，请求体包含 `enabled` 和 `reason`，请求头带 `If-Match` 与 `Idempotency-Key`。旧版本返回 `412` 及当前详情。停用当前默认音色时，在同一事务清空关联设置并递增配置版本。默认受影响，或当前代次有未完成任务使用该音色的值守场次暂停并记录 `voice_disabled`。暂停撤销设备租约、取消未完成任务，并将原因写入管理诊断。影子观察继续收取评论。真实来源的值守启动和恢复须有可用的默认音色。启用后由商户另行保存默认音色并在 Android 手动恢复。

迁移 `0021_voice_availability` 为存量音色初始化状态版本。每次启停递增版本。FAQ、讲解和试听缓存，以及在途合成写回，按音色状态版本核验。存量音色在初始版本沿用原缓存标识。停用会清除该音色已保存的试听音频，保留试听限流记录。恢复启用后，预生成和实时合成使用新版本。

### 10.3 商户共享配置、报表与 Android 操作

| 方法与路径 | 契约与权限 |
| --- | --- |
| `GET/PATCH /settings` | Web 与 Android 商户读取默认房间、默认音色、配置版本及 `reply_model_mode`。模型模式为 `off`、`observe` 或 `assist`。更新只提交修改字段，带 `If-Match`，不匹配返回 `412` 与当前版本 |
| `GET /rooms/eligible` | Web 与 Android 商户读取当前工作区获准但尚未添加的抖音房间。每项包含 `room_key`、`allow_playback` 和 `valid_until`，有效期为 UTC 截止时刻或空值。用 `limit` 和 `cursor` 分页，响应含 `next_cursor`，审批编号保存在管理员审计中 |
| `GET /rooms/{room_id}/audio-readiness` | Web 与 Android 商户读取本工作区房间的准备快照。返回 `room_id`、UTC `as_of`、`voice_label` 和 `faq` 与 `narration` 的 `published`／`prepared` 计数。状态为 `available`、`playback_not_authorized` 或 `voice_unavailable`，状态不可用时计数为零占位。响应不可缓存 |
| `POST /rooms/{room_id}/audio-preparation` | 网页商户确认一批准备。请求附 `Idempotency-Key`、`kind`（`faq` 或 `narration`）和 `settings_revision`。每批最多 3 条。安卓商户可读取准备状态及从浏览器定位房间 |
| `GET/POST /rooms` | 查看当前工作区已添加的房间及授权状态，或按 `room_key` 和 `label` 加入房间。有效授权附带 `allow_playback` 和 `authorization_window`。无有效授权时这两个字段为空。添加请求可以传 `prefer_as_default: true`，共享默认房间为空时在同一事务保存默认并更新配置版本。旧客户端可传已有授权记录的内部 ID `authorization_ref` |
| `POST /rooms/{room_id}/source-check` | Web 和 Android 商户显式检查本工作区已授权房间。请求体为空或 `{}`。授权仅允许观察时也可调用。响应包含 `room_id`、检查结束时间 `as_of`、`observation_seconds`、`source_probe`、`source_observation`，以及可空的 `observation`。响应不可缓存 |
| `POST /rooms/{room_id}/reply-preview` | Web 和 Android 商户提交 `{text}`，在本工作区且仍获准的房间试算。返回 `room_id`、UTC `as_of`、`allow_playback`、规则结果 `rule` 及模型候选状态 `model`。响应为 `private, no-store` |
| `POST /rooms/{room_id}/reply-evaluation` | 商户提交 `{cases}`，同一工作区和获准房间。返回 `room_id`、UTC `as_of`、`allow_playback`、`summary` 以及按提交顺序排列的 `results`。响应为 `private, no-store` |
| `GET/POST /faq`、`GET/PATCH /faq/{id}`、`POST /faq/{id}/publish`、`POST /faq/{id}/withdraw` | 两端读取／创建草稿、编辑、发布和撤回。详情返回独立 `ETag`。编辑及发布状态变更使用 `If-Match`，发布和撤回用幂等键重试 |
| `GET/POST /knowledge`、`GET/PATCH /knowledge/{id}`、`POST /knowledge/{id}/publish`、`POST /knowledge/{id}/withdraw` | 两端按房间维护商品资料。草稿和生效快照分别返回版本及到期时间。写入以 `If-Match` 防并发覆盖，创建和发布状态操作按幂等键重试 |
| `GET/POST /narration`、`GET/PATCH /narration/{id}`、`POST /narration/{id}/publish`、`POST /narration/{id}/withdraw` | 两端按房间维护有序讲解稿、轮间等待和每日时段。`playback_window` 和 `published_playback_window` 为 `null` 或含 `start`、`end` 的对象，时间为 `HH:mm` 且起止不同。`PATCH` 传 `null` 清除草稿时段。编辑及发布状态操作使用 `If-Match`，创建与发布状态操作按幂等键重试 |
| `GET /voice-profiles` | 商户读取工作区可用音色及显示名 |
| `POST /voice-profiles/{voice_id}/preview` | Web 与 Android 商户试听本工作区启用的音色，可提交空对象。响应为私有且不可缓存的 JSON，包含 `voice_profile_id`、`source`、`format`、`duration_ms`、`sha256` 和 `wav_base64`。本地联调返回标记为 `fixture` 的测试音。未缓存请求受工作区频控约束 |
| `GET /reports/{summary,trends,sessions,exceptions}`、`GET /reports/sessions/{id}` | 商户查看自身报表。`range_days=7` 或 `30`，支持可选 `room_id`，汇总、趋势和下钻采用同一过滤与口径。单场返回最近 20 条 `comment_decisions`，`pipeline.playback` 为当前送音快照，`device_transfers` 返回设备交接时间。交接记录独立于运行异常统计 |
| `GET /reports/sessions/{id}/comment-review` | 本工作区的商户读取本场漏答，默认 20 条，每页最多 50 条。返回场次和房间 ID、`items` 与 `next_cursor`，正文清理后为 `null`。按接收时间和事件 ID 倒序，签名游标绑定账号、工作区、场次和来源，并保留首次查询的接收时间上界。响应为 `private, no-store` |
| `GET /reports/dashboard` | 商户读取本工作区一致时点的看板，支持 `room_id`、`range_days` 和 `limit`。用原筛选条件和 `cursor` 读取下一批场次 |
| `GET /reports/diagnostic-sessions` | 商户读取本工作区的观察与未开场记录，按 `room_id` 和 `range_days` 筛选。响应包含 `as_of`、业务日期范围、`items` 和 `next_cursor`，不可缓存。单场列表项提供 `comment_count`、`last_comment_at` 及当前场次状态，评论正文通过商户单场详情读取 |
| `GET/POST /reports/sessions/{id}/listener-checks` | 商户读取或登记本场独立观众听音。GET 默认返回最近 20 个已下发任务，可用 `task_id` 定位旧任务，包含 `device_completed_at`、`latest_check` 和 `check_count`。POST 携带 `Idempotency-Key`，提交任务和实际听音结论，重复发送同一请求返回原记录 |
| `GET /reports/sessions/{id}/tasks/{task_id}/evidence` | 商户按编号读取本工作区单个已下发回复或讲解任务的验收快照。未知、跨场次、跨工作区及尚未下发的任务返回 `404` |
| `GET /reports/device-status` | 商户读取当前工作区 `online_devices`、`usb_ready_devices`、`latest_online_at` 和 `as_of`。快照独立于日期和房间筛选。没有在线设备时 `latest_online_at` 为空 |
| `POST /app/installations` | Android 登录后按工作区和安装标识幂等登记并获取独立设备身份。登记设备后仍须取得场次短期播放租约 |
| `GET /app/installations` | 商户 Web 和 Android 按 `limit`、`cursor` 查看本人及当前工作区的设备。每项返回服务端设备 ID、名称、登记时间、停用时间、`online`／`offline`／`revoked` 状态及 USB 就绪。分页返回 `next_cursor` 和 `as_of` |
| `POST /app/installations/{id}/revoke` | 商户携带幂等键与 `reason` 停用本人安装。返回停用后的设备。现有设备令牌失效，重新登记相同安装或申请令牌返回 `403 installation_revoked` |
| `POST /app/installations/{id}/token` | Android 用仍有效的商户会话为该安装实例取得或续领设备短期令牌。校验安装归属、状态和凭据版本，响应不可缓存 |
| `GET /app/rooms/{room_id}/start-readiness` | Android 读取开播准备状态。提交 `mode=shadow` 或 `attended`、可选的本机 `device_id` 和 `narration_enabled`。仅查询本人工作区房间、本人安装和配置状态，外部资源 ID 返回 `404`。响应包含 `room_id`、模式、UTC `as_of`、`checks` 和可空的 `authorization_window`，不可缓存 |
| `POST /app/sessions`、`GET /app/sessions/{id}`、`GET /app/sessions/current?device_id=…` | Android 创建准备中的场次或读取状态。创建指定授权 `room_id`、登记 `device_id` 和允许的 `mode`。仅有观察授权时创建值守草稿返回 `403 room_authorization_required`。读取返回场次及 `playback` 快照，当前设备没有占用中的场次时 `current` 返回空 |
| `GET /app/sessions/transferable?device_id=…` | Android 读取同账户、同工作区可接手的值守场次。仅返回与目标安装不同、已开场且当前房间仍允许播报的运行或暂停场次 |
| `POST /app/sessions/{id}/device-transfer` | Android 提交备用机 `device_id`、当前 `expected_generation` 和幂等键。成功返回同一场次的新代次、已暂停状态和 `transfer_ready_at`。旧控制会话收到 `409 session_controller_changed`，备用机过早恢复返回 `409 device_transfer_wait` |
| `GET /app/sessions/{id}/comments` | Android 查询当前工作区的最近评论。响应包含接收时间、处理状态、`action`、`reason_code` 和 `evidence` |
| `GET /app/sessions/{id}/diagnostics` | Android 查看本工作区场次的来源、设备及最近 5 条评论到播报的时间线。Web 商户和管理员在各自场次明细中读取同一快照 |
| `GET /reports/playback-latency`、`GET /admin/analytics/playback-latency` | 查询回复送音时延。返回 `as_of`、`window_start`、`window_end`、按 `source` 分组的 `items` 及有任务的 `days`。每组含 `reply_tasks`、`sample_count`、`expired_without_play_count`、`p50_ms` 和 `p95_ms`。单场诊断中的 `reply_latency` 使用同一结构 |
| `POST /app/sessions/{id}/controls` | Android 发送 `start`、`pause`、`resume`、`takeover`、`stop`、`narration_on` 或 `narration_off`，校验状态与 `expected_generation`。仅值守场次可在创建时设置 `narration_enabled`，或在已启动的场次切换讲解。`start`、`stop` 异步返回 `202`。抖音开停播由授权开播端负责 |
| `WSS /devices/stream` | 完整路径为 `/api/v1/live/devices/stream`。设备令牌建连，传输播放、取消、租约及 ACK。详细消息见第 8 节 |
| `GET /devices/media/{id}?task_id=…` | 设备凭令牌下载任务对应的私有音频。下载前核对设备、工作区、有效租约、任务代次和期限 |

Android 场次读取和控制响应、商户与管理员的单场详情、管理员运行诊断提供可空的 `status_reason_code`。存量场次或没有已知原因时为 `null`，界面使用通用提示。响应只发送已定义的原因码。

音频准备快照的 `preparation` 为 `null`，或返回 `status`、`batch_limit` 和 `settings_revision`。`available` 支持提交，`tts_unconfigured` 表示语音服务未就绪。执行响应包含 `room_id`、`kind`、`source` 和 `pending`、`stored`、`cached`、`stale`、`failed` 计数。同一幂等键在执行中返回 `202` 与 `retry_after_seconds`，完成或过期返回 `200`。默认音色或设置版本变更返回 `409`，另一批正在运行或触发间隔限制返回 `429`，语音服务未配置返回 `503`。响应使用 `Cache-Control: private, no-store`。

商户首次添加房间的操作使用现有幂等键。房间绑定时重新核验工作区的有效授权，设置默认和创建房间一并提交。两端同时添加不同的房间时，先保存的默认值保留，另一个房间仍可以加入。`prefer_as_default` 为 `false` 或省略时仅添加房间，并沿用旧请求的幂等行为。已提交的重试返回原绑定结果。两端随后读取 `/settings` 同步当前默认值及版本。

观众听音的 `result` 为 `audible`、`partial` 或 `not_audible`。可选 `observed_at` 接受带时区且不晚于登记时间的 RFC 3339，缺省时使用服务端 `recorded_at`。`delay_ms` 为实际测得的非负整数毫秒，填写「未听到」时留空。`device_label` 和 `note` 是商户可读字段。历史任务缺派发时间时，可用同一送达设备的有效回执证明曾派发。服务端读取排序以观察时间、登记时间和记录 ID 确定最近一条。

单任务证据使用 `Cache-Control: private, no-store`。两类账号从同一套只读查询获得版本 `schema_version=1` 及 UTC `as_of`。任务按精确编号查找，包括已经离开最近列表和设备交接前的历史任务。Web 在用户主动点击时将响应保存为 JSON，服务端按请求生成快照。

| 字段 | 内容 |
| --- | --- |
| `scene` | 内部场次 `id`、来源 `source`、模式 `mode`、当前 `status`、开始和结束时间 |
| `task` | 任务 `id`、类型、状态、代次、入队、开始生成、音频就绪、实际派发、有效期和音频时长 |
| `trigger` | 回复关联的内部评论事件编号 `event_id`、来源和接收时间、决策及原因。讲解或缺少可信关联时为空 |
| `device` | 原派发设备的有效接单、开始送音和完成回执时间。`receive_to_play_ms` 采用评论接收至有效起播回执的时差 |
| `listener` | 观众登记次数 `check_count` 和最近一次 `latest_check`。最近一条含结论、观察和登记时间，及可选的实测延迟 |

缺失的阶段时间和时延以 `null` 表示，`0` 毫秒可作为有效测量值。历史任务通过有效回执证明曾派发时，实际派发时间仍为空。导出按白名单取值，排除评论、回复或讲解正文、外部账号和消息标识、设备标识和路由、收听设备说明和备注、媒体地址及供应商凭据。

看板快照响应包含 `as_of`、`window_start`、`window_end` 和 `sessions`，不可缓存。首次请求还返回 `summary`、`trends`、`exceptions` 及 `playback_latency`，平台总览省略后三项。分页请求只返回同一截止时间下的 `sessions`。无效游标或筛选不一致返回 `422`。

开播检查中的 `room_authorization` 表示房间当前许可，`source` 表示配置类型，`timestamp` 表示值守所需来源时间配置。`worker`、`tts` 使用新鲜的进程心跳，`voice` 核对本工作区启用的默认音色，`device` 核对安装与最新 USB 上报，`narration` 核对选中的开场讲解是否已发布。影子模式或本地联调不适用的项目返回 `not_required` 或 `not_requested`。本地联调开启讲解时仍检查默认音色。请求只读取本机配置和数据库，现场评论与观众听音另行验证。

弹幕接入检查中的 `source_probe` 区分在线、未开播、账号暂无房间、找不到房间、待确认、不可达、未配置和本地联调。`source_observation=received` 表示同场且时间已核实的新评论。`unverified_comment` 表示观察到评论帧且时间仍待核验。`no_comment` 表示连接已确认，但在本次窗口内没有观察到评论。连接提前关闭、房间结束或无法确认分别返回对应状态。`observation` 只含 UTC `received_at`、可空的 `source_at` 和 `fresh_comment`。单进程最多同时检查两个房间，同房两次检查开始至少间隔 15 秒，限频返回 `429 room_source_check_limited` 及建议等待秒数。

修改共享设置、编辑或发布／撤回 FAQ、商品资料与讲解稿时，缺少版本条件返回 `428`。过期场次、占用冲突或陈旧代次返回 `409`。参数校验用 `422`，凭据无效用 `401`，限频用 `429`。控制请求超时后带原幂等键重试，再查询最终状态。终态场次只读，重新开场先创建新场次。

创建资源返回 `201`，同步成功的其他操作返回 `200`。`202` 响应返回可再次查询的资源 ID。列表上限和各端轮询间隔由部署配置，限频响应携带 `Retry-After`。

Web 或 Android 修改默认房间时，先取 `GET /settings` 的当前版本。使用其 `ETag` 作为下次写入的 `If-Match`。

~~~http
PATCH /api/v1/live/settings HTTP/1.1
Host: api.example.test
Authorization: Bearer <访问令牌>
If-Match: "live-settings-12"
Content-Type: application/json
Content-Length: 34

{"default_room_id":"room_example"}
~~~

成功响应附带新 `ETag` 及完整配置。冲突响应例中版本是供客户端展示的当前值，客户端重新读取后再提交。

~~~json
{
  "error": {
    "code": "settings_version_conflict",
    "message": "配置已经更新",
    "details": {"current_revision": 13}
  },
  "request_id": "req_example"
}
~~~

Android 在 `/app/sessions/{id}/controls` 请求体中附上当前读取到的代次。

```json
{
  "action": "pause",
  "expected_generation": 7,
  "reason": "人工临时接管"
}
```

典型错误的稳定代码包括 `generation_conflict`、`room_already_active`、`device_already_active`、`room_authorization_required` 和 `settings_version_conflict`。前端按代码决定重载、引导核对授权或提示占用，不依赖中文错误描述做分支。

## 11. 持久化、授权隔离与事务

全局主键采用 UUID，外部平台 ID 以字符串保存。业务时间用 PostgreSQL `timestamptz` 存储，API 返回带时区的 ISO 8601。工作区数据都带 `workspace_id`。关联行使用相同工作区约束，所有用户与设备访问先由服务端推导范围。管理员平台汇总采用独立接口，返回账号及必要统计，不回传观众标识或原始话术。

| 表或数据组 | 主要字段 | 约束及索引 |
| --- | --- | --- |
| `users`、`workspaces`、`workspace_memberships` | 登录名规范值、密码哈希、账户状态与 `credential_version`，工作区、用户和角色 | 登录名规范值唯一，成员 `(workspace_id, user_id)` 唯一，平台角色由可信管理权限维护 |
| `workspace_entitlements`、`auth_sessions` | 资格截止、会话当前截止和签发时的刷新期限、撤销版本、签发受众、刷新凭据摘要及撤销时间 | 按账号与工作区查询，刷新凭据轮换，资格版本和凭据版本用于吊销 |
| `live_rooms`、`room_grants`、`live_settings` | 房间与平台标识、获准用途、有效期、默认房间、FAQ／音色引用、配置修订 | 房间 `(workspace_id, platform, room_key)` 唯一，设置每工作区一行，授权与设置更新受工作区约束 |
| `faq_versions`、`voice_profiles` | 已发布版本、内容哈希、来源与生失效、默认音色与编码 | 发布内容不可变，旧版本留历史引用。按工作区和当前有效索引 |
| `faq_audio` | 问答 ID、音频缓存标识、WAV 内容、SHA-256 和毫秒时长 | 每条 FAQ 最多保留一条，工作区通过所属 FAQ 确定。音频随 FAQ 删除，仅供后端生成设备任务 |
| `narration_audio` | 讲解稿 ID、零起始句序、缓存标识、WAV 内容、SHA-256 和时长 | 每个讲解稿句序仅保留一条，最多 30 条，工作区通过所属讲解稿确定。按当前发布批次及音色验证后用于生成设备任务 |
| `live_devices`、`live_sessions` | 安装 ID、终端账户、连接状态、当前路由、房间、平台场次、首次开始、终态、当前代次、可空的状态原因、租约所有权与设备转移恢复时间 | 安装 `(workspace_id, installation_id)` 唯一，活跃场次由局部唯一索引和申请租约事务约束。按工作区与开场时间建立索引 |
| `comment_events`、`reply_decisions` | 最小化事件、UTC 入站、来源 ID、场次代次、决策、所引用的知识版本 | 来源 ID 有效时 `(session_id, source, source_message_id)` 唯一，决策幂等关联评论与策略版本 |
| `playback_tasks`、`playback_receipts`、`device_commands`、`media_assets` | 阶段、类型、任务与场次代次、原送达设备、TTS 版本、到期、领取者与期限、设备回执和调度消息、资产校验值及清理时间 | 回执事件 ID 唯一，设备下发 `(device_id, seq)` 唯一，任务终态只前进。待播按状态和调度时间索引，媒体引用受任务和工作区约束。转移后的旧回执按原送达设备查询 |
| `listener_checks` | 任务 ID、登记人、听音结论、观察和登记时间、实测延迟、收听设备说明和备注 | 工作区通过所属任务和场次确定。按任务和观察时间索引。幂等响应仅保存结果及时间等元数据 |
| `live_incidents`、`audit_events`、`idempotency_keys` | 场次异常、异常归并键、操作者、目标、前后状态摘要、错误分类、请求摘要和响应引用 | 异常按场次与事件去重。审计按争议时间可追溯。幂等键按主体、操作与键唯一 |

关键事务包括开户与审计、资格和租约截止更新、配置修订校验、场次所有权与代次、回执推进。资格撤销和密码重置先写失效状态，再通过设备连接送出停声。终端在本地租约到期时自行停声。确认音频已送出或发送结果不明时，恢复流程禁止重放当前任务。

SQLite 联调中，评论入库和设备通道先取得写事务，再读场次与授权。并发到达时，评论入库等待设备事务释放写锁，取得写锁后以当前时间核对授权和评论新鲜性。PostgreSQL 由场次行锁保护评论入库。

迁移按版本放在 `backend/migrations/`。部署先跑迁移再启动 API 与 worker。涉及大表修改时，先增加兼容字段和索引，再发布新读写路径，最后在旧进程下线后清理。发布前在测试库验证迁移、索引及回退方案。业务账号和媒体资产的权限按同一工作区范围检查。

## 12. 部署、诊断与数据管理

### 运行配置

| 配置类别 | 起步配置 |
| --- | --- |
| 数据库与密钥 | `DATABASE_URL`、登录签名密钥和轮换参数。Web、Android 与设备令牌区分用途和有效期 |
| 评论来源 | 采集适配器与私网地址、内部 Bearer、测试房间允许范围和重连策略。应用读取状态时分清采集进程、业务会话和真实抖音场次 |
| 模型与语音 | 供应商账号、模型和音色白名单、任务截止时间、输入和生成长度、工作区费用配额、已审离线资产 |
| 媒体与队列 | 私有路径或对象存储、签名有效期、文件大小、过期清理、领取租约、重试限额与队列容量 |
| 时间与监控 | 默认报表时区 `Asia/Shanghai`。配置结构化日志、请求关联、队列与语音指标、设备心跳与报警阈值 |

本地验收可用单主机 PostgreSQL、API 和 worker。正式部署把数据库和采集服务置于私网，经 TLS 对 Web 和 Android 提供 HTTPS/WSS。管理员首账号通过部署引导一次性建立，账户密码按 Argon2id 保存摘要。密钥由环境或密钥服务注入，浏览器和 Android 仅持有对应会话凭据。API 的 `/healthz` 仅检查进程，`/readyz` 检查数据库及迁移版本。评论来源可用性、worker 心跳和设备状态分别由内部诊断查询呈现。

单机部署样例由 Caddy 在同一个 HTTPS 域名提供 Web、API、设备 WSS 和媒体下载，FastAPI 监听回环端口。Android 客户端按签发时的会话和源站使用设备凭据，续期、WSS 和音频下载沿用该源站。[HTTPS 和 WSS 部署](https-deployment.zh-CN.md)

Windows 试点用 `app.launch` 将同一份本机配置传给迁移、API、worker 和运维工具。`check` 校验配置值，`migrate` 应用数据库迁移。`serve` 验证本次 API 的 `/readyz`，源模式再等待本次启动的 worker 更新心跳。退出时回收同批创建的进程。启动就绪、来源收到评论、设备送音和观众端听音分别记录。[运行手册](../README.md)

首次配置评论时间时，运维可在获准房间的预检观察中开启 `--diagnose-timestamps`。诊断汇总同场次评论的候选时间字段、秒或毫秒匹配数和消息标识去重计数。输出为脱敏计数。通过当前来源配置、场次和连接时间边界判定的 `fresh_comment` 仍用于值守预检。[评论源验收](field-acceptance.zh-CN.md#1-核对评论源)

worker 每两秒续写一次进程心跳，正常退出时标记停止，八秒未更新的实例显示失联。管理员运行诊断独立展示来源租约、最近收到评论的时刻、设备心跳及 USB 就绪状态。来源已连接且没有收到评论时，可以正常显示为暂无评论。故障汇总使用最近 15 分钟的固定类别，用户正文、设备原始路由和供应商凭据不进入管理视图。

运行诊断与单场详情使用相同的当前送音条件。系统按可见场次批量核对活动的值守场次、当前代次、来源及播报租约、设备心跳和 USB、账号及房间授权。条件无法确认时，隐藏当前任务和租约持有设备编号。待发记录、租约截止、历史回执和告警仍可用于排查。

「评论源故障」按最近 15 分钟的已知事件计数。`alerts` 中的 `source_faults` 返回总次数 `count`、涉及场次数 `scene_count` 以及最多 5 条按最近故障时间排序的 `scenes`。每条含当前场次状态、该场故障次数、最近故障时间 `observed_at` 和固定原因码 `last_fault_code`。已暂停和已结束的场次都可进入只读详情。

管理员打开「运行诊断」时，页面每 15 秒刷新快照，也可以手动刷新。单次读取等待最多 10 秒。失败或超时时标注上一次成功快照及其时间，并恢复刷新操作。离开页面时取消本次读取。多个请求共用同一次登录续期，续期的网络等待上限为 5 秒。已取消的请求退出等待，其余请求继续使用该次续期结果。`GET /api/v1/live/admin/operations` 在 `alert_limits` 返回用于当前页面的阈值，列表内的场次通过 `alert_codes` 标记对应告警。

| 告警 | 规则 | 计数单位 |
| --- | --- | --- |
| `reply_queue_backlog` 互动回复积压 | 进行中的场次中，同一代次尚未过期的排队、合成中和待发回复达到 4 条，或最早一条已等待至少 3 秒 | 场次 |
| `reply_latency_over_budget` 互动回复送音超时 | 最近 15 分钟内收到首个有效设备开始送音回执，从服务端接收评论到收到该回执的时间超过 6 秒 | 任务 |
| `lease_flapping` 反复租约或心跳异常 | 同一场次最近 15 分钟内累计至少 3 次来源租约过期、播报租约过期或设备心跳超时 | 场次 |

三类告警只统计使用抖音评论源的值守场次。汇总独立于当前场次列表上限，送音及租约告警的窗口可覆盖刚结束的场次。迁移 `0015_operations_time_indexes` 为任务到期时间和故障发生时间添加索引，供周期性快照查询使用。

这三类告警分别通过 `scene_count` 返回受影响场次总数，`scenes` 提供前 5 场的工作区、直播间、状态、本场告警数量与对应时间。积压按最早待发任务的创建时间排序，等待最长的场次在前。送音超时按最近的超时起播回执排序，租约异常按最近的对应事件排序。点「查看场次」打开已有的管理员单场详情，核对送音链路和运行异常。有效播报租约的持有者使用 Android 登记设备编号末 8 位 `lease_holder_code`，可与商户设备管理核对。

场次诊断把每条评论与对应的播放任务和这台设备的有效回执关联。服务端保存首次领取合成任务、音频就绪和下发的 UTC 时间。历史数据缺少的阶段保留为空。端侧完成回执用于判定 Android 送音完成，观众侧实际可听使用独立设备验证。[现场联调与验收](field-acceptance.zh-CN.md)

[OWASP 密码存储指南](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)

### 运维告警投递

独立运维进程复用管理页的三种场次告警规则。实际评论来源已配置时，没有新鲜 worker 心跳也产生全局告警 `worker_not_online`。`app.launch … run notify_operations` 默认只读统计。加 `--deliver` 后写入投递记录并使用配置的 HTTPS 地址。场次和 worker 告警仅在实际来源已配置时投递，商户续期提醒可独立启用。

迁移 `0022_ops_alerts` 新建 `ops_alert_events`。一次持续异常按告警代码和场次保留一个有效事件，全局告警的场次为空。异常恢复后的下一次扫描关闭当前事件并停止重试，随后再次出现会生成新事件。已恢复事件及其投递时间保留 7 天。每次投递先提交 30 秒领取记录，再在事务外发 HTTP 请求。领取失效后可以重新领取，迟到回执只在原领取仍有效时入库。未被接收服务接受的请求从 5 秒起退避，最长 300 秒，实际发送还受扫描周期影响。

接收服务收到 JSON `event_id`、`code`、`severity`、`session_id`、`count` 和 UTC `observed_at`。这六个字段在事件创建时保存，重试沿用原载荷和 `Idempotency-Key`。`count` 是该场形成告警时的任务或异常数，全局 worker 告警为 1，续期提醒为待续期人数。正文、主播名称和接入凭据不随事件发送。HTTP 只认 2xx 为接受，不跟随跳转。通过 `event_id` 去重的接收服务可处理已接受但应答丢失的情况。

续期事件码为 `merchant_renewals_due`，`session_id` 为空。按默认工作区计算仍有效、未停用且截至北京时间第 14 天末到期的商户，口径与总览和用户名单一致。`ZBZS_OPS_RENEWAL_REMINDER_TIME` 按北京时间 `HH:MM` 配置。时点已到且人数大于零时复用同一投递表，按北京时间日期最多创建一个事件。已接受后当日保留原汇总，页面另行读取实时名单人数。换日停止领取前日提醒，待续期归零时取消未被接受的后续重试。业务日期或事件状态变更复用原有数据库并发保护。

管理员接口的 `notification_delivery` 返回接收地址的配置状态 `configured`、`unconfigured` 或 `invalid`。通过独立进程日志核对投递进程运行情况。启用类别的当前事件分为 `pending`、`retrying`、`delivered`，`last_attempt_at` 和 `last_delivered_at` 也可来自留存期内已关闭的事件。`renewal_reminders` 返回 `status`（`scheduled`、`disabled` 或 `invalid`）、可空的 `time` 和实时待续期人数 `due_soon`。Web 将时间显示为北京时间，值班人员实际收到通知由接收服务的记录和现场演练验证。[运行手册](../README.md#运维告警投递)

### 故障处理

| 现象 | 首选排查维度 | 运行状态 |
| --- | --- | --- |
| 房间显示直播但没有评论 | 授权事件范围、实际平台场次、下游握手、最近评论时间与适配器错误 | 单独显示传输与采集诊断。空房间保持「无新评论」 |
| 评论已入站但无有效回复 | 工作区／场次匹配、FAQ 发布版本、策略拒绝原因、模型和 TTS 超时 | 回退到已发布话术，仍不可播放时静默或交给场控 |
| 生成完成但设备无声 | 设备连接、有效租约、任务过期、媒体下载与校验、USB 路由和回送 | 终端失联或路由异常暂停。核对后手动恢复，过期任务清空 |
| 回执完成但观众听不到 | 独立观众端、抖音采集输入、UAC 回送、混音 | 区分终端送音和观众可听。保留现场处理入口 |
| 停用或密码重置后设备离线 | 资格版本、设备令牌、最后一次播放租约的截止 | 终端按本地失效时间停声，旧任务作废 |
| 历史统计与场次详情不符 | 时间区间、工作区、按场次开始日归组、重复回执、异常场次与次数 | 用统一事实表和查询筛选重新核对，保留修正记录 |

日志通过 `request_id`、`workspace_id`、`session_id`、`task_id` 和 `device_id` 关联。记录阶段耗时、分类错误和不含正文的诊断，排除密码、密钥、短期媒体凭据、完整评论帧和模型原始输出。评论、音频及聚合事实按授权分别配置留存期。过期媒体与正在使用的资产按引用关系清理，撤权时先停止入站和出站，再依职责删除或降权。

`python -m app.retention` 默认统计将被清理的条数。音频清理要求任务终态且任务到期、文件修改时间均早于保留界限。目录和文件按专用媒体路径、文件名及文件类型核对，保护正在使用的媒体。清理评论只擦除符合留存条件的原始正文，保护关联未完成任务及待处理模型结果的评论，保留场次、决策、回执和统计口径。实操命令见[运行手册](../README.md)。

上线使用获准直播载体、自动语音用途和运营形态。画面、AI 内容标识、值守和停播能力按实际账号及场景配置。 [抖音直播治理公告](https://trust.douyin.com/article/2781758768696590?channel=safety&enter_from=channel_page) · [生成合成内容标识办法](https://www.nrta.gov.cn/art/2025/3/14/art_113_70340.html)

## 13. 开发顺序与验收矩阵

| 阶段 | 后端交付 | 可验收结果 |
| --- | --- | --- |
| D0 · 工程基础 | 依赖锁定、迁移、登录、账号与工作区、账号撤销、设置版本、模拟数据入口 | 能用新开户登录 Web／Android。禁用、到期、重置和跨工作区请求按契约拒绝。共享设置写入与冲突可复现 |
| D1 · 真实评论与场次 | 锁定评论服务，实现实际场次核对、事件去重、会话状态和拦截转人工 | 一条获准的真实文本从抖音到标准事件。断线、旧场评论和回放不会触发旧场语音 |
| D2 · Android 和播报闭环 | 实现安装、WSS、租约、任务状态、FAQ、短音频、USB 状态及回执 | 真实弹幕触发回复，设备送音和独立观众端可听分别验收。停声、插拔、前后台切换和换设备覆盖 |
| D3 · 管理统计与运营 | 首页、趋势、单场详情、故障告警、审计和清理策略 | 统计与任务／回执对齐，管理员可按用户下钻，商户只见自己的数据。按业务时区验证跨日与 7／30 天 |
| D4 · 受控自动化 | 经审核的检索改写、音频降级、多房间和远程运营 | 无证据、模型失败、源撤权和设备失联时停声或安全降级。自动化模式按许可开放 |

核心验收覆盖正常路径和竞态。两端同时修改配置时，后提交端收到版本冲突并保留草稿。一次停用同时发生评论、生成结果、设备取任务和回执时，所有后续送音都受同一账号状态和代次约束。重复开场与控制、worker 重启、任务超时重试、断线迟到回执需逐项验证。Webhook、WSS、历史与媒体不得跨工作区读取。

后端采用单元测试、PostgreSQL 迁移及事务集成测试、HTTP/WSS 契约测试和模拟时钟控制。设备与授权验收单独在获准场次完成。首轮工程目标为预合成 FAQ 从评论入站到设备首音 P95 不高于 3 秒、本机急停不高于 2 秒，观众可听时间另测并与分发延迟一起记录。性能门槛按真实运行负载和机型验收记录校准。
