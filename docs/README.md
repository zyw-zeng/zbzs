# 直播助手设计资料

本目录保存产品方案、后端设计、硬件原始协议和三个使用端的原型。查看早期方案或比较页面改版，可从[历史归档](archive/README.md)进入。

## 可点击原型

按角色打开独立原型，便于在评审时分别检查现场操作、商户配置和平台运营。

- [Android 现场原型](android-prototype.zh-CN.html) · 磨砂空间风格，登录、直播控制、回复观察、我的与设备预检。
- [用户 Web 原型](merchant-web-prototype.zh-CN.html) · Stripe 白昼风，直播配置与数据统计。
- [管理员 Web 原型](admin-web-prototype.zh-CN.html) · Stripe 白昼风，平台总览、用户管理、资源管理、数据分析与运行诊断。
- [多端交互原型（兼容演示）](android-live-assistant-prototype.zh-CN.html) · 旧版角色切换与历史流程，用于回归比较。

## 可运行前端

- `web-vue/` 是 Vue 3 + TypeScript + Vite 控制台，登录后按管理员或商户角色显示不同导航、数据页和配置页。
- `web/` 是无需构建的兼容入口，继续用于本机快速回归和旧版页面对照。
- Android 的 Compose/Material 3 评审入口通过现有登录页的“查看新版界面原型”打开，真实 API 与 USB 状态机仍由 `MainActivity` 负责。

## 原型截图

| 端 | 界面 |
| --- | --- |
| 管理员 Web | [平台总览](prototype-images/admin/admin-overview.png) · [用户管理](prototype-images/admin/admin-users.png) · [创建用户](prototype-images/admin/admin-create.png) · [用户详情与管理记录](prototype-images/admin/admin-user-detail.png) · [数据分析](prototype-images/admin/admin-analytics.png) |
| 直播用户 Web | [直播配置](prototype-images/merchant/merchant-setup.png) · [数据统计](prototype-images/merchant/merchant-stats.png) · [单场明细](prototype-images/merchant/merchant-session-detail.png) |
| Android | [账号登录](prototype-images/android/android-login.png) · [新用户的直播操作](prototype-images/android/android-new-account.png) · [设备检查](prototype-images/android/android-device.png) · [双端共享配置](prototype-images/android/android-shared-config.png) · [使用网页发布的回复](prototype-images/android/android-uses-web-reply.png) |

## 核心文档

| 资料 | 内容 |
| --- | --- |
| [架构图与交互流程](architecture-and-interaction.zh-CN.md)（[HTML](architecture-and-interaction.zh-CN.html)） | 系统架构图与关键交互流程，用于快速理解整体设计 |
| [产品与交互设计](live-assistant-product-design.zh-CN.md) | 管理员开通与管理用户、用户双端配置和统计、Android 直播与设备操作 |
| [Android 端设计](android-design.zh-CN.md) | Android 信息架构、现场流程、磨砂空间视觉 token、接口和验收 |
| [用户端 Web 设计](merchant-web-design.zh-CN.md) | 商品事实录入、大模型状态、音色、统计、SSE 与 Stripe 白昼视觉规范 |
| [管理端 Web 设计](admin-web-design.zh-CN.md) | 管理员导航、用户/资源/分析/诊断、权限和 Stripe 白昼视觉规范 |
| [后端详细设计](backend-design.zh-CN.md) | `zbzs` 独立项目的当前实现依据。包括账户、配置、评论、播报、统计、接口及验收 |
| [商品话术生成流程](narration-generation-flow.zh-CN.md) | 商品话术生成的**统一权威定义**：录入引导 → AI 补全核实 → 用户确认 → 生成 1~50 条 → 逐条确认 → 音频 |
| [弹幕回复流程](comment-reply-flow.zh-CN.md) | 弹幕回复的**统一权威定义**：20 条上下文 → 去重标记 → 生成式回复（人设 + 知识库 grounding，不捏造）→ 音频 |
| [实施计划与验收记录](implementation-roadmap.zh-CN.md) | 三端交付路径、当前实现状态与验收证据 |
| [USB 串口通讯协议原文](串口通讯协议.md) | 用户提供的设备与 MCU CDC 帧格式及 UAC 音频输入输出方向 |

## 早期与历史方案

| 资料 | 内容 |
| --- | --- |
| 产品与技术方案（[HTML](android-live-assistant-plan.zh-CN.html) · [Markdown](android-live-assistant-plan.zh-CN.md)） | 早期产品路线与开发计划，含当时备选方案；当前实现以后端详细设计为准 |
| [上一版后端开发文档](douyinlive-backend-development.zh-CN.md) | 独立开发前的后端方案，保存原有设计和接入依据 |

## 联调与部署资料

| 资料 | 内容 |
| --- | --- |
| [现场联调与验收](field-acceptance.zh-CN.md) | 房间预检、评论观察、USB 回录、送音时间和观众侧验收 |
| [HTTPS 和 WSS 部署](https-deployment.zh-CN.md) | 同域 Web、Android、设备通道和私有音频的代理配置与本地回归 |
| [douyinLive 评论服务部署](douyinlive-deployment.zh-CN.md) | 固定版本、私网运行、密钥与评论能力预检 |
| [试点备份与恢复](backup-restore.zh-CN.md) | PostgreSQL 与私有 WAV 备份、恢复校验、旧场次与会话收束 |

## 历史版本

- [历代交互原型](archive/README.md#产品与交互版本)收录 5 版 HTML 原型及对应截图，包含曾有代理商的版本、按账号分流的版本和管理员与用户联动的版本。
- [早期技术方案](archive/README.md#早期技术方案)覆盖 Android 离线闭环、产品路线、第三方弹幕接入对比、douyinLive 选型和本机收评验证。
