# Android 真机联调记录

日期：2026-12-06

## 环境检查

- ADB 可用：`C:\Users\z1817\AppData\Local\Android\Sdk\platform-tools\adb.exe`
- `adb devices -l` 返回空设备列表，当前没有连接 Android 真机。
- 本机存在 `Medium_Phone_API_37.0` 模拟器配置。模拟器不能验证 USB UAC、MCU 回送、抖音采音和真实通知栏操作，因此本轮不把模拟器当作真机验收设备。
- 工作区已有旧 Debug APK，时间为 2026-12-04 12:11。按本任务要求不执行 Gradle 构建，也没有使用旧 APK 代替当前代码验收。

## 已完成的代码检查

- `node --test tests/*.test.mjs`：5 项通过。
- `backend\.venv\Scripts\python.exe -m pytest tests/test_runtime.py tests/test_audio_focus_interruptions.py tests/test_operations.py -q`：15 项通过，1 条依赖弃用警告。
- `git diff --check`：通过。

服务端测试覆盖设备令牌、设备 WebSocket 的 hello/heartbeat、租约和播放回执、音频焦点中断、设备替换和场次操作。安卓代码契约检查覆盖 USB AudioTrack 输出路由、AudioRecord 回送路由、WSS 诊断字段以及通知权限拒绝后的连接阻断。

## 待真机执行的顺序

1. 连接目标 Android 手机，确认 `adb devices -l` 显示 `device`，准备目标 USB/MCU 固件和独立观众设备。
2. 安装当前 Debug APK，在系统设置中允许应用通知，登录试点商户并完成设备登记。
3. 进入设备页完成 USB 麦克风回送验证，核对输入路由、输出路由、测试音回录和拔插后的待验证状态。
4. 连接设备通道，核对通知栏出现「直播送音」通知和「本机急停」按钮，检查应用内显示的设备连接、USB 就绪和租约状态。
5. 启动影子场次和值守场次，观察 WSS 的 hello、heartbeat、sync、lease、play、playback_ack 和 route_status，对照服务端场次、任务、租约和回执记录。
6. 在通知栏点击「本机急停」，确认 AudioTrack 在 2 秒内停止、设备回送停止、当前任务收到终态回执，场次进入需要人工核对或暂停的状态。
7. 重复 USB 拔出、来电/音频焦点中断、断网、重新连接、账号停用和设备替换，确认旧场次代次与播放租约不会继续送音。

本记录不把服务端自动化测试或模拟器状态当作真机 USB、WSS 和通知栏验收结果。
