# Windows 上的 HTTPS 和 WSS 入口

[Caddyfile](../deploy/Caddyfile) 将一个公网域名的完整站点转发到同一台主机的 FastAPI。Web 页面、静态文件、`/api/v1/live` 和设备 WebSocket 使用同一域名，路径和 `Authorization` 由反向代理传给应用。Caddy 自动处理 WebSocket 升级。应用继续校验账号、工作区和设备权限。 [Caddy 反向代理](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

## 部署前提

- 准备一个公开 DNS 域名，将 A 记录和启用时的 AAAA 记录指向实际公网入口。外部 TCP 80 和 443 应能到达 Caddy，供自动签发证书和 HTTP 跳转使用。
- Caddy 可绑定这两个端口，并能访问证书签发服务。运行账号可写且持久保存 Caddy 数据目录。域名、端口与证书签发的前提见 [Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https#overview)。
- 公网流量进入 Caddy。FastAPI 监听 `127.0.0.1:8010`，PostgreSQL 和 douyinLive 下游留在回环或受控私网。

## 启动与检查

先按[后端部署说明](../README.md#部署真实房间试点)迁移并启动服务，等待后端启动器显示就绪。

在第二个 PowerShell 窗口进入项目根目录，使官方 Caddy v2 的 `caddy.exe` 可用。若使用独立二进制文件，也可以将下面的 `$caddy` 改为它的绝对路径。将 `live.example.com` 换为已经配置 DNS 的实际主机名。`ZBZS_PUBLIC_ADDRESS` 使用主机名，`ZBZS_EDGE_UPSTREAM` 默认指向 `127.0.0.1:8010`。 [Caddy 二进制安装](https://caddyserver.com/docs/install#static-binaries)

```powershell
$caddy = (Get-Command caddy.exe -ErrorAction Stop).Source
$caddyConfig = (Resolve-Path '.\deploy\Caddyfile').Path
$env:ZBZS_PUBLIC_ADDRESS = 'live.example.com'
$env:ZBZS_EDGE_UPSTREAM = '127.0.0.1:8010'
& $caddy version
& $caddy adapt --config $caddyConfig --adapter caddyfile --pretty
& $caddy validate --config $caddyConfig --adapter caddyfile
& $caddy run --config $caddyConfig --adapter caddyfile
```

每条命令成功后再执行下一条。`adapt` 展开变量并解析为 JSON，`validate` 核验可用配置，`run` 在前台启动 Caddy。配置关闭 Caddy 管理接口且未启用站点访问日志。更新配置时先校验，再在维护窗口按 Ctrl+C 停止当前 Caddy 并重新启动。 [Caddy 命令行](https://caddyserver.com/docs/command-line) · [Caddy 管理接口](https://caddyserver.com/docs/caddyfile/options#admin)

在能够访问实际域名的客户端检查 HTTP 跳转和 HTTPS 就绪状态。以下示例假定同一 PowerShell 中已设置 `ZBZS_PUBLIC_ADDRESS`。

```powershell
$origin = "https://$env:ZBZS_PUBLIC_ADDRESS"
curl.exe --silent --show-error --head "http://$env:ZBZS_PUBLIC_ADDRESS/"
curl.exe --fail --silent --show-error "$origin/readyz"
```

确认 HTTP 返回 HTTPS 跳转，HTTPS 就绪接口返回 200。在浏览器打开 `https://live.example.com`，用相应平台或商户账号验证登录及数据界面。Caddy 会从公网响应移除启动器内用的 `X-ZBZS-Launch-ID`，本机启动器通过回环检查原始 `/readyz`。

网页入口、脚本及样式返回 `Cache-Control: no-cache`，浏览器再次访问时使用 ETag 或修改时间核对版本，可复用 `304` 响应。第一次从此前未设置此策略的版本升级时，已缓存旧脚本的浏览器可按一次 Ctrl+F5，再验证登录和数据界面。

## Android 服务地址与验收

发布方将实际站点 HTTPS 根地址传给 Android 发布构建。站点使用协议、域名和需要时的端口。Gradle 属性 `zbzs.serviceOrigin` 优先于环境变量 `ZBZS_ANDROID_ORIGIN`。

```powershell
$env:ZBZS_ANDROID_ORIGIN = 'https://live.example.com'
cd android
.\gradlew.bat :app:verifyReleaseServiceOrigin
```

在项目根目录以同一 PowerShell 执行上面的步骤。正式版准备时也会自动运行地址校验。若 Gradle 属性已写成空值，先填入实际地址或删除该项，再使用环境变量。

正式版连接已配置的站点，登录页只收集商户账号和密码。应用据此构造同域 HTTPS API、私有音频和 WSS 设备通道地址。旧版安装若保存了其他站点的会话，升级后需要重新登录。调试版仍可在登录页调整服务地址。

在目标 Android 设备上使用匹配该域名、系统可验证的证书链。遇到证书警告时先核对服务器名、证书链、有效期与设备时间，修复后再试。保留浏览器与 Android 的证书校验。

商户登录后验证设备登记及在线上报，管理员可在 Web「运行诊断」查看同一设备的状态。用已获准的场次分别核对 WSS 接收、鉴权音频下载、Android USB 送音和独立观众听音，按[现场联调与验收](field-acceptance.zh-CN.md)记录结果。

## 本机网关回归

在 `backend` 使用安装了开发依赖的虚拟环境运行。指定已核验或已安装的 Caddy 可执行文件。测试使用临时 SQLite、回环端口和仅供测试客户端信任的临时证书，在同一 HTTPS 入口检查登录和令牌续期，在 WSS 校验设备连接和回执，并核对 WAV 文件的鉴权与散列。

```powershell
$env:ZBZS_TEST_CADDY = (Get-Command caddy.exe -ErrorAction Stop).Source
& .\.venv\Scripts\python.exe -m pytest -q tests/test_gateway_smoke.py
```

普通测试运行时可省略 `ZBZS_TEST_CADDY`。网关回归会自行启动并停止使用临时配置的 API 和 Caddy。SQLite 联调中，HTTP 写操作和设备通道更新会先取得写入锁，再读取和更新业务状态。正式试点使用 PostgreSQL 的事务和行锁。真实域名签发、目标手机证书链及观众侧听音分别验收。
