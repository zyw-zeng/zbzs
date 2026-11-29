# 抖音现场联调与验收

每轮记录测试日期、代码提交、目标 Android 机型和系统、USB 设备固件、抖音开播设备、下游评论服务版本和现场人员。工作区、场次和任务 ID 可以帮助对照后台记录。保存验收材料时使用授权范围内的脱敏内容。

## 1. 核对评论源

按[运行手册](../README.md)使用实例 `.env` 迁移并启动 API 和 worker。两者共用数据库和媒体目录。目标 Android 正式版使用手机可达的 [HTTPS/WSS 入口](https-deployment.zh-CN.md)。在同一 `backend` 目录另开 PowerShell 窗口执行预检。平台授权、下游 API 密钥与工作区资格应分别对应本次试点。现场记录使用非密审批编号和内部场次 ID。

用已获准的抖音账号开播，定位批准的网页房间标识。管理员录入影子授权、商户在工作区添加对应房间后，再执行以下检查。

```powershell
$python = '.\.venv\Scripts\python.exe'
$workspace = '替换为商户账号或工作区 UUID'
$roomKey = '替换为已授权房间标识'
& $python -m app.launch --env-file .env run preflight --workspace $workspace --room-key $roomKey
& $python -m app.launch --env-file .env run preflight --workspace $workspace --room-key $roomKey --observe-seconds 20
```

首条命令读取迁移、工作区和房间授权、绑定、来源配置及 worker 心跳。第二条另行调用已授权房间的下游状态接口并观察评论。让测试观众在 20 秒窗口内发一条可识别的新评论。`source_probe=online` 表示核对到开播，`source_observation=received` 表示观察到评论。用 Android 商户账号启动影子场次，核对 HTTP 当前场次与 WebSocket 开播通知对应同一平台场次，再从最近弹幕核对实际文本与 UTC 接收时间。预检的评论样本使用时间和新鲜性字段。

获准送音后更新房间授权，并把核验所得时间字段与单位录入同一 `.env`。字段支持 `common.createTime` 或 `eventTime`，单位支持 `seconds` 或 `milliseconds`。设置 MiniMax 密钥、选中已获准音色并重新启动配置进程。在实际开启值守助播前再检查一次。

```powershell
& $python -m app.launch --env-file .env run preflight --workspace $workspace --room-key $roomKey --mode attended --observe-seconds 20
```

`fresh_comment=true` 说明观察到的事件通过当前场次和时间识别。Android USB 自检、设备送音和观众端实际听音分别验收。

## 2. 验证本机 USB

在目标机型安装现场使用的 Android 版本，以商户账号登录试点 HTTPS 地址并登记设备。使用「设备」内的离线 USB 自检。连接目标设备与 MCU，确认 USB 输出、实际路由和 UAC 麦克风回录。记录设备拔插、USB 权限、重连和回录结果。收音链路以[USB 串口协议](串口通讯协议.md)和目标固件实现为准。

## 3. 核对一条真实评论的送音链路

1. 为房间发布一条已审核的短 FAQ，记录问题和版本。首次测量选择明确匹配的问法，将模型和空闲讲解保持关闭。
2. 现场 Android 验证设备路由后启动获准的值守场次。用另一观众设备发测试评论并保持试听直播。
3. 在 Android「场次诊断」或 Web 单场「送音链路」定位此事件。核对收到评论、创建任务、开始合成、私有音频就绪、派发、设备接单、开始送音和完成回执。保留关联的事件和任务 ID、状态及时间。
4. 独立观众端确认听到对应完整语音、声音来源正确及正文与当前发布内容一致。记录收听结果及观测时间。对空闲讲解、模型辅助、场控撤回分别重复，不共用一条验收样本。

「收到评论至开始送音」使用后端接收评论到收到设备开始播放回执的时间差。观众端延迟使用独立观测记录。只有具备相应记录的样本才进入时延统计。

## 4. 验证停声

在约定的测试时段分别操作人工接管、结束场次、拔出 USB、Android 断网和评论源断开。记录现场动作时间、服务端场次状态、旧任务或租约变化、设备回执和观众端实际停声。恢复后重新发一条评论，核对旧任务没有重新播出。

## 记录项

| 项目 | 证据 |
| --- | --- |
| 开播和评论 | 平台和内部场次 ID、实际评论与 UTC 接收时间、来源字段及单位、同场与新鲜性 |
| Android USB | 机型、固件、实际 USB 路由、测试音回录和拔插结果 |
| 语音生成与送音 | 资料或 FAQ 版本、任务 ID、音频就绪时间、设备开始及完成回执 |
| 独立观众确认 | 收听设备、时间、听到的内容、延迟及完整程度 |
| 异常及恢复 | 操作、判定依据、停止和恢复时间、是否有重复播报 |

在本地模拟环境验证的链路与现场验收分别登记。现场表只填写实际观察到的结果。
