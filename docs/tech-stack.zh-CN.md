# 技术选型

> 本文汇总系统各层的当前技术选型，作为快速参考。详细设计与接口见[后端详细设计](backend-design.zh-CN.md)，回复决策链路见[回复决策大模型方案](reply-workflow-design.zh-CN.md)。

## 1. 后端服务

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 语言 / 运行时 | Python 3.12 | |
| Web 框架 | FastAPI | HTTP 与 WSS 统一入口 |
| 数据校验 | Pydantic | 请求/响应 DTO |
| ORM | SQLAlchemy 2（同步） | 每个调用单元独立会话 |
| 数据库迁移 | Alembic | 版本化迁移 |
| 进程模型 | API 与业务 worker 分离 | API 负责会话/账号/设置/统计/媒体/设备通道；worker 负责评论接入、回复决策、TTS、排队 |

## 2. 数据存储

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 主数据库 | PostgreSQL 17 | 生产与试点基线 |
| 本地联调 | SQLite | 单机演示、单房间联调 |
| 音频资产 | 私有媒体目录 | WAV 文件；外部经 HTTPS 短期下载凭据访问 |

## 3. 评论源

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 采集服务 | douyinLive v2.3.2 | Go 独立服务，私网运行 |
| 接入方式 | WebSocket 订阅 + HTTP 房间核对 | 每房间一条 WebSocket；HTTP 每 30 秒复核平台场次 |

## 4. 决策与模型

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 决策编排 | 阿里云百炼大模型 | 候选选择：LLM 单步严格 JSON（不自主生成） |
| 兼容模型 | DeepSeek JSON 模式 | 过渡兼容路径，大模型为当前主选型 |
| 检索 | PostgreSQL 关键词 / 同义词召回 | FAQ 精确匹配 + 商品资料召回，模型不改写 |

## 5. 语音合成

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 供应商 | MiniMax / 阿里云 CosyVoice / Qwen-Audio-TTS | 管理员全局录入，商户选默认 |
| 模型 | MiniMax `speech-2.8-turbo` / CosyVoice `cosyvoice-v3-plus` / Qwen `qwen-audio-3.1-tts-flash` | |
| 情绪控制 | 话术 `emotion` 白名单 → Qwen-Audio-TTS `instruction` + `[emotion]` 标签；情绪进入音频缓存指纹 | 直播主播风格与逐句情绪，弹幕回复保持自然交流 |
| 输出 | WAV 24kHz / 16bit / 单声道 | 超 12 秒整条拒绝 |
| 限流 | Qwen `qwen-audio-3.1-tts-flash` = 180 QPM | 讲解预合成 + 缓存，弹幕实时合成远低于上限 |

## 6. Web 前端

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 主应用 | Vue 3 + TypeScript + Vite | `web-vue/` 独立 SaaS 控制台，使用 Element Plus 与 Lucide 图标 |
| 兼容入口 | 原生 ES modules + CSS 设计系统 | `web/` 保留为无需构建的本机回退后台与旧版兼容入口 |
| 路由 | Vue Router history | 管理员和商户登录后按角色守卫路由 |
| 认证 | JWT（Bearer 请求头） | access token 保存在会话内存/会话存储，401 自动刷新 |
| 实时更新 | Fetch streaming SSE | `/api/v1/live/events` 只通知主题，页面仍通过 REST 读取完整数据 |

## 7. Android 助播端

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 语言 / UI | Kotlin + Jetpack Compose | |
| 音频输出 | AudioTrack + AudioManager | UAC 扬声器播放、路由核对 |
| 音频回录 | AudioRecord | USB 麦克风回送验证 |
| 后台送音 | 媒体播放前台服务 | 前台服务持有单路音轨 |
| 通道 | 设备 WSS + HTTPS 音频下载 | 心跳、租约、任务、回执 |

## 8. 部署与运维

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 网关 | Caddy | 同域 HTTPS / WSS 反向代理 |
| 容器 | Docker（douyinLive） | 固定镜像摘要 |
| 启动器 | `app.launch` | 统一管理迁移、API、worker、运维工具 |
| 备份 | PostgreSQL 归档 + 私有 WAV | 停写窗口备份与恢复 |

## 9. USB 硬件协议

| 层 | 选型 | 说明 |
| --- | --- | --- |
| 音频 | UAC 扬声器 / 麦克风 | 双向音频 |
| 控制 | CDC 串口 | 帧 = 1 字节类型 + 4 字节小端长度 + 裸 PCM（基线 48kHz / 16bit / 双声道，以固件描述符为准） |

## 选型要点（为什么这样选）

1. **PostgreSQL 而非仅 SQLite**：多商户、多房间、并发 worker、事务行锁与可靠回执都需要 PostgreSQL；SQLite 只用于本地演示。
2. **百炼大模型而非智能体**：回复是「从已审候选里选一个」的选择题，不是开放式生成；大模型确定性、可校验、可追溯，符合合规与低时延要求。
3. **知识库主存自建 PostgreSQL**：已审 + 不可变版本 + 到期 + 多商户隔离 + 可追溯，只有自建库能给到；百炼只承担决策薄层。
4. **TTS 可配置三供应商**：MiniMax、CosyVoice 与 Qwen-Audio-TTS 由管理员全局录入、商户选默认，合成凭据留在服务端，音频按指纹缓存；Qwen-Audio-TTS 额外支持 `instruction` 主播风格与情绪标签。
5. **Vue 控制台与兼容入口并存**：独立 SaaS 后台使用 Vue 组件和类型检查，旧版原生 ES module 入口保留为本地回退和对照验证。
6. **私有媒体目录**：音频是敏感资产，走私有目录 + 短期 HTTPS 凭据，设备鉴权下载。
