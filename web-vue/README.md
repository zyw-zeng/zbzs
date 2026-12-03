# 直播助手 · Web 前端（Vue 3）

根据 `docs/android-live-assistant-prototype.zh-CN.html` 原型 + 分端设计文档，用 Vue 3 + Element Plus 重写的 Web 数据端。功能与原版 `web/`（原生 ES modules）保持一致，UI 采用 Stripe 白昼风。

## 技术栈

- Vue 3 + TypeScript + Vite
- Vue Router（Hash 路由）、Pinia（状态）
- Element Plus（UI 组件库）+ @element-plus/icons-vue

## 目录结构

```
web-vue/
  src/
    api/client.ts        # API 客户端（登录/刷新/SSE/游标分页/幂等键）
    stores/auth.ts       # 认证状态
    router/index.ts      # 路由（/login、/admin/*、/merchant/*）
    layouts/             # AdminLayout（6 项导航）、MerchantLayout（2 项导航）
    views/
      LoginView.vue
      admin/             # 平台总览、用户管理、用户详情、音色管理、工作流配置、数据分析、运行诊断
      merchant/          # 直播配置、数据统计
```

## 运行

```bash
pnpm install
pnpm dev        # http://localhost:5173，/api 代理到 http://127.0.0.1:8010
pnpm build      # 类型检查 + 构建
```

## 页面 → 接口对照（后续轮次逐页实现）

| 页面 | 主要接口 |
| --- | --- |
| 登录 | `POST /auth/login`、`POST /auth/refresh`、`GET /me` |
| 平台总览 | `GET /admin/analytics/dashboard?overview=true` |
| 用户管理 | `GET/POST /admin/users`、`PATCH /admin/users/{id}` |
| 用户详情 | 房间授权 `GET/POST /admin/users/{id}/room-grants`、音色 `GET/POST /admin/users/{id}/voice-profiles`、额度 `GET/PATCH /admin/users/{id}/provider-usage` |
| 音色管理 | 全局音色池（待后端全局化后对接） |
| 工作流配置 | 全局工作流（待后端全局化后对接） |
| 数据分析 | `GET /admin/analytics/{summary,trends,sessions,exceptions}` |
| 运行诊断 | `GET /admin/operations` |
| 直播配置 | `GET/PATCH /settings`、`GET/POST /faq`、`GET/POST /knowledge`、`GET/POST /rooms` |
| 数据统计 | `GET /reports/{summary,trends,sessions,exceptions}`、`GET /reports/sessions/{id}` |

> 注：音色管理与工作流配置目前是「全局资源 + 分配」模型（见 `docs/admin-web-design.zh-CN.md`），后端当前仍是「按商户维度」存储（`voice_profiles` 挂在 workspace）。待后端做全局化迁移后再对接口。当前 Vue 侧先按文档的全局模型搭 UI，接口契约以最终后端为准。
