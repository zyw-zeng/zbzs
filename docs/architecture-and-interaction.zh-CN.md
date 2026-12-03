# 抖音无人直播助手 · 架构图与交互流程

> 本文从产品层面梳理系统架构与关键交互流程，用于快速理解整体设计。技术实现细节以
> [后端详细设计](backend-design.zh-CN.md) 为准，产品职责与页面见
> [产品与交互设计](live-assistant-product-design.zh-CN.md)。
>
> ⚠️ 商品话术的生成与播放以
> [商品话术生成流程（统一权威设计）](narration-generation-flow.zh-CN.md) 为准。

---

## 一、系统架构图

### 1.1 分层架构总览

系统由**四类客户端 / 三类后端组件 / 两类存储 / 三组外部服务 / 一套终端硬件**构成。

```mermaid
flowchart TB
    subgraph Clients["客户端层（三类账号入口）"]
        Admin["管理员 Web<br/>平台管理员：开户·续期·停用·授权·分析"]
        Web["商户 Web<br/>直播用户：配置·统计·复盘"]
        App["Android 助播端<br/>直播用户：开播·USB·急停·停播"]
    end

    subgraph Backend["服务层（FastAPI · Python 3.12）"]
        Api["HTTP / WSS API<br/>会话·账号·设置·统计·媒体·设备通道"]
        Worker["业务 Worker<br/>评论接入·回复决策·TTS·排队"]
        Ops["运维进程<br/>app.launch 启动器 · 告警投递 · 清理 · 备份"]
    end

    subgraph Data["数据层"]
        Pg["PostgreSQL 17<br/>账号·场次·任务·租约·回执·统计"]
        Media["私有媒体资产<br/>WAV 语音（预生成 + 实时合成）"]
    end

    subgraph External["外部服务（凭据留在服务端）"]
        Source["douyinLive v2.3.2<br/>评论采集服务（私网）"]
        Bailian["阿里云百炼大模型<br/>生成式回复（可替换）"]
        TTS["MiniMax / 阿里云 CosyVoice / Qwen-Audio-TTS<br/>语音合成（可配置）"]
    end

    subgraph Field["终端与现场"]
        Usb["USB 音频设备 + MCU<br/>UAC 扬声器/麦克风 · CDC 帧"]
        Dy["抖音 App<br/>开播 / 采音（获准开播端）"]
        Viewer["观众"]
    end

    Admin --> Api
    Web --> Api
    App <-->|HTTP / WSS| Api

    Api <-->|事务 · 行锁 · 领取| Pg
    Worker <-->|FOR UPDATE SKIP LOCKED| Pg
    Ops -->|迁移 · 只读 · 清理| Pg

    Api -->|短期下载凭据| Media
    Worker -->|写入 · 指纹缓存| Media

    Dy -->|弹幕| Source
    Source -->|WebSocket 订阅| Worker
    Worker -->|生成式回复| Bailian
    Worker -->|短音频合成| TTS

    App -->|UAC 播放 / CDC| Usb
    Usb -->|UAC 麦克风回送| Dy
    Dy --> Viewer

    Api -.->|通知 · 设备命令| App
    Worker -.->|经 Pg 状态 · WSS 转发| App
```

### 1.2 服务拓扑（后端组件边界）

API 与 worker 分离运行，二者通过 PostgreSQL 作为唯一共享状态；评论服务独立部署在私网。

```mermaid
flowchart LR
    Admin["管理员 Web"] --> Api["HTTP / WSS API"]
    User["商户 Web"] --> Api
    App["Android 助播端"] <--> Api
    Api <--> Pg["PostgreSQL"]
    Pg <--> Worker["评论接入与语音 Worker"]
    DY["抖音房间"] --> Source["douyinLive 或批准入口"]
    Source --> Worker
    Worker <--> TTS["FAQ / 百炼大模型 / 可选语音供应商"]
    Worker --> Media["私有音频资产"]
    Api --> Media
    App --> Usb["USB 音频设备与 MCU"]
    Usb --> DY
```

- **API**：统一会话、账号、设置、统计、媒体和设备通信；读写前用数据库校验当前权限，变更提交事务后通知 worker 与设备。
- **业务 worker**：按场次订阅评论、写标准事件、执行回复决策与 TTS；网络请求在事务外执行，提交时复核所有权、代次与时效。
- **评论服务**：与 API/worker 隔离，仅向私网开放；异常由管理台展示，账号/设置/历史查询不受影响。
- **设备交付**：Android 经 WSS 领取音频，取消与租约撤销优先于播报任务；按心跳与有界短轮询扫描持久状态。

### 1.3 核心数据流（一条评论如何变成观众听到的语音）

```mermaid
flowchart LR
    A["获准评论入口<br/>douyinLive"] --> B["统一事件契约<br/>去重 · 新鲜性校验"]
    B --> C["知识匹配与安全审查<br/>FAQ → 商品资料 → 百炼大模型"]
    C --> D["讲解调度<br/>段间让位 · 优先级排队"]
    D --> E["TTS 合成<br/>MiniMax / CosyVoice / Qwen-Audio-TTS"]
    E --> F["播报队列<br/>任务 · 租约"]
    F --> G["Android 助播端"]
    G --> H["USB 音频设备与 MCU"]
    H --> I["UAC 麦克风回送"]
    I --> J["抖音采音"]
    J --> K["观众听到回复"]
```

USB 链路方向：

- **播出方向**：`Android → UAC 扬声器 → 设备固件 → MCU`（`AUDIO_OUTPUT = 1` 帧）。
- **回送方向**：`MCU → 设备 → UAC 麦克风 → 手机 → 抖音收音`（`AUDIO_INPUT = 2` 帧）。
- 串口帧 = 1 字节类型 + 4 字节小端长度 + 裸 PCM（基线 48 kHz / 16 bit / 双声道，以固件描述符为准）。

---

## 二、交互流程

### 2.1 最小闭环（端到端）

```
管理员创建用户 → 用户在 Web / Android 准备直播配置 → Android 运行助播 → 回执与异常进入看板
```

```mermaid
sequenceDiagram
    autonumber
    actor M as 平台管理员
    participant AW as 管理员 Web
    participant API as API
    participant PG as PostgreSQL

    M->>AW: 创建用户（账号 / 工作区 / 有效期）
    AW->>API: POST /admin/users
    API->>PG: 单事务开户（users / workspaces / 成员 / 资格 / 审计）
    API-->>AW: 一次性展示初始密码（no-store）
    AW-->>M: 交付账号与初始密码

    M->>AW: 录入房间授权（审批编号 / 有效期 / 播报与模型许可）
    AW->>API: POST /admin/users/{id}/room-grants
    API-->>AW: 授权生效，商户可看到获准房间
```

### 2.2 开播准备流程

```mermaid
sequenceDiagram
    autonumber
    actor U as 直播用户
    participant C as 商户 Web / Android
    participant API as API
    participant PG as PostgreSQL
    participant W as Worker
    participant SRC as douyinLive
    participant TTS as 语音供应商

    U->>C: 登录（账号 + 密码）
    C->>API: POST /auth/login
    API-->>C: 访问令牌（aud = web / android）

    U->>C: 添加获准房间 + 设为默认
    C->>API: POST /rooms（prefer_as_default）
    API->>PG: 校验授权窗口（账号 ∩ 房间最早截止）

    U->>C: 录入商品事实，发布后自动生成知识库与讲解话术
    C->>API: POST /products + publish
    API->>PG: 大模型生成 FAQ / 商品资料 / 讲解话术，写入不可变版本

    U->>C: 选择并试听默认音色
    C->>API: POST /voice-profiles/{id}/preview
    API->>TTS: 固定短句合成（首次计用量）
    API-->>C: 返回试听 WAV

    Note over C,API: Android 侧：登记安装实例，取得设备令牌
    C->>API: POST /app/installations
    API-->>C: 设备身份 + 短期令牌

    U->>C: Android 现场：USB 回送自检 + 检查弹幕接入
    C->>API: GET /app/rooms/{id}/start-readiness
    API->>W: 核对评论源 / worker 心跳 / 音色 / 讲解状态
    C->>API: POST /rooms/{id}/source-check（10 秒观察）
    API->>SRC: 打开短时 WebSocket，等待 ROOM_ONLINE
    SRC-->>API: 收到同场评论样本
    API-->>C: 观察结果（fresh_comment）

    U->>C: 创建场次 → 开始助播
    C->>API: POST /app/sessions → POST /sessions/{id}/controls(start)
    API->>PG: 事务内取得运行槽，签发播放租约
    API-->>C: 202（异步核对授权 / 平台场次 / 评论源 / 设备路由）
    Note over SRC: 授权人员在抖音 App 开播
```

### 2.3 实时弹幕 → 自动回复 → 观众听到（核心链路）

```mermaid
sequenceDiagram
    autonumber
    actor V as 观众
    participant DY as 抖音直播间
    participant SRC as douyinLive
    participant W as Worker
    participant PG as PostgreSQL
    participant BA as 百炼大模型
    participant TTS as 语音供应商
    participant API as API / WSS
    participant APP as Android
    participant USB as USB 设备 + MCU

    V->>DY: 发评论「这款可以折叠吗？」
    DY->>SRC: WebcastChatMessage
    SRC->>W: WebSocket 下发评论帧

    W->>PG: 同事务写 comment_events + playback_tasks（去重 / 新鲜性 / 代次）
    W->>PG: FOR UPDATE SKIP LOCKED 领取任务

    alt 命中已发布 FAQ
        W->>W: 精确匹配 → 使用已审原文
    else 规则未命中且获准模型
        W->>BA: 传候选主题，请求判定（预算 1.2s / 全程 2.5s）
        BA-->>W: 返回候选编号或空
    else 投诉 / 隐私 / 安全
        W->>PG: 写 ignore（静默）
    end

    alt 有有效缓存音频
        W->>PG: 命中缓存，直接进入派发
    else 无缓存
        W->>TTS: HTTP 短音频合成（24kHz / 16bit / 单声道）
        TTS-->>W: 返回音频 → 转存私有媒体
        W->>PG: 登记 media_assets
    end

    W->>PG: 任务进入 ready / 签发租约
    API->>APP: WSS 下发 play（task_id / lease / 期限）
    APP->>API: 下载私有音频（校验租约 + USB 就绪）
    APP->>USB: UAC 扬声器播放（写静音确认路由）
    USB->>USB: 固件转 AUDIO_OUTPUT=1 → MCU
    MCU-->>USB: AUDIO_INPUT=2 回送
    USB-->>DY: UAC 麦克风回送（抖音采音）
    DY-->>V: 观众听到语音回复

    APP->>API: playback_ack（accepted → playing → completed）
    API->>PG: 回执幂等写入（同任务/设备/ack_seq 唯一）
```

### 2.4 异常停声与远程停播流程

```mermaid
sequenceDiagram
    autonumber
    actor O as 管理员
    participant APP as Android
    participant API as API
    participant PG as PostgreSQL

    alt 本机急停 / 远程停播
        O->>APP: 点「本机急停 / 远程停播」
        APP->>APP: 立即清缓冲、停止送音
        APP->>API: POST /sessions/{id}/controls(pause | takeover)
        API->>PG: 事务内撤销租约、作废任务、generation+1
        API-->>APP: 确认（同代次）
    else 设备掉线 / USB 拔出 / 授权失效
        APP->>API: route_status(usb_ready=false) / 心跳中断
        API->>PG: 按租约与心跳判定，暂停场次、取消任务
        API->>APP: cancel / sync（零剩余租期）
        APP->>APP: 本机停声（按本地单调时钟截止）
    end

    Note over O,PG: 恢复前：核对原房间 / 模式 / 设备状态
    O->>APP: 点「恢复助播」（复用开播检查）
    APP->>API: POST /sessions/{id}/controls(resume, expected_generation)
    API->>PG: 重新核对平台场次 / 授权 / 设备 / 回送验证
    API-->>APP: 新代次租约，恢复送音
```

### 2.5 复盘与补充问答（漏答复盘）

```mermaid
flowchart LR
    A["商户打开数据统计<br/>→ 单场明细 → 漏答复盘"] --> B["回看未命中 / 模型未选中的评论"]
    B --> C["填写去除个人信息的标准问题与已核实答复"]
    C --> D["保存为草稿（原房间）"]
    D --> E["Web / Android 继续编辑"]
    E --> F["发布 → 新收到的匹配评论使用新版本"]
```

### 2.6 日常讲解循环（线 2 · 商品知识库生成话术 + 缓存播放）

无人直播的主线是「日常讲解循环」，弹幕回复是段间插播。优先级：本机急停 > 弹幕回复 > 讲解。

```mermaid
flowchart LR
    A["商品事实<br/>商品名 / 卖点 / 事实描述"] --> B["AI 补全核实 → 用户确认知识库"]
    B --> C["大模型生成 1~50 条完整话术<br/>逐条确认（不限字数）"]
    C --> D["TTS 切段合成<br/>缓存（知识库版本 + 音色 + 文本）"]
    D --> E["随机抽一条整条话术"]
    E --> F["段间让位播放"]
    F -->|完成回执| G["轮间等待"]
    G --> E
    F -->|弹幕命中| H["插播回复"]
    H --> F
    F -->|关闭讲解 / 暂停 / 停播| I["停止"]
```

---

## 三、关键状态与权限边界（速查）

| 维度 | 说明 |
| --- | --- |
| 场次状态机 | `ready → starting → active → paused / stopping → ended / interrupted / failed`，状态变更与 `generation` 递增在同一事务 |
| 授权窗口 | 账号资格与房间授权的**最早**截止时刻；`account_valid_until` / `room_valid_until` / `effective_valid_until` + `limiting_factor` |
| 角色/受众 | 管理员 Web（`platform_admin`）、商户 Web（`merchant` + `live_web`）、Android（`merchant` + `live_android`）、设备（`live_device`） |
| 决策动作 | `speak`（自动播报）/ `fallback`（兜底话术）/ `ignore`（静默）；决策必须可追溯已审引用 |
| 排队优先级 | 本机急停 > 互动回复 > 已审讲解；单设备单路播放，同场 8 秒窗口合并重复问题 |
| 时限预算 | 互动回复自 `received_at` 起 12 秒截止；预缓存 FAQ 入站到首音 P95 ≤ 3 秒，本机急停 ≤ 2 秒 |
| 数据隔离 | 商户仅查本工作区；跨工作区返回 `404`；越权动作 `403`；管理员只看运营元数据，不回传观众标识或原始话术 |
