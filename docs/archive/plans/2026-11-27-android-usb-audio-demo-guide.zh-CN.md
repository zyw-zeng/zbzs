# USB 麦克风注入器（Android APK）

> 归档原稿来自早期 `outbound-demo/android/README.md`。这里的 APK、示例音频和编译命令适用于原演示工程。参见[早期设备对接设计和验证记录](2026-11-27-outbound-device-usb-validation.zh-CN.md)与[现行 Android 使用说明](../../../android/README.md)。

把**一段 wav 文件**通过外呼设备的 CDC 串口送进去，让它变成**手机的麦克风输入**。
手机里任何用「USB 麦克风」的 App（微信语音、通话、录音机、直播）听到的都会是这段音频。

```
wav 文件 → 本 App → 设备 CDC 串口 → 设备固件 → UAC 麦克风 → 手机
                       [header=2][len][PCM 48k/16bit/立体声]
```

---

## 安装

1. 把 `usb-mic-injector.apk` 传到手机（微信文件传输 / 数据线 / 网盘都行）
2. 手机上点开安装，允许「安装未知来源应用」
3. 装好桌面上叫「USB 麦克风注入器」

> 这个 APK 用调试证书签名，只能自己装，不能上架。大小 20 KB，minSdk 21（Android 5.0+）。

---

## 使用（顺序很重要）

1. **插上外呼设备**（USB-C 数据线，不是充电线）。App 会显示识别到的设备 `VID/PID`。
2. **① 选择音频文件** → 挑 `sample-test-440hz.wav`（仓库里自带，440Hz「嘀——」）
3. **② 连接设备** → 弹出 USB 权限，点「允许」
4. **先打开会录音的 App**（录音机 / 微信语音 / 通话），让麦克风真正开始采集
5. **③ 开始注入麦克风**

然后那个录音 App 里应该就能录到这段音频。

<a name="recording-prerequisite"></a>

### ❗ 为什么必须「先开录音」

外呼设备只在**主机真的在采集麦克风**时才会去串口里取上行音频（固件里走 `input_cb`）。
没人录音时，设备的接收缓冲很快塞满，写入会被反压。

我在电脑上实测过这个现象：

| 条件 | 结果 |
|---|---|
| 没有 App 在录音 | 上行写 768 字节就开始卡死，持续只有 **5.6 kB/s**（满速需要 192 kB/s） |
| 有人真的在录音 | 通道才通 |

App 里做了正确处理：**写不动就丢帧**，绝不阻塞（界面上的「丢弃」计数会涨）。
如果你看到「全在丢帧」，就是第 4 步没做。

---

## 排查

| 现象 | 原因 / 处理 |
|---|---|
| App 说「没找到带 CDC 串口的设备」 | 线是充电线 / 手机没开 OTG / 没插稳。换线、到设置里打开 OTG 再试 |
| 弹不出 USB 权限 | 有些 ROM 把权限弹窗吞了；拔了重插，或到「设置 → 应用 → USB 麦克风注入器 → 权限」看一眼 |
| 打开失败：claimInterface 失败 | 设备的 CDC 接口被别的 App 占着（比如串口调试工具），杀掉重试 |
| 全在丢帧、声音出不来 | 没有 App 在录音 —— 先开录音机/通话 |
| 录到了但是杂音/变调 | 文件采样率不是 48k 且重采样效果差，或源文件本身是变调音频。用 48k wav 最稳 |
| 选 mp3 时提示「不是标准 wav」 | 本 App 只吃 PCM wav。先在电脑上转：<br>`ffmpeg -i in.mp3 -ar 48000 -ac 2 -sample_fmt s16 out.wav` |
| 注入时切到别的 App 就没声了 | Activity 被系统回收。别锁屏、别清后台；长时间通话建议插着电 |

---

## 代码结构

```
android/
├─ usb-mic-injector.apk        ← 编好的安装包
├─ sample-test-440hz.wav       ← 测试音频
├─ build.ps1                   ← 手编脚本（不用 Gradle）
├─ make_sample.py              ← 生成测试音频
└─ app/
   ├─ AndroidManifest.xml
   └─ java/com/example/usbmic/
      ├─ MainActivity.java     ← 界面 + 注入节奏（10ms 一帧）
      ├─ CdcLink.java          ← 直接操作 CDC-ACM，零第三方库
      └─ PcmClip.java          ← wav 解析 + 重采样 → 48k/16bit/立体声
```

关键实现点：

- **不用 Gradle / androidx**：只用 Android SDK 自带的 `aapt2 / javac / d8 / zipalign / apksigner`，
  所以没有几百 MB 依赖，20 KB 就完事。
- **CDC 直接手写**：`UsbManager.openDevice` → `claimInterface(force=true)`（踢开内核 cdc_acm 驱动）
  → `SET_LINE_CODING` → `bulkTransfer` 写帧。
- **实时节奏**：`System.nanoTime()` 对齐 10ms 一帧，落后就重新对时，不会越积越慢。
- **反压处理**：`bulkTransfer` 失败只计数丢帧，不重试不阻塞。

### 重新编译

```powershell
cd outbound-demo\android
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

产物：`usb-mic-injector.apk`（会重新生成调试签名 `debug.keystore`）。

依赖：JDK 17 + Android SDK（build-tools / platform）。
