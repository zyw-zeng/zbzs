# 三端 UI 与原型升级实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** 根据三端设计文档实现可评审的 Android 现场端、商户 Web 和管理员 Web，保持现有 API、角色隔离、SSE 实时通知和直播控制行为。

**Architecture:** Android 使用 Kotlin + Jetpack Compose Material 组件承载登录、直播、回复和我的四个核心现场页面，现有 USB、会话、音频和 API 服务继续复用。Web 新增 Vue 3 + TypeScript + Vite 应用，使用 Element Plus 组件和 Pinia 风格的轻量状态层，按登录角色显示管理员或商户路由，数据通过现有 REST API 加载、SSE 仅触发刷新。旧原生 Web 继续作为兼容入口，直到 Vue 端完成替换验收。

**Tech Stack:** Kotlin, Jetpack Compose, Material 3, Vue 3, TypeScript, Vite, Element Plus, FastAPI REST/SSE.

**Spec:** [Android 端设计](../android-design.zh-CN.md)、[用户端 Web 设计](../merchant-web-design.zh-CN.md)、[管理端 Web 设计](../admin-web-design.zh-CN.md)、[实时 SSE 设计](../realtime-sse.zh-CN.md)

## Global Constraints

- Android 首屏只保留直播、回复、我的现场动作，配置类内容回到商户 Web。
- Web 管理员与商户在登录后显示不同路由和数据范围，后端权限校验继续生效。
- 事件流只通知变化主题，页面完整数据继续通过受权限保护的 GET 接口读取。
- Android 使用 48dp 触控目标和 24/16dp 圆角，网页使用 #F8FAFC/#FFFFFF、16/12/8px 圆角和柔和阴影。
- 不执行耗时生产构建，使用静态检查、类型检查、 focused 测试和接口 smoke 验收。

## Review Focus

- 角色切换不能让商户看到管理员路由，刷新和 SSE 重连不能丢失筛选条件。
- Android 的开始/暂停/结束/急停必须复用现有会话动作，不能只改变视觉状态。
- 设备离线、USB 未就绪、资格过期时主按钮必须进入可解释的禁用或修复状态。
- Vue API 401 刷新失败要回到登录页，SSE 断线要显示状态并回退轮询。
- 窄屏和键盘操作要保持按钮可达、文本可读和弹窗可关闭。

### Task 1: 三端设计文档与 HTML 原型

**Files:**
- Modify: `docs/android-design.zh-CN.md`
- Modify: `docs/merchant-web-design.zh-CN.md`
- Modify: `docs/admin-web-design.zh-CN.md`
- Create: `docs/android-prototype.zh-CN.html`
- Create: `docs/merchant-web-prototype.zh-CN.html`
- Create: `docs/admin-web-prototype.zh-CN.html`

- [x] 写入信息架构、角色边界、交互流程和视觉 token。
- [x] 为三端输出可直接打开的可点击 HTML 原型。
- [x] 用 HTMLParser 和 `git diff --check` 检查结构与文本。

### Task 2: Android 组件化现场界面

**Files:**
- Modify: `android/app/build.gradle.kts`
- Create: `android/app/src/main/java/cn/zbzs/liveassistant/ComposePrototypeActivity.kt`
- Modify: `android/app/src/main/java/cn/zbzs/liveassistant/MainActivity.kt`

- [x] 引入 Compose BOM、Material 3 和 Compose Activity 依赖，保留现有网络、音频和会话服务。
- [x] 实现登录、直播、回复、设备、我的四个页面和底部导航，作为独立原型入口。
- [x] 以 Compose Surface、Card、FilterChip、Button、Switch 和 Slider 表达磨砂视觉，保证状态与错误文案可读。
- [x] 执行 Kotlin 静态检查和 `git diff --check`，完整 Gradle 构建留待依赖缓存可用时执行。

### Task 3: Vue 3 + TypeScript Web

**Files:**
- Create: `web-vue/package.json`, `web-vue/index.html`, `web-vue/vite.config.ts`, `web-vue/tsconfig.json`
- Create: `web-vue/src/main.ts`, `web-vue/src/App.vue`, `web-vue/src/styles.css`
- Create: `web-vue/src/router.ts`, `web-vue/src/api.ts`, `web-vue/src/composables/useRealtime.ts`
- Create: `web-vue/src/views/LoginView.vue`, `DashboardView.vue`, `UsersView.vue`, `AdminVoicesView.vue`, `AdminAnalyticsView.vue`, `AdminOperationsView.vue`, `MerchantSettingsView.vue`, `MerchantStatsView.vue`

- [x] 使用 Element Plus 组件和 Lucide 图标构建登录、管理员和商户视图。
- [x] 角色登录后按 `user.role` 路由，API 客户端统一处理 Bearer、刷新和 401。
- [x] SSE 只发起主题刷新，失败时 15 秒回退轮询。
- [x] 对窄屏、加载、空状态、错误和权限拒绝提供明确反馈。
- [x] 已安装依赖并通过 `npm run typecheck`。

### Task 4: 文档索引与交付验收

**Files:**
- Modify: `docs/README.md`
- Modify: `docs/tech-stack.zh-CN.md`
- Modify: `README.md`

- [x] 增加 Vue 工程入口、Android 组件化入口和迁移边界。
- [x] 逐端检查文档链接、HTML 原型关键页面、接口路由和 git diff。
- [ ] 按中文提交备注分任务提交相关文件。

