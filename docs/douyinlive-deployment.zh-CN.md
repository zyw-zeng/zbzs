# douyinLive 评论服务部署

直播助手使用独立的 douyinLive v2.3.2 服务。后端通过固定 HTTP 地址核对房间，通过同一服务的 WebSocket 接收评论。后端、worker 和下游保持在本机或受控私网，公网 HTTPS 由直播助手的 Caddy 网关接入。 [v2.3.2 发布说明](https://github.com/jwwsjlm/douyinLive/releases/tag/v2.3.2)

## 同机运行

使用已启动的 Docker 和 Compose。从项目根目录准备 `backend/.env`，按[项目运行手册](../README.md#部署真实房间试点)填写实例配置。生成试点专用密钥并填入 `ZBZS_DOUYINLIVE_API_KEY`。同机地址继续使用配置样例中的 `http://127.0.0.1:1088` 和 `ws://127.0.0.1:1088`。

[Compose 配置](../deploy/douyinlive.compose.yaml)固定发布镜像摘要，只将下游的 1088 端口映射到宿主机回环地址，并把该密钥传给服务的 `APP_API_KEY`。使用 Docker Engine 28 或更新版本落实回环端口隔离。启动前确认宿主机的 1088 端口空闲。在未设置同名环境变量的终端执行，以实例文件中的密钥为准。 [镜像发布摘要](https://github.com/jwwsjlm/douyinLive/releases/tag/v2.3.2) · [Docker 端口发布](https://docs.docker.com/engine/network/port-publishing/) · [Compose 变量优先级](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/)

```powershell
docker compose --env-file .\backend\.env -f .\deploy\douyinlive.compose.yaml config --quiet
docker compose --env-file .\backend\.env -f .\deploy\douyinlive.compose.yaml up -d
docker compose --env-file .\backend\.env -f .\deploy\douyinlive.compose.yaml ps
```

若已在隔离的 Windows 主机运行独立程序，从官方发布页获取匹配架构的 ZIP，核对 SHA-256，再用 `douyinLive.exe --version` 查看标签和提交。用发布包的配置模板填入本实例的 `api.key`，保留 `/ws` 路径，通过 `--config` 指向实例配置。原版程序会监听所有网卡，端口占用时可能换到后续端口。通过隔离网络或现有防火墙把访问范围限定到试点后端，并按实际监听端口填写两个下游地址。 [Windows 发布包和校验值](https://github.com/jwwsjlm/douyinLive/releases/expanded_assets/v2.3.2) · [监听实现](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/internal/server/app.go#L220-L244)

## 核对版本、密钥和评论能力

在 `backend` 进入已安装运行依赖的环境后执行。

```powershell
& .\.venv\Scripts\python.exe -m app.launch --env-file .env check --probe-source
```

成功时 JSON 中的 `source_probe.status` 为 `ready`，`tag` 为 `v2.3.2`，进程退出码为 0。检查在同一个 5 秒时限内核对受保护的健康和能力接口、评论消息类型、Bearer 认证及 `ZBZS_DOUYINLIVE_WS_URL` 的实际入口。对该地址的空房间路径发送升级请求，匿名应答 401，携带正确密钥的应答 400。下游在获取直播间前返回，授权房间握手和实际评论由现场预检及影子场次验收。[douyinLive HTTP 接口](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/docs/http-api.md) · [固定版本 WebSocket 处理](https://github.com/jwwsjlm/douyinLive/blob/v2.3.2/internal/server/app.go#L264-L295)

| 返回状态 | 核对位置 |
| --- | --- |
| `not_configured` | 补齐下游 HTTP、WebSocket 和密钥配置 |
| `unreachable` | 核对服务进程、实际端口与网络连接 |
| `credentials_rejected` | 核对后端配置和评论服务使用同一实例密钥 |
| `unexpected_response` | 核对 HTTP 地址是否指向评论服务上的 API |
| `unsupported_build` | 确认进程使用已核准的 v2.3.2 发布包或固定镜像 |
| `auth_not_enforced` | 设置评论服务的 API 密钥，重启后复查 |
| `unsupported_capabilities` | 核对评论类型、标准 WebSocket 路径和 Bearer 认证配置 |
| `websocket_unreachable` | 核对 `ZBZS_DOUYINLIVE_WS_URL` 的主机、端口和 TLS 连接，检查是否超过总时限 |
| `websocket_route_unavailable` | 核对实际 WebSocket 路径和代理转发，保持地址直达服务入口 |
| `websocket_credentials_rejected` | 核对该 WebSocket 入口接受相同密钥，代理转发 `Authorization` |

通过后按[项目运行手册](../README.md#部署真实房间试点)迁移并启动后端，再核对[已授权房间的评论](field-acceptance.zh-CN.md#1-核对评论源)。

## 本机发布包检查记录

Windows x64 临时实例使用官方 `v2.3.2` ZIP，SHA-256 与发布页一致。可执行文件报告提交 `3b0c44876c2a`。`/health` 返回 200，匿名访问能力接口返回 401，项目 `check --probe-source` 使用正确密钥时返回 `ready`，更换为错误密钥时返回 `credentials_rejected`。检查使用临时空闲端口，并于结束时回收验证进程。真实房间的评论、时间字段和观众端听音按现场流程验证。[官方发布包与校验值](https://github.com/jwwsjlm/douyinLive/releases/expanded_assets/v2.3.2)

保持官方实例的 HTTP 设置正确，分别将 WebSocket 地址指向错误路径和关闭的端口，预检返回对应的失败状态及退出码 2。恢复地址后通过服务级检查。
