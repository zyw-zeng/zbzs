# 直播助手（zbzs）后端 API 接口文档

> 本文档由 `backend/app` 源码自动梳理生成，覆盖 FastAPI 应用暴露的全部 HTTP 接口与 WebSocket 通道，并为每个接口附上中文备注与字段级说明。
> 服务启动方式：`python -m app.launch serve`，默认监听 `127.0.0.1:8010`。
> 可视化版本见同目录 [API接口文档.html](API接口文档.html)。

## 目录

- [1. 概述](#1-概述)
- [2. 通用约定](#2-通用约定)
- [3. 健康检查](#3-健康检查)
- [4. 认证与账户](#4-认证与账户)
- [5. 平台管理端（Admin）](#5-平台管理端admin)
- [6. 商户端（Merchant）](#6-商户端merchant)
- [7. Android 运行态（Runtime）](#7-android-运行态runtime)
- [8. 设备通道（Device）](#8-设备通道device)
- [9. 实时事件（SSE / WebSocket）](#9-实时事件sse--websocket)
- [10. 附录](#10-附录)

---

## 1. 概述

直播助手后端是一个 **FastAPI** 应用，标题 `直播助手 API`，面向三类客户端：

| 客户端 | 受众（aud） | 说明 |
| --- | --- | --- |
| Web 管理台 / 商户后台 | `live_web` | 平台管理员与商户通过浏览器访问 |
| Android App | `live_android` | 商户在 Android 端控制直播助播 |
| Android 设备通道 | `live_device` | 安装实例通过 WebSocket 上报心跳、接收播放指令 |

所有业务接口统一挂在 `/api/v1/live` 前缀下，另有 `/healthz` 与 `/readyz` 两个运维探针接口（无前缀）。

---

## 2. 通用约定

### 2.1 Base URL 与统一前缀

- Base URL（默认）：`http://127.0.0.1:8010`
- 业务接口统一前缀：`/api/v1/live`

> 例：`POST /auth/login` 的完整地址为 `http://127.0.0.1:8010/api/v1/live/auth/login`。

### 2.2 认证与授权

所有需要登录的接口都必须携带 Bearer Token（HS256 签名的 JWT，签发方 `zbzs-live`）：

```
Authorization: Bearer <access_token>
```

- 登录后返回 `access_token`（短期，默认 900 秒）与 `refresh_token`（长期，默认 7 天）。
- access token 过期后调用 `POST /auth/refresh` 换取新令牌。
- 每个接口都会校验 token 的受众（`aud`）与角色（`role`），不匹配时返回 `401` 或 `403`。

| 角色 | 值 | 权限范围 |
| --- | --- | --- |
| 平台管理员 | `platform_admin` | 商户账户、房间授权、音色池、大模型、额度、运营与分析 |
| 商户 | `merchant` | 自身工作区的房间、配置、FAQ、商品知识、话术、报表 |

### 2.3 成功响应结构

成功时统一返回 `200`（创建类返回 `201`，部分异步操作为 `202`）：

```json
{
  "data": { "...": "业务数据" },
  "request_id": "9f2c..."
}
```

- `data`：业务数据，可能为对象、数组或 `null`。
- `request_id`：本次请求的追踪 ID（见 `X-Request-Id` 响应头）。

### 2.4 错误响应结构

出错时返回对应 HTTP 状态码，响应体：

```json
{
  "error": {
    "code": "invalid_credentials",
    "message": "账号或密码不正确",
    "details": {}
  },
  "request_id": "9f2c..."
}
```

- `code`：稳定的机器可读错误码（用于客户端分支判断）。
- `message`：面向用户的中文说明。
- `details`：可选补充信息（如冲突时的当前版本、重试等待秒数等）。

### 2.5 幂等性（Idempotency-Key）

会改变状态的 `POST` 接口大多支持幂等键，通过请求头传入：

```
Idempotency-Key: <1-128 位字符串>
```

- 同一 `actor + operation + key` 的重复请求不会重复执行副作用，而是返回首次结果。
- 若相同 key 携带了不同请求体，会返回 `409 idempotency_conflict`。

### 2.6 乐观并发控制（ETag / If-Match）

部分资源（账户设置、FAQ、商品知识、话术、房间授权、音色、额度）支持版本化更新：

- 读取接口在响应头返回 `ETag: "<版本标识>"`。
- 更新接口要求请求头携带 `If-Match: <etag>`；缺失时返回 `428 if_match_required`，版本不符返回对应 `*_version_conflict`（通常 `412`）。

### 2.7 分页约定

列表接口使用 `limit` + `cursor`（游标分页）：

- 响应体包含 `items` 数组与 `next_cursor`。
- `next_cursor` 为 `null` 表示没有更多数据；不为空时将其作为下次请求的 `cursor` 传入。
- 游标为不透明字符串（部分报表游标为签名 JWT），不适用于不同筛选条件。

---

## 3. 健康检查

### `GET /healthz`

进程存活探针，无需认证。

- 响应：`{"data": {"status": "ok"}, "request_id": "..."}`
- **备注**：用于负载均衡 / 容器编排的存活检测（liveness），只要进程在运行就返回 200，不检查数据库等依赖。

### `GET /readyz`

就绪探针，检查数据库迁移是否完成。

- 响应：`{"data": {"status": "ready"}, "request_id": "..."}`
- 响应头：`X-ZBZS-Launch-ID`（本次启动标识，仅当环境变量 `ZBZS_LAUNCH_API_ID` 存在时）
- 失败：`503`，`schema_not_ready` 或 `database_not_ready`
- **备注**：用于就绪检测（readiness），会实际连接数据库并校验 schema 版本，未就绪返回 503。

---

## 4. 认证与账户

> 以下接口前缀均为 `/api/v1/live`。登录与刷新接口无需认证。

### `POST /auth/login`

登录，获取访问令牌与刷新令牌。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `username` | string | 是 | 账号，1–128 字符 |
| `password` | string | 是 | 密码，1–300 字符 |
| `client` | string | 是 | `web` 或 `android` |

**响应 `data`**：`{ access_token, refresh_token, expires_in, user }`

**错误**：`401 invalid_credentials`；`403 permission_denied`；`403 account_unavailable`

**备注**：账号名会做 NFKC 规范化并转小写。Android 端仅允许商户（merchant）登录；商户账号若已停用或过期会返回 403。返回的 access_token 短期有效（默认 900 秒），refresh_token 长期有效（默认 7 天）。

### `POST /auth/refresh`

用刷新令牌换取新访问令牌。

**请求体**：`{"refresh_token": "<20-200 字符>"}`

**响应 `data`**：同登录，返回新的 `access_token`、`refresh_token`、`expires_in`、`user`。

**错误**：`401 invalid_refresh_token`

**备注**：刷新令牌以 SHA-256 摘要形式存储，无法反推原文。刷新会滚动生成新的 refresh_token 并作废旧值；若会话已吊销、过期或凭据版本不符均返回 401。

### `POST /auth/change-password`

修改当前商户密码（需 `merchant` 角色）。修改成功后会使该用户所有会话失效。

**请求体**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `current_password` | string | 是 | 当前密码 |
| `new_password` | string | 是 | 新密码，12–300 字符，须与当前不同 |

**响应**：`{"data": {"password_changed": true}, ...}`

**错误**：`422 current_password_incorrect`；`422 password_unchanged`

**备注**：校验当前密码后，重哈希新密码、递增 credential_version 并吊销该用户全部未吊销会话，同时使正在进行的直播场次失效（PASSWORD_CHANGED），防止旧设备继续工作。

### `POST /auth/logout`

退出当前登录会话（需用户会话，设备受众不可用）。

**响应**：`{"data": {"logged_out": true}, ...}`

**备注**：吊销当前 AuthSession。若为 Android 会话，还会使对应工作区的直播场次失效（android_logout）。设备受众（live_device）不可调用此接口。

### `GET /me`

获取当前登录用户信息（需用户会话）。

**响应 `data`**：`user_data` 结构，另附 `capabilities` 数组（管理员为 `admin:*`，商户为 `merchant:*`，Android 追加 `app:operate`/`app:install`）。

**备注**：返回 user_data（id、username、role、workspace_id、workspace_name、status、valid_until、created_at、last_activity_at）以及 capabilities 能力数组，前端据此控制菜单显隐。

---

## 5. 平台管理端（Admin）

> 全部要求 `platform_admin` 角色且受众为 `live_web`（`require_admin`）。
> 前缀 `/api/v1/live`。

### 5.1 商户账户管理

#### `GET /admin/users`

列出商户账户（分页）。

**查询参数**：`q`（模糊搜索）、`status`（active/expired/disabled/due_soon）、`expiry_from`/`expiry_to`、`user_id`、`limit`（默认 40）、`cursor`

**响应 `data`**：`{"items": [user_data...], "next_cursor": ...}`

**备注**：只返回 role=merchant 的账户，并关联其唯一“所有者工作区”与资格（Entitlement）。due_soon 状态表示未来 14 天内到期；该状态使用独立的游标前缀，与普通游标不可混用。

#### `POST /admin/users`

创建商户账户（幂等）。

**请求体**：`{"username": "3-64", "workspace_name": "1-100", "valid_until": "YYYY-MM-DD"}`

**响应**：`201`，`data` 为 `user_data`，另含一次性 `initial_password`。

**错误**：`409 username_taken`；`422 invalid_valid_until`；`422 invalid_username`

**备注**：在单个事务中创建用户、工作区、成员关系与资格记录，并生成一次性初始密码（仅在本次响应中返回，请提示用户保存）。开发模式开启 demo_grants 时会附带一个演示音色与演示房间授权。

#### `GET /admin/users/{user_id}`

查看单个商户账户。

**响应 `data`**：`user_data` + `qualification_version`。

**备注**：qualification_version（资格版本号）用于 PATCH 调整有效期时的乐观并发校验。

#### `GET /admin/users/{user_id}/settings`

查看商户工作区配置（响应头带 `ETag`）。

**响应 `data`**：`default_room_id`、`voice_profile_id`、`reply_model_mode`、`agent_provider`、`agent_app_id`、`agent_fallback_mode`、`revision`、`updated_at`。

**备注**：ETag 头形如 `"live-settings-{revision}"`，可用于后续一致性写入。

#### `PATCH /admin/users/{user_id}`

调整商户有效期（需 `If-Match` 语义，用 `expected_qualification_version`/`expected_workspace_id` 防并发）。

**请求体**：`{"valid_until": "YYYY-MM-DD", "expected_qualification_version": int?, "expected_workspace_id": str?}`

**响应 `data`**：`user_data` + `qualification_version`。

**错误**：`412 qualification_version_conflict`；`422 invalid_valid_until`

**备注**：缩短有效期会同步收紧会话与直播场次的租约（entitlement_shortened）；延长有效期仅作用于仍被旧资格封顶的活跃会话。未携带正确的 expected_qualification_version 会返回 412 并附当前值。

#### `POST /admin/users/{user_id}/{action}`

对账户执行动作（幂等）。`action` 取值：`disable`（停用）、`reactivate`（恢复）、`reset-password`（重置密码）。

**请求体**：`{"reason": "1-400 字符"}`

**响应 `data`**：`user_data` + `qualification_version`（`reset-password` 另含 `initial_password`）。

**备注**：所有动作都会写入审计并记录操作原因。reactivate 须先保证有效期未过（否则 409 entitlement_expired）。

#### `GET /admin/users/{user_id}/audit`

查看账户操作审计（分页）。

**响应 `data`**：`{"items": [{id, actor, action, reason, changes, created_at, request_id}], "next_cursor": ...}`

**备注**：按时间倒序返回针对该账户的审计事件，actor 为执行者用户名，changes 为结构化变更内容。

### 5.2 房间授权管理

> 前缀 `/api/v1/live/admin/users/{user_id}/room-grants`

#### `GET ""` — 列出房间授权

**查询参数**：`limit`（默认 30）、`cursor`、`room_key`

**响应 `data`**：`{"items": [grant_data], "next_cursor": ...}`；`grant_data` 含 `id`、`room_key`、`room_label`、`status`、`valid_until`、`revoked_at`、`allow_playback`、`allow_model`、`etag`。

**备注**：status 取值 active/revoked/expired；仅返回抖音（douyin）平台的授权；etag 用于编辑/撤销时的 If-Match。

#### `POST ""` — 创建房间授权（幂等）

**请求体**：`{"authorization_ref"（1-120）, "valid_until"（YYYY-MM-DD）, "room_key"（1-80）, "allow_playback"（默认 false）, "allow_model"（默认 false）}`

**响应**：`201`

**备注**：authorization_ref 通常来自抖音授权流程的回执，用于溯源。allow_playback 决定助播模式能否送音；allow_model 决定能否使用模型生成回复。

#### `PATCH /{grant_id}` — 更新房间授权（需 `If-Match`）

**请求体**：`{"authorization_ref", "valid_until", "allow_playback", "allow_model", "restore_revoked"}`

**错误**：`428 if_match_required`；`412 room_grant_version_conflict`

**备注**：编辑/撤销前必须先 GET 读取 ETag 并通过 If-Match 回传。restore_revoked=true 可恢复此前被撤销的授权。

#### `POST /{grant_id}/revoke` — 撤销房间授权（需 `If-Match`）

**请求体**：`{"authorization_ref": "1-120"}`

**备注**：撤销后房间状态变为 revoked，商户端无法再以此房间开场。

### 5.3 音色与音色池管理

#### 音色池（全局）

> 前缀 `/api/v1/live/admin/voices`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `""` | 列出音色池 |
| `POST` | `""` | 创建音色（`provider`/`provider_voice_id`/`label`/`model`） |
| `PATCH` | `/{voice_id}` | 启用/停用音色（`{"enabled": bool}`） |

**备注**：provider_voice_id 需全局唯一（重复返回 409 voice_taken）。切换 enabled 会递增 availability_revision，该版本号参与音频缓存指纹，确保旧音频不会与新音色混淆。

#### 音色分配（每商户）

> 前缀 `/api/v1/live/admin/users/{user_id}/voice-assignments`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `""` | 读取已分配的 `voice_ids` |
| `PUT` | `""` | 整体替换分配 `{"voice_ids": [...]}` |

**备注**：PUT 语义为“整体替换”：提交的列表即最终分配结果，多退少补。

#### 商户音色档案（旧 per-workspace）

> 前缀 `/api/v1/live/admin/users/{user_id}/voice-profiles`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `""` | 列出音色档案 |
| `POST` | `""` | 为商户录入音色（`provider_voice_id`/`label`/`provider`/`model`） |
| `PATCH` | `/{voice_id}` | 变更可用性 `{"enabled", "reason"}`（需 `If-Match`） |

**备注**：这是旧的 per-workspace 音色模型；当商户尚未分配全局音色池时仍可维护。停用默认音色会清空工作区的 voice_profile_id 并暂停依赖该音色的场次（VOICE_DISABLED）。

### 5.4 大模型管理

> 前缀 `/api/v1/live/admin/models`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `""` | 列出大模型 |
| `POST` | `""` | 录入大模型（`name`/`provider`/`model`） |
| `PATCH` | `/{model_id}` | 启用/停用 `{"enabled": bool}` |

**备注**：`model` 需全局唯一（重复返回 409 model_taken）。`provider` 取 `bailian` 或 `deepseek`。停用的大模型不能再被绑定。

> 分配（每商户）：前缀 `/api/v1/live/admin/users/{user_id}/model`

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `""` | 读取当前绑定大模型（或 `null`） |
| `PUT` | `""` | 绑定/解绑 `{"model_id": "..." | null}` |

**备注**：绑定前会校验大模型存在且 enabled，否则返回 422 model_unavailable；传 null 会删除绑定。

### 5.5 供应商调用额度管理

> 供应商：`minimax`、`deepseek`。

#### `GET /provider-usage`（商户，读自己的额度）

**响应 `data`**：`workspace_id`、`business_day`、`as_of`、`reset_at`、`minimax`/`deepseek` 各含 `{used, limit}`、`revision`。

**备注**：business_day 按上海时区（Asia/Shanghai）计算；reset_at 为次日零点；limit 为 null 表示不限量。

#### `GET /admin/users/{user_id}/provider-usage`

读取指定商户额度（响应头带 `ETag`）。

**备注**：ETag 形如 `"provider-limits-{workspace_id}-{revision}"`，用于 PATCH 时的一致性校验。

#### `PATCH /admin/users/{user_id}/provider-usage`

设置额度（需 `If-Match`）。

**请求体**：`{"minimax_limit": int|null, "deepseek_limit": int|null}`

**错误**：`428 if_match_required`；`412 provider_limits_version_conflict`

**备注**：每次调用 TTS/模型前都会“预占”一次额度（reserve_provider_call）；额度耗尽返回 429 tts_quota_exhausted。修改额度会写入审计。

### 5.6 运营总览与告警

#### `GET /admin/operations`

运营实时总览。

**查询参数**：`limit`（默认 30，1–100）。

**响应 `data`**：包含 `as_of`、`source_mode`、`workers`、`summary`（活跃场次/在线设备/排队数/各类告警计数）、`sessions`（场次快照）、`alerts`、`alert_limits`、`notification_delivery`、`renewal_reminders`。

**备注**：一次性返回评论源模式、worker 健康快照、汇总指标、场次快照、告警（故障分组 + 队列积压 + 延迟超标 + 租约抖动）、通知投递状态与续费提醒，用于运营大屏。

### 5.7 分析报表（Admin）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/admin/analytics/dashboard` | 综合看板（分页/概览） |
| `GET` | `/admin/analytics/diagnostic-sessions` | 诊断场次列表 |
| `GET` | `/admin/analytics/exception-events` | 异常事件明细 |
| `GET` | `/admin/analytics/{report}` | 分类报表（`summary`/`trends`/`sessions`/`exceptions`/`playback-latency`） |
| `GET` | `/admin/analytics/sessions/{session_id}` | 场次详情 |
| `GET` | `/admin/analytics/sessions/{session_id}/tasks/{task_id}/evidence` | 任务证据链 |
| `GET` | `/admin/analytics/sessions/{session_id}/listener-checks` | 观众听感检查 |

**备注**：通用查询参数 `range_days`（默认 7，仅 7 或 30）、`user_id`、`source`（douyinlive/fixture）、`cursor`、`limit`；异常事件另需 `code` 与 `snapshot`。管理端报表可跨商户查看，并附带商户用户名。

---

## 6. 商户端（Merchant）

> 全部要求 `merchant` 角色（`require_merchant`），前缀 `/api/v1/live`。

### 6.1 房间

#### `GET /rooms`

列出房间（分页）。

**响应 `data`**：`{"items": [room_data], "next_cursor": ...}`；`room_data` 含 `id`、`room_key`、`label`、`authorized`、`allow_playback`、`authorization_window`。

**备注**：authorized 表示是否有有效授权，authorization_window 为授权时间窗口（含起止与剩余）。

#### `GET /rooms/eligible`

列出已授权但尚未绑定到房间的抖音房间键。

**备注**：返回管理员已批准、当前有效、但工作区尚未创建 Room 记录的抖音房间键，用于引导商户把授权房间绑定进来。

#### `POST /rooms`

添加房间（幂等）。

**请求体**：`{"room_key": "A-Za-z0-9_.-", "label": "1-100", "authorization_ref": str?, "prefer_as_default": bool}`

**响应**：`201`。

**错误**：`403 room_authorization_required`；`409 room_already_added`

**备注**：绑定前校验房间存在有效授权（可携带 authorization_ref 精确匹配授权记录）；prefer_as_default=true 且当前无默认房间时，会自动设为默认房间。

### 6.2 工作区设置

#### `GET /settings`

读取工作区配置（响应头带 `ETag`）。返回 `default_room_id`、`voice_profile_id`、`reply_model_mode`、`agent_provider`、`agent_app_id`、`agent_fallback_mode`、`bound_model`、`revision`、`updated_at`。

**备注**：额外返回 bound_model（当前绑定的大模型 id/name/provider/model）。

#### `PATCH /settings`

更新配置（需 `If-Match`）。

**请求体**：`{"default_room_id": str?, "voice_profile_id": str?, "reply_model_mode": "off"|"observe"|"assist"}`

**错误**：`412 settings_version_conflict`；`422 voice_unavailable`；`422 empty_update`

**备注**：reply_model_mode 控制模型回复策略（off 关闭 / observe 观察 / assist 辅助），切换该字段会递增 reply_model_epoch。设置默认音色前会校验音色存在且启用。

### 6.3 常见问题（FAQ）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/faq` | 列出 FAQ（可按 `room_id` 过滤，分页） |
| `POST` | `/faq` | 新增 FAQ（幂等） |
| `GET` | `/faq/{faq_id}` | 查看 FAQ（`ETag`） |
| `PATCH` | `/faq/{faq_id}` | 编辑 FAQ（需 `If-Match`） |
| `POST` | `/faq/{faq_id}/publish` | 发布 FAQ（需 `If-Match`） |
| `POST` | `/faq/{faq_id}/withdraw` | 下架 FAQ（需 `If-Match`） |

**FAQ 请求体**：`{"room_id", "question" (1-200), "answer" (1-1000)}`
**编辑请求体**：`{"question"?, "answer"?}`

**FAQ 响应数据**：`id`、`room_id`、`question`、`answer`、`draft_revision`、`published_revision`、`published_at`、`updated_at`。

**备注**：FAQ 采用草稿/发布分离模型。新增处于草稿态，publish 后才进入直播回复匹配；发布会生成 FaqVersion 快照并清除旧音频缓存；withdraw 会清空发布态并递增 publication_epoch。

### 6.4 商品知识（Products）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/products` | 列出商品知识（可按 `room_id` 过滤，分页） |
| `POST` | `/products` | 新增（幂等） |
| `GET` | `/products/{fact_id}` | 查看 |
| `PATCH` | `/products/{fact_id}` | 编辑 |
| `POST` | `/products/{fact_id}/publish` | 发布 |
| `POST` | `/products/{fact_id}/withdraw` | 下架 |

**创建请求体**：`{"room_id", "product" (1-80), "fact" (1-200), "expires_at"?: ISO8601}`
**编辑请求体**：`{"product"?, "fact"?, "expires_at"?}`

**备注**：编辑/发布/下架需 `If-Match`（`ETag` 形如 `"knowledge-{id}-{representation_revision}"`）。发布时校验 expires_at 必须晚于当前时间，并触发话术与 FAQ 的刷新（refresh_narration_lines / refresh_faq）。

**补全核实知识库**：`POST /products/{fact_id}/enrich` 调用大模型补全结构化知识库（草稿）；`POST /products/{fact_id}/knowledge` 核对确认（可传 `{"knowledge": {...}}`，缺省确认当前知识库）。

### 6.5 商品话术（由商品知识生成）

商品话术由已确认的商品知识库生成（1~50 条，逐条确认），完整流程见[商品话术生成流程](narration-generation-flow.zh-CN.md)。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/products/{fact_id}/narration` | 列出该商品的话术 |
| `POST` | `/products/{fact_id}/narration/generate` | 生成话术 `{"count" (1-50)}`（替换原有，draft 状态） |
| `POST` | `/products/{fact_id}/narration/append` | 追加话术 `{"count" (1-50)}` |
| `POST` | `/products/{fact_id}/narration/confirm` | 确认话术 `{"line_ids"? []}` 或 `{"confirm_all": true}` |
| `POST` | `/narration-lines/{line_id}/regenerate` | 重新生成 `{"feedback"?: string}` |

**备注**：一个房间只能有一条话术脚本。playback_window 为每日允许播报的起止时间（start≠end）。发布生成 NarrationVersion 快照并清除旧音频缓存；下架后房间不再有已发布话术。

### 6.6 兜底回复（Fallback）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/fallback` | 读取兜底回复 |
| `PUT` | `/fallback` | 设置兜底回复 |

**请求体**：`{"text": "≤200", "publish": bool}`

**备注**：兜底回复在无匹配问答、模型弃权等场景下播放。published 控制是否启用；PUT 语义为整体覆盖。

### 6.7 音色试听

#### `POST /voice-profiles/{voice_id}/preview`

合成一句固定试听语音（`"你好，这是一段直播助手音色试听。"`）。只接受空请求体或 `{}`。

**响应 `data`**：`voice_profile_id`、`format`（`audio/wav`）、`source`（`provider`/`fixture`）、`duration_ms`、`sha256`、`wav_base64`。

**错误**：`429 voice_preview_cooldown`；`429 tts_quota_exhausted`；`503 voice_preview_unconfigured`

**备注**：返回 base64 编码的 WAV。有 15 秒冷却与每日额度限制；结果会按缓存指纹复用，命中缓存则不消耗额度。

### 6.8 音频就绪与准备

#### `GET /rooms/{room_id}/audio-readiness`

读取房间音频缓存就绪度。

**响应 `data`**：`room_id`、`as_of`、`status`（`playback_not_authorized`/`voice_unavailable`/`voice_provider_unavailable`/`available` 等）、`voice_label`、`faq`、`narration`（各含 `published`/`prepared`）、`preparation`。

**备注**：faq 与 narration 的 prepared/published 分别表示“已发布数量”与“已合成缓存数量”，用于判断是否需提前准备音频。

#### `POST /rooms/{room_id}/audio-preparation`

显式准备一批音频缓存（Web 商户端）。

**请求体**：`{"kind": "faq"|"narration", "settings_revision": int}`

**响应**：`200`（完成/无需准备）或 `202`（开始处理）。

**错误**：`409 audio_preparation_scope_changed`；`429 audio_preparation_busy/cooldown`；`503 voice_provider_unavailable`

**备注**：逐条合成未缓存音频（每批最多 3 条）。若配置在过程中变更会中止并返回 409；存在处理中的批次返回 429 busy，刚完成则进入 15 秒冷却。

### 6.9 回复试算与评测

#### `POST /rooms/{room_id}/reply-preview`

试算一条评论文本在当前规则下的回复结果。

**请求体**：`{"text": "1-400"}`

**响应 `data`**：`room_id`、`as_of`、`allow_playback`、`rule`（`action`/`reason_code`/`answer`/`evidence`/`expires_at`）、`model`（`mode`/`status`/`candidate_topics`）。

**备注**：不产生真实直播决策，仅预览。rule.action 可为 speak/fallback/ignore；model.status 表示模型回复的可用性。用于商户调试回复规则。

#### `POST /rooms/{room_id}/reply-evaluation`

批量评测回复规则是否符合预期。

**请求体**：`{"cases": [{"text", "expect": {...kind...}}]}`（1–20 条，`kind` 为 `answer`/`fallback`/`ignore`/`candidate`）

**响应 `data`**：`room_id`、`summary`（`total`/`passed`/`by_kind`）、`results`（每条含 `index`/`passed` 及试算结果）。

**备注**：expect.kind 取值：answer（期望精确答案）、fallback（期望兜底）、ignore（期望忽略）、candidate（期望模型候选主题）。summary 按 kind 汇总通过率。

### 6.10 安装实例管理

| 方法 | 路径 | 说明 | 受众 |
| --- | --- | --- | --- |
| `GET` | `/app/installations` | 列出安装实例 | merchant |
| `POST` | `/app/installations` | 注册安装实例 | android |
| `POST` | `/app/installations/{installation_id}/token` | 换取设备令牌 | android |
| `POST` | `/app/installations/{installation_id}/revoke` | 停用安装实例 | merchant |

**注册请求体**：`{"installation_id": "A-Za-z0-9_.-", "label": "1-120"}`

**换取令牌响应 `data`**：`{"device_token": ..., "expires_in": ...}`

**备注**：同一 installation_id 重复注册返回 200（幂等），首次为 201。device_token 是受众为 live_device 的 JWT，供设备 WebSocket 通道与音频下载使用（默认 600 秒）。停用会递增 credential_version、吊销相关设备令牌并使对应场次失效。

### 6.11 数据报表（Merchant）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/reports/dashboard` | 综合看板 |
| `GET` | `/reports/diagnostic-sessions` | 诊断场次 |
| `GET` | `/reports/exception-events` | 异常事件（需 `code`+`snapshot`） |
| `GET` | `/reports/device-status` | 设备状态 |
| `GET` | `/reports/{report}` | 分类报表（`summary`/`trends`/`sessions`/`exceptions`/`playback-latency`） |
| `GET` | `/reports/sessions/{session_id}` | 场次详情 |
| `GET` | `/reports/sessions/{session_id}/comment-review` | 兜底评论复核 |
| `GET` | `/reports/sessions/{session_id}/tasks/{task_id}/evidence` | 任务证据链 |
| `GET` | `/reports/sessions/{session_id}/listener-checks` | 观众听感检查 |
| `POST` | `/reports/sessions/{session_id}/listener-checks` | 登记观众听感 |

**登记听感请求体**：`{"task_id", "result": "audible"|"partial"|"not_audible", "observed_at"?: RFC3339, "delay_ms"?: int, "device_label"?, "note"?}`

**备注**：看板的 cursor 为签名 JWT，仅适用于同一筛选范围。诊断场次只返回非正常结束的场次。兜底评论复核只返回 reply_action=fallback 且 reason_code 为 no_match/model_abstained 的评论，便于商户补充 FAQ 或知识。

---

## 7. Android 运行态（Runtime）

> 受众 `live_android`（`require_android`），前缀 `/api/v1/live`。

### 7.1 场次管理

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/app/sessions` | 创建场次（幂等，需 `Idempotency-Key`） |
| `GET` | `/app/sessions/current` | 当前设备占用场次（`?device_id=`） |
| `GET` | `/app/sessions/transferable` | 可转移场次列表 |
| `GET` | `/app/sessions/{session_id}` | 场次详情（含 `playback` 快照） |
| `GET` | `/app/sessions/{session_id}/comments` | 场次评论列表 |
| `POST` | `/app/sessions/{session_id}/device-transfer` | 转移设备（幂等） |
| `POST` | `/app/sessions/{session_id}/controls` | 场次控制（幂等） |
| `POST` | `/app/sessions/{session_id}/fixture-comments` | 联调注入评论（仅 fixture 源） |

**创建场次请求体**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `room_id` | string | 房间 ID |
| `device_id` | string | 安装实例 ID |
| `mode` | string | `shadow`（影子）/ `attended`（助播，默认 shadow） |
| `narration_enabled` | bool | 是否启用连续讲解（默认 false） |

**场次控制请求体**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `action` | string | `start`/`pause`/`resume`/`takeover`/`stop`/`narration_on`/`narration_off` |
| `expected_generation` | int | 期望的场次代次（乐观并发） |
| `reason` | string? | 停止原因 |

**场次视图（`session_view`）**：`id`、`room_id`、`room_label`、`device_id`、`mode`、`status`（`ready`/`starting`/`active`/`paused`/`stopping`/`ended`）、`status_reason_code`、`generation`、`platform_session_id`、`source`、`started_at`、`ended_at`、`transfer_ready_at`、`stop_confirmation`、`narration_enabled`、`narration_position`。

**常见错误**：`409 generation_conflict`、`409 session_state_conflict`、`403 room_authorization_required`、`409 device_route_unavailable`、`409 voice_unavailable`、`409 comment_source_unavailable`。

**备注**：mode=shadow 为影子模式（只观察不送音）；attended 为助播模式（需房间 allow_playback 授权）。所有控制指令都校验 expected_generation 防并发，start/stop 返回 202。

### 7.2 启动就绪检查

#### `GET /app/rooms/{room_id}/start-readiness`

开场前检查。查询参数：`mode`（必填）、`device_id`、`narration_enabled`、`planned_minutes`、`session_id`。

**响应 `data`**：`room_id`、`mode`、`as_of`、`checks`（`room_authorization`/`source`/`timestamp`/`worker`/`tts`/`voice`/`device`/`narration`/`occupancy`）、`authorization_window`、`plan`（可选）。

**备注**：一次性返回房间授权、评论源、时间戳核对、worker 在线、TTS 配置、音色、设备 USB 路由、话术与占用情况等检查结果，避免开场后才发现前置条件不满足。

#### `GET /rooms/{room_id}/authorization-plan`

授权时间窗口规划（Web 商户端）。查询参数：`mode`（必填）、`planned_minutes`（必填）。

**备注**：根据账户有效期与房间授权有效期，计算在计划时长内是否有足够授权覆盖，返回计划起止时间。

### 7.3 评论源检查

#### `POST /rooms/{room_id}/source-check`

探活抖音评论源（只接受空请求体或 `{}`）。可能返回 `204`（客户端提前断开）。

**响应 `data`**：`room_id`、`as_of`、`observation_seconds`、`source_probe`、`source_observation`、`observation`。

**错误**：`429 room_source_check_limited`（`retry_after_seconds`）；`403 room_authorization_required`

**备注**：实际建立到抖音评论源的临时订阅并观察约 10 秒，验证能否收到可核对的实时评论。同一房间有 15 秒冷却、全局最多 2 个并发检查。

### 7.4 场次诊断

#### `GET /app/sessions/{session_id}/diagnostics`

读取场次流水线诊断快照。

**响应 `data`**：`as_of`、`source_state`、`device_state`、`usb_ready`、`last_device_at`、`last_comment_at`、`last_receipt_at`、`playback`、`reply_latency`、`comment_outcomes`、`traces`（最近 5 条）。

**备注**：返回设备状态、播放快照、回复延迟统计、评论结果统计与最近 5 条评论→播放的完整时间线，用于排查播报延迟或失败。

---

## 8. 设备通道（Device）

> 受众 `live_device`，使用独立设备令牌（`POST /app/installations/{installation_id}/token` 获取）。

### `GET /devices/media/{media_id}`

下载待播放音频。查询参数：`task_id`（须等于 `media_id`）。

**响应**：`200`，`Content-Type: audio/wav`。

**错误**：`404 media_not_available`

**备注**：校验任务代次、送达设备、任务状态（dispatched/accepted/playing）、租约与内容哈希后才返回音频，防止越权或过期音频被播放。

### WebSocket `WS /devices/stream`

设备长连接通道，用于心跳、租约续期、播放指令下发与回执上报。

- 连接时须带 `Authorization: Bearer <device_token>`，否则以 `4401` 关闭。
- 首帧必须为 `hello`（含 `v:1`、`payload.usb_ready`）；否则以 `4400` 关闭。
- 服务端可能下发帧类型：`sync`、`cancel`、`lease`、`heartbeat_ack`、`play`、`renewed`。
- `play` 帧携带 `payload.media_id`（即 `GET /devices/media/{media_id}` 的资源 ID）、`duration_ms`、`sha256`、`size_bytes`、`kind`。
- 设备可上报：`hello`、`heartbeat`、`route_status`、`playback_ack`、`stop_ack`、`renew`。

**备注**：服务端按心跳续租约、下发 play 帧（含 media_id 供音频下载）；断线会自动使占用中的场次暂停（device_disconnected）。

---

## 9. 实时事件（SSE / WebSocket）

### `GET /events`（SSE）

Web 控制台的仪表盘失效事件流（需 `live_web` 受众）。

- 响应类型：`text/event-stream`。
- 事件：首次 `snapshot`，之后仅在 `operations`/`analytics`/`users` 主题变化时下发 `update`。
- 事件数据仅含签名（`revision`、`topics`、`as_of`），不包含任何评论、答案、令牌或供应商凭据。
- 每 15 秒无变化时下发 `keep-alive` 注释行。

**备注**：前端收到 update 后按主题刷新对应面板。

---

## 10. 附录

### 10.1 角色与受众（Audience）

| 依赖 | 角色要求 | 受众要求 |
| --- | --- | --- |
| `get_principal` | - | 任意合法 token |
| `require_admin` | `platform_admin` | `live_web` |
| `require_merchant` | `merchant` | `live_web` 或 `live_android` |
| `require_android` | `merchant` | `live_android` |
| `require_device` | - | `live_device` |

### 10.2 常用状态码

| 状态码 | 含义 |
| --- | --- |
| `200` | 成功 |
| `201` | 创建成功 |
| `202` | 已受理（异步处理中） |
| `204` | 无内容（客户端提前断开） |
| `401` | 未认证 / 会话失效 / 受众不符 |
| `403` | 权限不足 / 账户不可用 / 房间未授权 |
| `404` | 资源不存在 |
| `409` | 状态冲突 / 幂等冲突 / 资源占用 |
| `412` | 版本冲突（乐观并发） |
| `422` | 请求参数校验失败 |
| `428` | 缺少 `If-Match` 前置条件 |
| `429` | 限流 / 冷却 / 额度耗尽 |
| `503` | 服务未就绪（数据库/语音/评论源） |

### 10.3 数据模型速览

| 模型 | 说明 |
| --- | --- |
| `User` | 用户（`platform_admin` / `merchant`） |
| `Workspace` | 工作区（一个商户一个） |
| `Entitlement` | 商户资格（有效期、停用状态） |
| `Membership` | 用户-工作区成员关系 |
| `AuthSession` | 登录会话（refresh 令牌） |
| `Room` | 商户绑定的直播间 |
| `RoomGrant` | 房间授权（含播报/模型权限） |
| `Faq` / `FaqVersion` / `FaqAudio` | 常见问题及其版本与音频缓存 |
| `ProductFact` / `ProductFactVersion` | 商品知识及其版本 |
| `NarrationScript` / `NarrationVersion` / `NarrationAudio` | ⚠️ 讲解话术及其版本与音频缓存（已废弃，见商品话术生成流程） |
| `FallbackReply` | 兜底回复 |
| `VoiceProfile` / `VoicePool` / `WorkspaceVoiceAssignment` | 音色（per-workspace / 全局池 / 分配） |
| `Model` / `WorkspaceModel` | 全局大模型及其工作区绑定 |
| `Installation` / `DeviceSignal` | 安装实例与设备心跳信号 |
| `LiveSession` / `CommentEvent` / `PlaybackTask` / `PlaybackReceipt` / `LiveIncident` | 运行态：场次、评论、播放任务、回执、事件 |
| `ListenerCheck` | 观众听感登记 |
| `WorkspaceProviderLimits` / `WorkspaceProviderUsage` | 供应商额度与用量 |
| `AuditEvent` | 操作审计 |

---

*文档生成时间：2026-12-03 · 依据 `backend/app` 源码（FastAPI 路由）整理。*
