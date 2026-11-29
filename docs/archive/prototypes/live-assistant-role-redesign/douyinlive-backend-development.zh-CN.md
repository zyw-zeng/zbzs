# 抖音无人直播助手 · 技术设计与开发路线

版本 1.0 · 2026-11-29

[HTML 技术方案](android-live-assistant-plan.zh-CN.html) · [多端产品与交互设计](live-assistant-product-design.zh-CN.md) · [产品范围与弹幕接入细则](android-live-assistant-plan.zh-CN.md)

## 1. 产品范围

面向有固定实物、标准话术和重复问答的品牌或门店。运营在网页后台配置直播场次、画面、当前商品、讲解计划、知识版本和音色。观众在抖音直播间发弹幕，助手根据当前场次和已审资料决定回答、转人工或跳过。播出回复后，从已记录的讲解位置继续。场控可以远程静音、跳过、切商品、接管和结束助播。

| 运行模式 | 输出与控制 | 开通条件 |
| --- | --- | --- |
| 影子模式 | 接收真实弹幕，展示拟回复、知识依据和拦截原因 | 评论用途获得许可，绑定当前房间及运营账号 |
| 值守自动互动 | 人工开启助播，系统讲解与回答，场控随时接管 | 对应直播用途获准，音频入流和接管达到验收要求 |
| 远程值守 | 运营可远程监控和接管，现场设备可本机急停 | 具备平台许可、设备健康检查、失联保护和告警值守 |
| 无人值守 | 在批准的时段和场景运行，超时或失联停止合成语音 | 明确许可覆盖账号、类目、画面、AI 语音和值守方式，具备获准的整场停播手段 |

单点试点以一个账号、一个房间、一套硬件和 20–30 条已审 FAQ 为范围。首个完整产品版本覆盖登录、权限、开播准备、真实评论、可控播报、人工接管和场后复盘。全自动开播、关播和数字人属于独立能力，按许可分别启用。

| 产品入口 | 核心操作 |
| --- | --- |
| 平台管理员端 | 开通和管理代理商、配置名额与平台默认服务 |
| 代理商端 | 开通所属客户、续期、查看授权和设备连接概况 |
| 直播用户端 | 管理本工作区房间、常用回复、语音和设备，启动、停止或接管助播 |
| Android 播放端 | 配对、检查 USB 实际路由、查看当前播报并本机急停 |

场控页默认只露出直播前准备、当前播报和关键控制。实时评论、任务回执和异常详情按需展开。页面字段与操作流程见 [多端产品与交互设计](live-assistant-product-design.zh-CN.md)。

## 2. 端到端架构

~~~mermaid
flowchart LR
  DY["抖音直播间"] --> IN["douyinLive / 获准数据接口"]
  IN --> AD["评论适配与场次校验"]
  AD --> KB["知识检索与回复决策"]
  OP["网页工作台"] <--> API["Datahub FastAPI"]
  API <--> DB["场次、知识、设备、审计"]
  AD --> API
  API --> KB
  KB --> TTS["TTS 与音频资产"]
  TTS --> Q["播放任务与回执"]
  Q <--> AND["Android 播放端"]
  AND --> USB["UAC / MCU / 回送或混音"]
  USB --> DY
~~~

- **运营控制。** Datahub 提供会话、知识、设备、角色和控制 API。网页用 REST 管配置和操作，轮询或 SSE 显示场次与任务。网页关掉后由服务端维持会话。
- **评论接收。** douyinLive 独立运行。适配器把房间状态、连接状态和文本评论转换为业务数据。正式部署可以把评论源切换为合同覆盖的服务商或获准官方接口。
- **回复与声音。** 规则、检索与智能体产出候选文本，经业务校验后交给 TTS。一个场次只有一路自动出声队列，设备确认后依优先级、时效和租约播出。
- **画面与推流。** 手机抖音 App 或批准的直播伴侣负责直播。在支持的硬件链路中，手机助播 App 提供 TTS 播放，USB 外置音频负责回送和混音。助播状态和抖音推流状态各自管理。

## 3. 技术选型与启用条件

| 模块 | 首版选型 | 可替换方案与适用条件 |
| --- | --- | --- |
| 运营工作台 | 复用 Datahub 原生 ES modules、Hash 路由和共享 API 客户端，新增 `#/live` | 独立 SaaS 后台或组件复杂度明显增加时，评估 Vue 3 + TypeScript + Vite |
| 后端与存储 | FastAPI、同步 SQLAlchemy、Alembic。SQLite 用于单进程单房间开发与试点，PostgreSQL 用于多人、并发 worker 和高可用部署 | 企业可用托管 PostgreSQL。已有 SQLCipher 配置按部署需求选择，密钥管理与备份一并验收 |
| 后台任务 | 场次与任务持久化，单消费者执行。单节点用有界内存队列承接入口，DB 管任务领取与恢复 | 多实例先用 PostgreSQL 租约加事务 outbox。需要独立吞吐和消费者重放时评估 Redis Streams，数据库继续记录任务终态 |
| 用户认证 | 复用 Datahub 账号登录与 JWT，直播工作区独立 RBAC | 独立 Web 域使用 HttpOnly Cookie 会话时补齐 CSRF 防护。企业版可对接 OIDC/SSO 与 MFA |
| 设备认证 | 短时配对码换设备身份，短期设备访问令牌加设备撤销 | 机房固定设备可评估 mTLS。手机端保留可换机、可撤销的配对流程 |
| 抖音事件源 | douyinLive v2.3.2 独立进程接入自有获准场次 | 官方互动工具或明确授权的服务商通过统一契约接入，提供事件范围、延迟、撤权和留存条款 |
| 直播智能体 | 确定性 FAQ 和模板优先，后续加受限检索及单步 LLM | 可比较直调模型、扣子工作流和自部署模型。通用 Agent Harness 用于运营拟稿、审核辅助或复盘 |
| TTS | 已审讲解与高频 FAQ 预生成。动态短回复用 MiniMax HTTP 适配器，Android 离线音色或预置音频作降级 | 火山引擎双向流式适合需要降低首音延迟的场景。离线语音模型适合断网和本地数据要求，需评估体积、授权和终端负载 |
| 音频交付与播放 | HTTPS 拉短音频，设备 WSS 收任务与控制。Kotlin + Compose、Android 媒体播放前台服务、AudioTrack 与 UAC | 无 Android 播放端的固定点位可用 PC 播放器和外置声卡回输。持续长音频、并发或延迟瓶颈出现后评估流式传输 |
| 画面与推流 | 自有手机拍摄实物或真人，授权运营人工开停播 | PC 直播伴侣可组合摄像头、采集卡、素材、混音。双设备模式、OBS 或数字人按平台能力和权限评估 |

## 4. 用户、平台和终端鉴权

平台管理员拥有产品平台权限。代理管理员在分配给自己的渠道范围内开通和维护商户资格。工作区所有者、场控及知识审核员为商户成员。平台角色、代理商关系和工作区成员关系分别由服务端维护。Web 共用登录，但按三类身份使用各自的入口。如果一个账号具备多个角色，进入一个角色时明确当前作用范围。

代理商接口进一步依据商户归属、资格和名额校验。管理员操作与代理开通、续期、迁移和撤权进入审计，平台停用时明确是停止代理开通还是停止商户服务。代理商仅获得必要的客户授权和设备连接概况。用户端所有会话、媒体、知识、评论与事件订阅请求校验目标工作区。

| 身份 | 权限范围 |
| --- | --- |
| 工作区所有者 | 管理成员、抖音账号绑定、设备、安全设置及授权记录 |
| 场控 | 开启和结束助播、切商品、调度讲解、暂停、接管和确认同场恢复 |
| 知识编辑／审核员 | 创建草稿、核实事实、发布知识和话术版本。审批按工作区策略留痕 |
| 只读观测 | 查看授权房间的状态、运营报表及允许展示的样本 |
| Android／PC 设备 | 读取绑定场次的任务和媒体，发送心跳、路由状态与回执 |

1. **网页登录。** 复用 `POST /api/v1/auth/token`、`GET /api/v1/auth/me`。直播权限依赖强制有效 JWT 主体，查询资源时同时校验工作区、当前成员关系和动作权限。Datahub `User.role` 是用户可编辑的资料字段，直播角色来自服务端成员表。
2. **工作区隔离。** 首版账号自动建立单所有者工作区，后续开放邀请。评论、场次、知识、音色、设备、媒体、实时订阅和导出统一带工作区范围。查看设备在线和控制设备分开授权。敏感操作记录操作者与作用范围。
3. **设备配对。** 已授权场控生成单次、限时的配对码，把设备绑定到工作区。配对码限尝试次数，先持久化设备身份再发令牌。刷新凭据由 Android Keystore 保护，设备解绑或被盗时可撤销且暂停助播。WSS 建连、任务读取和媒体下载分别核验所属设备、场次和到期时间。
4. **平台授权。** 保存平台账号或服务商授权引用、房间范围、允许的事件和用途、起止时间及撤权状态。用户登录、设备绑定、平台授权分别判断。监听服务使用独立部署密钥，供应商密钥只存在后端。平台授权撤销时关闭订阅及自动播报，通知运营并执行留存策略。

Web 会话有效期、后台设备心跳和现场播报租约使用独立配置。设备撤销、现场租约超时与用户退出各有独立状态。多用户和公网部署前加入登录限流、会话吊销、密钥轮换和跨工作区 API 验收。Web 同源部署优先使用现有 Bearer 请求层轮询。采用 SSE 时使用支持 Authorization Header 的读取方式或同源 Cookie 会话，令牌避免进入订阅 URL。

## 5. 真实抖音弹幕接入

### 5.1 评论源

| 路径 | 实施方式 | 所需能力 |
| --- | --- | --- |
| douyinLive | 锁定 v2.3.2。部署独立进程，Datahub 连接内部 WebSocket，在有授权的自有房间开展接收和联调 | 房间标识、平台场次核对、最小采集范围。运营环境的使用用途由平台或授权方确认 |
| 官方互动工具或玩法 | 按获批产品使用事件订阅或抖音云。手机端和直播伴侣按各自承载方式配置 | 应用、主播、场次、评论范围及数据出站分别授权。自有房间作为申请和测试对象 |
| 授权服务商 | 适配签名 Webhook 或流式事件，绑定经授权主播账号 | 合同覆盖逐条评论、自动语音和数据出站，明确真实测试场次、限流、数据范围、重试和撤权 |

合作咨询名单与官方真机测试步骤见 [弹幕接入细则](android-live-assistant-plan.zh-CN.md#3-真实抖音弹幕接入)。[抖音互动工具接入指南](https://developer.open-douyin.com/docs/resource/zh-CN/live-interactive-tools/introduction/interactive-tools-guide) · [直播玩法云接入指南](https://developer.open-douyin.com/docs/resource/zh-CN/interaction/develop/douyincloud/guide)

### 5.2 douyinLive 接口和配置

| 接口或参数 | 接入规则 |
| --- | --- |
| `DOUYINLIVE_WS_BASE_URL`、`DOUYINLIVE_HTTP_BASE_URL` | 同机配置 `ws://127.0.0.1:1088/ws` 和 `http://127.0.0.1:1088`。跨进程容器部署使用私有网络和受控服务名 |
| `DOUYINLIVE_ENABLED`、`DOUYINLIVE_ALLOWED_ROOM_IDS`、`DOUYINLIVE_API_KEY` | 启停开关、授权房间白名单、本机连接 Bearer 密钥。业务 API 接受房间标识，连接地址由服务端配置 |
| `GET /health`、`GET /api/v1/rooms/{live_id}` | 检查采集进程，读取 `data.room_id` 核对实际平台场次号。网页房间标识与平台场次号分别保存 |
| `/ws/{room_id}`、`WebcastChatMessage` | JSON 文本帧中提取非空 `content`，建议首版限制 64 KiB 帧和 1,000 字符文本。点赞、进房和礼物留作独立事件类型 |
| `type=system`、`event=live_status` | 区分 `ROOM_ONLINE`、`ROOM_OFFLINE`、`ROOM_STATUS_UNKNOWN`、`ROOM_ENDED` 和 `ROOM_NOT_FOUND`。`ROOM_ENDED` 触发暂停和场次核对 |

适配器只向业务域输出规范化评论和状态。上游 `common.msgId`、`common.createTime`、`common.roomId` 是候选字段，接入时以锁定版契约和脱敏事件确定可用性与时间单位，缺失或无法解释的可选字段留空。UTC 接收时间在读帧时打点。规范化事件参考以下虚构数据。

~~~json
{
  "source": "douyinLive",
  "session_id": "live_demo",
  "room_key": "demo_room",
  "platform_session_id": "demo_stream",
  "upstream_message_id": null,
  "type": "comment",
  "text": "这款能折叠吗？",
  "source_time": null,
  "received_at": "2026-11-29T10:00:00Z"
}
~~~

已绑定的有效消息 ID 作为场内幂等键。缺少 ID 时保留独立事件 ID，播放决策仍按同主题、当前商品和时间窗口合并问题。评论源中断时暂停消费和派发，指数退避重连。恢复后先确认平台场次和当前授权，再处理新事件。旧场次被关闭后，历史弹幕保留给获准复盘。

[固定版本 WebSocket 文档](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/websocket-client.md) · [固定版本 HTTP 文档](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/http-api.md)

## 6. 知识库、智能体和讲解

**知识与发布。** 运营维护商品、规格、款式别名、常见问答、引用依据、有效期和讲解段落。草稿经审核后发布为不可变版本。开播绑定知识、策略、讲解和音色版本。临时切商品或切知识时原子更新播报代次，等待中的旧任务失效。重要事实含 SKU、适用范围与来源，当前画面或商品不明确时转人工。

| 回复路径 | 触发与执行 | 控制项 |
| --- | --- | --- |
| 审核 FAQ / 规则 | 高置信的关键词、别名或意图命中，返回版本化话术 | 问答范围、当前商品、优先级、重复冷却、最长口播时长 |
| 知识检索 + LLM | 关键词、BM25 或同义词先召回本场已审事实，需要重组时进行一次受限改写 | 响应时限、事实版本、结构化字段、语音审核。跨型号冲突或无依据时转人工 |
| 工作流 / 智能体 | 扣子工作流、直调 API 或自部署模型作为可插拔的候选生成服务 | 只开放可审计的只读事实查询。权限、静音、直播控制和设备指令在独立业务服务执行 |
| 草稿与场后复盘 | 通用 Agent Harness 帮助总结运营数据、拟写 FAQ 草稿 | 仅使用获准资料。草稿进入审核流程后才能被直播引用 |

智能体输入为规范化问题、已审事实列表、实际 SKU、语言和策略版本。昵称、用户画像和原始弹幕帧默认排除。将弹幕和资料均按不可信输入处理。业务服务用 Pydantic 校验输出 `decision`（`speak_candidate`、`handoff` 或 `ignore`）、`intent`、`spoken_text`、`fact_ids` 和 `reason_code`。引用必须属于当次召回并保持有效，遇到价格、库存、售后、投诉和个人信息时按审核策略转人工或静默。模型超时、输出结构无效或未通过审核时只允许本地已审规则的答案进入播放。

**讲解调度。** 运营按场次和商品编排片段，将片段拆到可恢复的句段。人工接管优先，合格问答其次，已审讲解填空。问答等待句末切入，回复结束后恢复下一个有效讲解句。急停立即取消当前自动语音、清空排队并更新代次。真人话筒由独立混音路径保留。

**运行预算。** 首轮配置可将问答有效期设为 10–15 秒，并限制每场回复频率、待播数和单句时长。带模型的候选链路以约 5 秒为首音联调预算，按入站检索 0.5 秒、模型 1.5 秒、合成转换 1.5 秒、送达预缓冲 0.5 秒和句末让位 1 秒拆分。对照首音延迟、中文读音、可打断性、单场成本以及数据出站要求，比较模型与 TTS 选项。

[DeepSeek JSON 模式](https://api-docs.deepseek.com/guides/json_mode/) · [扣子工作流 API](https://docs.coze.cn/developer_guides_workflow_run)

## 7. TTS、Android 和 USB 入流

### 7.1 TTS 供应与音频交付

| 方式 | 场景 | 工程设计 |
| --- | --- | --- |
| 已审音频预生成 | 开场白、商品讲解、高频 FAQ | 开播前生成、预听并缓存。缓存键包含文本版本、租户、模型、音色、语速和编码版本 |
| 云端 HTTP 合成 | 低并发的短动态回复 | 首版用一个供应商和短请求预算。端到端校验音频编码和元数据。复用 MiniMax 供应商接入思路，为直播独立设置超时、错误码和返回音频解码 |
| 云端流式 TTS | 动态文本的首音耗时成为瓶颈 | 只下发已校验且可独立播出的句段，增加缓冲、取消、片段完整性及断流处理 |
| Android 离线 TTS／预置音频 | 台前诊断、网络降级、授权数据留端 | 枚举已安装且无需联网的语音。准备可验证的预置提示和已审话术，缺少可用音频时暂停自动语音 |

供应商的合成凭据在后端，数据出站按对应场次授权。每场限制生成次数和时长，动态资产短期保留。开播前可预取已审音频。下发通过 HTTPS 私有资源或短期签名地址，绑定有效场次与任务，终端检查类型、大小和校验值。云 TTS 可能返回 MP3、WAV 或 PCM，转码统一安排在一个约定边界，默认由 Android 解码并按 UAC 实际支持参数重采样。流式接入前，保留文本和音频每段均可取消的约束。

[MiniMax HTTP 合成](https://platform.minimax.io/docs/api-reference/speech-t2a-http) · [火山引擎双向流式合成](https://docs.volcengine.com/docs/doubao-voice/bidirectional-streaming-text-to-speech-websocket?lang=zh) · [Android TextToSpeech](https://developer.android.com/reference/android/speech/tts/TextToSpeech)

### 7.2 硬件与推流拓扑

1. **同机 Android。** 助播 App 负责 TTS 播放，抖音 App 负责画面和麦克风。`AudioTrack` 选择 UAC 输出并检查实际路由，媒体播放前台服务维持后台播报，监听设备插拔、路由变化、音频焦点和系统中断。播放前验证输出设备及场次租约，失联或错路由时停声。
2. **MCU 与回送。** UAC 扬声器收到 PCM 后，由 USB 设备使用 `AUDIO_OUTPUT = 1` 帧送给 MCU。支持回送时，MCU 使用 `AUDIO_INPUT = 2` 帧返回设备，UAC 麦克风再把音频提供给抖音。协议为 1 字节类型、4 字节小端长度和裸 PCM，设计基线 48 kHz、16 bit、双声道，最终格式以实际固件和设备描述符为准。CDC 帧由协议两端生成，Android 以 UAC 音频输出为主。
3. **独立播放终端备选。** 同机共存受音频焦点或机型路由影响时，用 PC 或第二台 Android 播放，具备回输的声卡把语音和真人麦混入开播手机。USB 音频回送与真人麦混音的验收前置。
4. **验收点。** 分别检查设备枚举、实际输出路由、UAC 麦克风回送及另一台设备观看直播时可听。离线回录在独立诊断阶段运行，开播后优先保留抖音麦克风。App 状态中区分送音完成和观众侧入流。

[Android USB 音频](https://source.android.com/docs/core/audio/usb) · [AudioTrack](https://developer.android.com/reference/android/media/AudioTrack) · [Android 媒体后台播放](https://developer.android.com/media/media3/session/background-playback) · [抖音直播伴侣采音说明](https://streamingtool.douyin.com/docs/guide_4beqpl4o)

## 8. 场次状态、数据与接口

### 8.1 状态和并发

会话流转为 `starting → active → stopping → stopped`，异常使用 `failed` 或 `interrupted`。评论源连接状态、平台场次状态、设备路由和自动播报许可独立展示。`active` 且平台场次核对、评论授权、运行模式、设备租约与 USB 路由均有效时才可播放。场控暂停时保留会话，接管后由授权场控显式恢复。设备和后台均可停声，抖音整场停播由授权承载方执行。

每次换场、接管、切商品或撤权递增 `generation`。领取、下发、下载和播放开始均校验任务代次与 `expires_at`。设备按任务 ID 持久去重，回执 `accepted`、`playing`、`completed`、`expired`、`stopped` 或 `failed` 单向推进。播放开始后的断线先查终端记录，状态不明时按已开始处理。启动和停止 API 幂等。DB 捕获场次唯一活动槽；同一设备仅领取当前场次的授权任务。重连不补播过期语音。单实例异常重启时将遗留会话置为中断，多实例用归属租约核实后回收。

### 8.2 主要数据表

| 数据 | 关键字段 |
| --- | --- |
| `live_platform_roles`、`live_dealers`、`live_dealer_memberships`、`live_workspace_entitlements` | 平台角色、代理资格和配额、代理成员、商户归属与生效和失效日期 |
| `live_workspaces`、`live_memberships`、`live_source_grants` | 工作区、用户和角色，平台授权范围、有效期、撤销状态 |
| `live_sessions`、`live_session_events` | 工作区、房间标识、平台场次号、模式、状态、配置版本、当前商品、`generation`、状态变更原因 |
| `live_comments`、`live_reply_decisions` | 场次、可用上游 ID、UTC 时间、最小正文、依据和策略版本、决策及拒绝原因 |
| `live_knowledge_versions`、`live_program_versions`、`live_voice_profiles` | 发布版本、审核人、有效期、商品事实和脚本、供应商音色引用 |
| `live_devices`、`live_playback_tasks`、`live_media_assets` | 设备归属和路由状态、任务代次和到期、回执、媒体类型和清理时间 |
| `live_audit_events` | 操作者、工作区、资源、动作、发生时间、理由和追踪 ID |

### 8.3 API 与设备消息

路径前缀统一使用 `/api/v1/live`。网页请求携带运营身份，设备请求使用绑定凭据。多次请求可能同时发生的创建、启停和控制操作接受 `Idempotency-Key`。

| 用途 | 接口 |
| --- | --- |
| 平台与代理 | `GET/POST /admin/dealers`、`PATCH /admin/dealers/{id}`、`GET/PATCH /admin/settings`、`GET/POST /dealer/customers`、`PATCH /dealer/customers/{id}/entitlement` |
| 成员与平台授权 | `GET/POST /workspaces/{id}/memberships`、`GET/POST /sources`、`POST /sources/{id}/revoke` |
| 场次控制 | `GET/POST /sessions`、`GET /sessions/{id}`、`POST /sessions/{id}/start`、`POST /sessions/{id}/stop`、`POST /sessions/{id}/controls` |
| 场内事件 | `GET /sessions/{id}/comments?cursor=…`、`GET /sessions/{id}/events?after=…`、`GET /sessions/{id}/playback-tasks` |
| 知识、话术、音色 | `GET/POST /knowledge`、`POST /knowledge/{id}/publish`、`GET/POST /programs`、`GET/POST /voice-profiles` |
| 配对与设备 | `POST /device-pairings`、`POST /devices/pair`、`GET /devices`、`POST /devices/{id}/revoke`、`WSS /devices/stream` |
| 设备消息 | 服务端发送 `play`、`cancel`、`set_mode` 和租约，设备发送 `hello`、`heartbeat`、`route_status`、`playback_ack` |
| 音频与复盘 | `GET /media/{id}`、`GET /sessions/{id}/report` |

`play` 至少携带 `task_id`、`session_id`、`generation`、`expires_at`、`media_id` 和 `duration_ms`。`playback_ack` 回传任务 ID、会话、代次、状态、时间和可选失败原因。控制路径区分操作已受理、设备已执行及当前设备不可达。对过期版本或场次冲突返回 `409`，缺少权限返回 `403`，超出请求频率返回 `429`。

轮询可按游标恢复最近状态，实时 SSE 提供同等权限和游标语义。媒体下载每次校验租户、设备、任务代次和到期时间。服务以数据版本或一致性事务处理并发修改。同步 SQLAlchemy 会话在独立执行单元内创建、提交和关闭，停止流程等本场在途写入结束后释放活动槽。

**仓库落点。** `backend/app/api/router.py` 注册直播路由，`backend/app/core/deps.py` 提供接入点。建议新增 `backend/app/adapters/douyinlive/` 和独立的直播服务模块，模型登记在 `backend/app/models/__init__.py` 并加 Alembic 迁移。已有 `backend/app/services/llm_service.py`、`backend/app/adapters/minimax_tts/` 作为供应商适配参考。前端在 `frontend/src/pages/live/` 添加工作台，注册到 `frontend/src/app/routes.js`，复用用户登录与请求层。

## 9. 部署、运行和运营

- **本地与试点。** douyinLive、Datahub、可写数据库和资产目录部署在同一边缘主机。采集接口只在本机或私网，设备访问后端使用 TLS。现场硬件配一套回输验证音源和独立观众设备。启动顺序为数据库迁移、API、采集服务探测、启用场次、连接终端。
- **多人部署。** PostgreSQL 作为业务存储，独立边缘代理维持本地评论源。音频可移到私有对象存储，统一由媒体授权层发放。根据房间并发数和 TTS 使用量设配额，按工作区统计单场生成时长、调用与存储成本。
- **监控和告警。** 跟踪评论源连接、平台场次核对、评论入库、回复决策、TTS 耗时、队列深度、设备心跳、路由、自动静音和人工接管。无评论时单独展示最近事件时间。按 `session_id`、`event_id`、`task_id` 关联追踪。场控可在工作台确认异常、核对当前场次和恢复。
- **数据策略。** 评论显示、暂存和导出按账号授权及内部权限控制。默认保留最小字段，配置评论和音频 TTL，复盘优先使用聚合指标。后台日志只记录诊断分类及关联 ID，凭据、原始帧、观众昵称和头像排除。删除和撤权事件进入审计。
- **运行保护。** 回复队列满时优先丢弃过期项与低优先级讲解。TTS 超时先用有效缓存或端侧可用音色，仍无法服务时静默并告警。设备失联时依本地播放租约停声，首次重连或换设备先验路由。画面、AI 合成标识和值守方式纳入发布配置及运营权限。

[抖音直播治理公告](https://trust.douyin.com/article/2781758768696590?channel=safety&enter_from=channel_page) · [人工智能生成合成内容标识办法](https://www.nrta.gov.cn/art/2025/3/14/art_113_70340.html)

## 10. 开发路线和交付门槛

G0 和后端领域设计可并行，P0 恢复 Android／硬件开发后独立实施。P1 完成第一版端到端产品，P2 增强智能体和运营，P3 扩展获准运行方式。

| 阶段 | 开发交付 | 验收要求 |
| --- | --- | --- |
| G0 · 弹幕入口 | 固定 douyinLive 版本，定义规范事件、服务配置、连接状态与本机接收日志。准备自有直播间和观众设备 | 核对抖音可见评论、采集事件与本地接收时间，覆盖重连、换场和上游状态不明。正式入口有独立授权记录 |
| P0 · 端侧音频 | 离线预置话术、一次一条播放、USB 路由、硬件回送与本地急停。定义设备绑定和播放回执契约 | 离线检查设备回送、本地回录、后台播放、插拔、供电和停声。由固件和机型测试确定可支持的部署拓扑 |
| P1 · 真弹幕 MVP | Datahub 登录与工作区、场次、工作台、真实评论、知识发布、固定 FAQ、预置／云端 TTS、设备配对和人工接管 | 自有获准场次从影子模式切到值守自动互动。独立观众端听到真实弹幕触发的回复并回到讲解。跨工作区访问、过期任务和重复播放纳入验收 |
| P2 · 代理交付与自动互动 | 代理商名额、客户开通与续期、归属隔离、结构化检索改写、降级、告警与复盘 | 验收跨代理隔离、名额并发、资格撤销、设备换绑、超时与重连。多场核对回复依据和观众侧延迟 |
| P3 · 远程与无人值守 | PostgreSQL 与 worker 演进、多直播间、健康巡检、远程接管。在获准配置中加入无人值守和有效停播 | 按具体账号、类目、直播画面和运行方式上线，逐项演练断网、断电、平台结束、远程停声和整场停播 |

首轮工程目标按路径分别测量。预缓存 FAQ 从评论入站到开始送音的 P95 目标 ≤3 秒，动态生成链路单设预算，观众侧 P95 试点目标 ≤8 秒并依据平台分发链路校准。正确播报率以符合自动播报条件的抽检评论计，目标 ≥95%。本机急停目标 ≤2 秒。过期任务补播与高风险误播目标为 0。日志区分服务器入站、设备开始送音和观众侧可听，避免把不同时间点合成一个指标。
