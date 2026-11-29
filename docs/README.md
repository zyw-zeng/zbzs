# 直播助手设计资料

本目录保存产品方案、后端设计、硬件原始协议和三个使用端的原型。查看早期方案或比较页面改版，可从[历史归档](archive/README.md)进入。

## 可点击原型

在浏览器打开[直播助手交互原型](android-live-assistant-prototype.zh-CN.html)。管理员演示账号为 `admin_demo`，直播用户演示账号为 `merchant_demo`，两个账号的演示密码均为 `demo123`。点击页面右上方的「Android 原型」切换到手机界面。用户 Web 与 Android 演示共用浏览器本地数据。

## 原型截图

| 端 | 界面 |
| --- | --- |
| 管理员 Web | [平台总览](prototype-images/admin/admin-overview.png) · [用户管理](prototype-images/admin/admin-users.png) · [创建用户](prototype-images/admin/admin-create.png) · [用户详情与管理记录](prototype-images/admin/admin-user-detail.png) · [数据分析](prototype-images/admin/admin-analytics.png) |
| 直播用户 Web | [直播配置](prototype-images/merchant/merchant-setup.png) · [数据统计](prototype-images/merchant/merchant-stats.png) · [单场明细](prototype-images/merchant/merchant-session-detail.png) |
| Android | [账号登录](prototype-images/android/android-login.png) · [新用户的直播操作](prototype-images/android/android-new-account.png) · [设备检查](prototype-images/android/android-device.png) · [双端共享配置](prototype-images/android/android-shared-config.png) · [使用网页发布的回复](prototype-images/android/android-uses-web-reply.png) |

## 设计文档

| 资料 | 内容 |
| --- | --- |
| [产品与交互设计](live-assistant-product-design.zh-CN.md) | 管理员开通与管理用户、用户双端配置和统计、Android 直播与设备操作 |
| [后端详细设计](backend-design.zh-CN.md) | `zbzs` 独立项目的当前实现依据。包括账户、配置、评论、播报、统计、接口及验收 |
| [实施计划](implementation-roadmap.zh-CN.md) | 三端交付路径、验证边界与验收证据 |
| 产品与技术方案（[HTML](android-live-assistant-plan.zh-CN.html) · [Markdown](android-live-assistant-plan.zh-CN.md)） | 产品架构、真实弹幕接入细则和早期开发路线 |
| [USB 串口通讯协议原文](串口通讯协议.md) | 用户提供的设备与 MCU CDC 帧格式及 UAC 音频输入输出方向 |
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
