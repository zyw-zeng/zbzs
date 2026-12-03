# 后台实时更新与 SSE 设计

设计版本 1.0 · 2026-12-02 · 项目 `zbzs`

本文定义管理后台的 Server-Sent Events（SSE）实时更新方案。SSE 用于把后端已经提交的状态变化以单向事件流推送到管理员 Web 和商户 Web，页面仍通过现有 HTTP 查询接口读取完整数据。事件流只承担“发生了变化”的通知，不承载业务明细，避免权限范围、分页和数据格式与现有查询接口重复。

## 1. 使用范围

实时通知覆盖以下后台场景。

| 主题 | 触发来源 | 页面动作 |
| --- | --- | --- |
| `operations` | 场次、评论接入、播放任务、设备心跳或错误状态变更 | 刷新运营运行列表 |
| `analytics` | 评论、回复、播放、场次统计数据提交 | 刷新管理员或商户统计卡片和趋势 |
| `audit` | 管理员账号、商户账号、权限和系统配置变更 | 刷新审计列表或显示变更提示 |
| `workspace` | 当前商户的直播间、商品事实、音色、设备和大模型配置变更 | 刷新商户配置摘要 |

SSE 不直接返回评论文本、音频地址、访问令牌、供应商密钥或其他业务明细。页面收到事件后，依据事件主题调用已有的受权限保护的 GET 接口，服务端在查询时再次执行角色和工作区校验。

## 2. 拓扑与边界

```mermaid
flowchart LR
  Browser[管理员或商户 Web] -->|GET /api/v1/live/events| Api[FastAPI API]
  Api -->|读取 revision| DB[(PostgreSQL 或 SQLite)]
  Worker[评论/回复/TTS/设备 Worker] -->|事务提交| DB
  Api -->|event topic + revision| Browser
  Browser -->|按需 GET 列表、统计、审计| Api
```

事件路由与普通 API 共享认证中间件、数据库连接和日志链路。worker 不直接持有浏览器连接，worker 只提交状态，API 连接按固定间隔读取轻量级 revision。后续部署到多实例时，可以把 revision 变化通知替换成 Redis Pub/Sub 或消息总线，浏览器协议保持不变。

## 3. HTTP 接口

### 3.1 建立连接

```http
GET /api/v1/live/events HTTP/1.1
Accept: text/event-stream
Authorization: Bearer <web-access-token>
Cache-Control: no-cache
```

响应头至少包含以下字段。

```http
Content-Type: text/event-stream; charset=utf-8
Cache-Control: no-cache, no-store
Connection: keep-alive
X-Accel-Buffering: no
```

浏览器原生 `EventSource` 无法设置 `Authorization` 请求头。当前 Web 客户端使用 `fetch` 读取 `ReadableStream`，因此令牌不放在 URL 查询参数中，也不会进入代理访问日志。

### 3.2 事件格式

每个事件以空行结束。`data` 是 JSON 对象，内容保持最小化。

```text
event: snapshot
id: 1001
data: {"revision":"2026-12-02T10:20:31.421Z","topics":["operations","analytics"]}

```

字段定义如下。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `event` | string | `snapshot`、`change` 或 `error` |
| `id` | string | 当前连接内单调递增的事件编号，用于日志与诊断 |
| `data.revision` | string | 后端计算的最新状态版本或时间戳 |
| `data.topics` | string[] | 当前权限范围内发生变化的主题 |
| `data.as_of` | string | 服务端生成事件的 UTC 时间，可选 |
| `data.code` | string | `error` 事件的稳定错误代码，可选 |

建立连接后先发送一次 `snapshot`。当状态指纹变化时发送 `change`。没有变化时每 15 秒发送一次 SSE 注释作为心跳。

### 3.3 断开与重连

服务端检测到客户端断开后结束生成器并释放数据库会话。服务端不会为浏览器保存未确认的业务事件，客户端重连后先收到新的 `snapshot`，再按完整 GET 接口读取最新状态。

客户端按 1、2、4、8、16 秒退避重连，达到 30 秒后保持 30 秒上限。页面离开管理后台、登出或 `AbortController` 取消时立即关闭流。网络异常、HTTP 502/503、响应体格式错误都走同一重连逻辑。

## 4. 鉴权与数据隔离

### 4.1 令牌要求

- 使用现有 Web access token，要求 `aud=WEB`。
- 连接建立时验证签名、过期时间、用户状态和角色。
- 访问令牌即将过期时，客户端先按现有 refresh token 流程刷新，再重建 SSE 连接。
- SSE 连接不接受 Android 设备令牌、refresh token 或查询参数令牌。
- 401 表示重新刷新会话并重试一次，仍失败则回到登录页。
- 403 表示账号没有后台权限，客户端停止重试并显示权限提示。

### 4.2 角色范围

| 角色 | 允许订阅 | 事件查询范围 |
| --- | --- | --- |
| `platform_admin` | `operations`、`analytics`、`audit`、`workspace` | 平台可见工作区和全局审计 |
| `merchant` | `operations`、`analytics`、`workspace` | 当前 `workspace_id` 的场次、设备、配置和统计 |
| 其他角色 | 不建立连接 | 返回 403 |

后端计算状态指纹时必须带上 `workspace_id` 条件。商户不能通过改变 `Last-Event-ID`、事件主题或请求参数读取其他工作区的变化。事件 payload 不下发数据库主键集合，避免把未授权行的数量或 ID 暴露给客户端。

## 5. 状态指纹与事件来源

首版可以使用数据库中的轻量聚合值生成指纹，避免为每个浏览器连接查询大列表。

```text
signature = max(
  audit_event.updated_at / id,
  live_session.updated_at / id,
  playback_task.updated_at / id,
  comment_event.updated_at / id,
  workspace_settings.updated_at / id
)
```

服务端每秒或按配置间隔读取当前工作区的指纹。指纹变化时根据变化来源映射到一个或多个主题。若现有表暂时没有统一的 `updated_at`，可以使用 `max(id)` 作为本地演示方案，并在 PostgreSQL 部署中补充索引和更新时间字段。

写入事务成功后才允许生成变化通知。事务回滚、失败重试和死信记录不会产生“已完成”的前端提示。worker 的评论入库、回复决策、TTS 任务、音频交付、设备心跳和错误回执都应写入能够参与指纹计算的表。

## 6. Web 客户端接入

当前项目采用原生 ES module，SSE 客户端放在 `web/api.js` 或独立 `web/realtime.js`。建议暴露以下最小接口。

```js
const stop = subscribeSse('/events', {
  signal,
  onEvent({ event, data }) {
    if (event === 'change' && data.topics.includes('operations')) {
      reloadOperations()
    }
  },
  onError(error) {
    showRealtimeStatus('连接中断，正在重连')
  },
})
```

`subscribeSse` 负责请求头、流式解析、JSON 解析、AbortSignal、重连退避和会话刷新。页面模块只关心主题到数据加载函数的映射，不在 SSE 回调中拼接业务数据。

运营页和统计页的刷新策略如下。

1. 页面进入时先执行一次完整 GET，保证首屏有数据。
2. SSE 收到 `operations` 或 `analytics` 后按当前筛选条件重新读取对应接口。
3. 多个主题在同一批事件中合并为一次刷新，避免评论高峰造成请求风暴。
4. SSE 失败时启用 15 秒兜底轮询，连接恢复后停止轮询。
5. 页面隐藏时暂停高频刷新，回到前台后执行一次 GET，再恢复 SSE。

## 7. Vue 3 + TypeScript + Vite 迁移选项

当前原生 ES module 能够覆盖首版 SSE。需要独立 SaaS 后台、复杂表格、权限路由、组件库和大规模状态管理时，可在 `web-vue/` 建立 Vue 3 + TypeScript + Vite 应用，复用后端接口与事件协议。

迁移边界如下。

- `useRealtimeEvents()` 封装 `subscribeSse`，在 `onMounted` 建立连接，在 `onUnmounted` 取消连接。
- Pinia 或组合式状态保存连接状态、最后 revision、待刷新的主题集合和退避次数。
- 页面组件继续通过 HTTP API 读取完整列表，事件仅调用 query invalidation 或 `refresh()`。
- 管理员与商户使用同一套组件，通过路由守卫和后端 403 处理差异化导航。
- Vite 代理将 `/api` 转发到 FastAPI，生产环境由反向代理保持 `text/event-stream` 不缓冲。
- 迁移期间可以让旧 Web 和 Vue Web 同时订阅同一 SSE 路由，按页面逐步切换。

## 8. 可观测性与容量

每条 SSE 连接记录用户 ID、角色、工作区、建立时间、断开原因和最后事件编号，不记录 access token。指标至少包括连接数、连接持续时间、重连次数、事件发送数、心跳超时数、流解析错误数和每主题刷新次数。

单连接只执行轻量指纹查询和心跳。部署多个 API 实例时，负载均衡器需要支持长连接并关闭响应缓冲。连接数明显增长后，优先增加共享发布层，避免每个实例轮询整库。数据库查询必须使用工作区和时间字段索引，禁止在 SSE 生成器中加载完整评论或音频记录。

## 9. 测试与验收

### 9.1 后端

- 未携带令牌访问 `/api/v1/live/events` 返回 401。
- 商户令牌只收到自己的 `workspace_id` 变化，其他商户写入不触发事件。
- 管理员令牌可以收到平台范围主题。
- 建立连接立即收到 `snapshot`，无变化期间能收到心跳。
- 新增场次、评论、播放任务或审计记录后，下一轮收到包含对应主题的 `change`。
- 客户端断开后生成器退出，数据库连接和任务释放。
- 事件 payload 不包含评论正文、音频 URL、供应商密钥或其他工作区 ID。

### 9.2 前端

- 浏览器能解析多行 `data`、事件类型和事件编号。
- HTTP 401 会刷新会话并重连一次，403 停止重试。
- 网络断开时显示连接状态并使用兜底轮询，恢复后停止轮询。
- 快速连续事件会合并刷新，列表分页、筛选和权限显示保持原有行为。
- 登出、切换页面和浏览器关闭时取消流，不遗留定时器。

### 9.3 手工联调

1. 启动本地 FastAPI 和 Web 后台，使用管理员和商户账号分别登录。
2. 在管理员或商户页面打开浏览器 Network，确认 `/api/v1/live/events` 为 `text/event-stream` 且持续保持 pending。
3. 在另一窗口创建场次、写入评论或修改音色配置，确认对应页面在下一事件后更新。
4. 停止 API 或断开网络，确认页面提示重连并启用轮询。恢复服务后确认只保留一条活动连接。
5. 用两个商户账号同时观察，确认一个工作区的写入不会刷新另一个商户的数据。

## 10. 上线配置项

```env
REALTIME_SSE_ENABLED=true
REALTIME_POLL_INTERVAL_SECONDS=1
REALTIME_HEARTBEAT_SECONDS=15
REALTIME_RECONNECT_MAX_SECONDS=30
REALTIME_MAX_CONNECTIONS_PER_USER=3
```

本地 SQLite 只用于单机演示和验收。生产环境使用 PostgreSQL、反向代理长连接配置、连接数限制和日志脱敏。若关闭 `REALTIME_SSE_ENABLED`，页面继续使用既有轮询逻辑，不影响普通查询和直播控制接口。
