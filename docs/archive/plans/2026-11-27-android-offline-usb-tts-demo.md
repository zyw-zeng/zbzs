# Android 离线 USB-TTS Demo 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans (recommended) to implement this plan task-by-task.

**Goal:** 创建一个无需联网即可在 Android 手机上运行的离线闭环 Demo，模拟弹幕，生成本地回复和音频，并通过 USB CDC 按串口协议发送给 MCU，未连接硬件时使用回环传输。

**Architecture:** 原生 Android Java 工程。Android App 本地运行回复规则和系统离线 TTS，音频统一转换为 48 kHz、16 位、双声道 PCM，按 header + little-endian length + PCM 分帧发送。USB 端使用 CDC bulk OUT，未授权或未连接设备时切换到 LoopbackTransport。

**Tech Stack:** Android SDK、Java、TextToSpeech、UsbManager、USB CDC bulk transfer。禁止联网权限和第三方运行时依赖。

**Spec:** 用户请求：先实现无需联网、可在 Android 手机上运行的 USB-TTS 闭环 Demo。协议来源为用户提供的《串口通讯协议.md》。

## Global Constraints

- 不接入抖音、后端、LLM 或任何网络服务。
- Demo 必须支持无硬件回环运行，并清晰显示当前传输模式。
- PCM 目标格式固定为 48 kHz、16 位、双声道。
- AUDIO_OUTPUT 使用 header 值 1，长度字段使用小端序 uint32。
- 不修改现有 backend/frontend 文件，保留当前工作区已有变更。
- 不执行完整 Android 打包构建，使用轻量核心测试和静态检查验证。

## Review Focus

- 关键字回复应在离线状态下稳定工作，空评论也要有默认回复。
- WAV 音频输入应处理常见 mono/stereo、不同采样率并输出固定 PCM。
- CDC 发送失败不能造成 UI 崩溃，必须显示失败状态并允许回环重试。
- USB 权限、设备拔出、无 CDC OUT 端点时必须有可读错误。
- 回环模式必须仍然验证协议分帧，而不是直接跳过编码。

### Task 1: Android 工程和离线核心

**Files:**
- Create: android-offline-demo/settings.gradle
- Create: android-offline-demo/build.gradle
- Create: android-offline-demo/gradle.properties
- Create: android-offline-demo/app/build.gradle
- Create: android-offline-demo/app/src/main/AndroidManifest.xml
- Create: android-offline-demo/app/src/main/java/com/weeple/offlinedemo/PcmProtocol.java
- Create: android-offline-demo/app/src/main/java/com/weeple/offlinedemo/OfflineReplyEngine.java
- Create: android-offline-demo/app/src/main/java/com/weeple/offlinedemo/PcmAudio.java
- Create: android-offline-demo/tools/OfflineCoreTest.java
- Create: android-offline-demo/tools/run-core-tests.ps1

**Interfaces:**
- PcmProtocol.encodeFrame(int header, byte[] pcm) returns one protocol frame.
- PcmProtocol.splitIntoFrames(byte[] pcm, int payloadSize) returns ordered frames.
- OfflineReplyEngine.replyFor(String nickname, String comment) returns a reply object with display text.
- PcmAudio.fromWav(byte[] wav) returns target-format PCM bytes, with tone fallback in the Activity.

- [ ] Write and run a failing core test for little-endian framing, frame splitting, keyword replies, empty comments, and WAV conversion.
- [ ] Implement the smallest pure Java core to make the test pass.
- [ ] Add the Android project configuration and manifest without INTERNET permission.
- [ ] Run run-core-tests.ps1 and a source-level manifest check.
- [ ] Commit the task files with a detailed Chinese message.

### Task 2: Android USB and offline UI loop

**Files:**
- Create: android-offline-demo/app/src/main/java/com/weeple/offlinedemo/AudioTransport.java
- Create: android-offline-demo/app/src/main/java/com/weeple/offlinedemo/LoopbackTransport.java
- Create: android-offline-demo/app/src/main/java/com/weeple/offlinedemo/UsbCdcTransport.java
- Create: android-offline-demo/app/src/main/java/com/weeple/offlinedemo/MainActivity.java
- Create: android-offline-demo/app/src/main/res/values/strings.xml
- Create: android-offline-demo/app/src/main/res/values/themes.xml

**Interfaces:**
- AudioTransport.sendPcm(byte[] pcm) returns a result containing frame count and bytes sent.
- MainActivity exposes simulated comment input, local reply generation, TTS/tone generation, transport selection, queue status, and emergency stop.

- [ ] Add a failing source-level smoke test for the offline UI labels and transport fallback.
- [ ] Implement loopback transport using the same protocol encoder.
- [ ] Implement Android CDC permission, device selection, bulk OUT transfer, and safe fallback.
- [ ] Implement local TextToSpeech synthesis to WAV with fixed-format conversion and deterministic tone fallback.
- [ ] Implement the offline UI and status log.
- [ ] Run core tests, static source checks, and inspect the diff.
- [ ] Commit the task files with a detailed Chinese message.

### Task 3: Usage documentation

**Files:**
- Create: android-offline-demo/README.zh-CN.md

- [ ] Document Android Studio opening, offline behavior, simulator flow, USB permission flow, expected protocol frame, and current limitation that MCU firmware must route the received audio into the phone's live microphone path.
- [ ] Run final focused checks and commit the documentation.

### Final verification

- Run android-offline-demo/tools/run-core-tests.ps1.
- Run a PowerShell source check for absent INTERNET permission and expected protocol constants.
- Do not claim an APK build or physical Android/MCU verification because the requested workflow excludes a full build and no device session is available.
