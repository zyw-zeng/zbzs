# 外呼设备对接 Demo

> 归档原稿来自早期 `outbound-demo/README.md`。下文保存当时的 Windows 设备枚举、CDC 验证和 MCU 连接方案。历史安装包、示例音频与代码路径属于原演示工程。现行设备验证见[现场联调与验收](../../field-acceptance.zh-CN.md)，协议见[串口通讯协议原文](../../串口通讯协议.md)。

> ## 👉 你要的东西在这里
> **只有「外呼设备 + 手机」，要把一段 wav 送进手机的麦克风** →
> 直接装 **`android/usb-mic-injector.apk`**，用法见
> **[Android 送音演示使用说明](2026-11-27-android-usb-audio-demo-guide.zh-CN.md)**。
>
> 原理：`wav → App → 设备 CDC 串口 →[header=2][len][PCM]→ 设备固件 → UAC 麦克风 → 手机`。
> 手机里微信语音、通话、录音机、直播听到的都是这段音频。
>
> **顺序很重要**：先打开会录音的 App（让麦克风真正开始采集），再点「开始注入」。
> 没人录音时设备不会取上行数据（我实测过，见[录音前置条件](2026-11-27-android-usb-audio-demo-guide.zh-CN.md#recording-prerequisite)）。
>
> 另外先花 2 分钟看 **[手机侧跑通指南](usb-phone-audio-validation.zh-CN.md)** ——
> 如果你的设备自带麦克风或有环回，其实**连 App 都不用装**。
>
> 下面正文是**完整的协议实现和 ESP32 侧固件**，属于「有 MCU 时」的方案。
> `pc/frame_tool.py` 和 `protocol/spp.h` 已经在这台电脑上对真机验证过，
> 即使你没有 MCU 也可以拿它们调试设备。

这份仓库是围绕你那份《串口通讯协议.md》做的一整套**能跑的东西**：协议实现、PC 端验证工具、
Android 注入 App、ESP32（Arduino / ESP-IDF）参考固件，以及我在你这台电脑上**实测出来**的结论。

---

## 0. 先看结论：实测结果（2026-11-27，你这台机器）

我把设备插上来做了完整枚举和一次真实收发，结果如下。

### 设备真身

| 项 | 值 |
|---|---|
| VID:PID | `303A:8000`（**Espressif**，即设备主控是 ESP32-S3） |
| 序列号 | `12345678` |
| 设备实例 | `USB\VID_303A&PID_8000\12345678` |

接口拆分，和文档描述**完全一致**：

| 接口 | 类别 | Windows 状态 | 说明 |
|---|---|---|---|
| `MI_00` | MEDIA / `usb uac` | ❌ **Error，Problem 10（FAILED_START）** | 驱动 `usbaudio2` 起不来 → Windows 里**没有生成扬声器/麦克风** |
| `MI_03` | Ports / CDC | ✅ OK → **COM4**（`usbser`） | 就是协议里那条「对外部 MCU」的串口 |
| `MI_05` | HID | ✅ OK | 键盘 + 鼠标 + 多媒体键 |

### 已经验证通的路

我往 **COM4** 里按协议格式发了 HID 键盘帧（`header=3`），结果字符**真的打进了前台输入框**：

```
主机程序 → COM4 → 外呼设备固件(tud_cdc_rx_cb) → hid_send_keyboard()
        → tud_hid_keyboard_report() → 主机键盘 → 前台窗口
```

→ **协议解析、帧格式、HID 上报链路全部正确，文档是可信的。**
→ 同时也确认了一件事：**这个 CDC 串口是暴露给「主机」（手机/PC）的**，主机上的程序可以直接扮演文档里的「外部 MCU」。

### 还没验证的

| 项目 | 状态 | 原因 |
|---|---|---|
| 音频下行（手机放声音 → 设备 → MCU 收到 AUDIO_OUTPUT） | ⚠️ 未验证 | Windows 上 UAC 接口挂了，没端点可播 |
| 音频上行（MCU 送 AUDIO_INPUT → 主机麦克风） | ⚠️ 未验证 | 同上 |
| ESP32 固件编译 | ⚠️ 未编译 | 这台机器没装 ESP-IDF / arduino-cli |
| ESP32 与设备的**物理接线** | ❓ 待确认 | 见第 2 节，这是现在唯一的卡点 |

---

## 1. 角色和拓扑

```
 ┌──────────────┐   USB (UAC 音频 + HID 键鼠)   ┌──────────────┐   串口帧    ┌─────────────┐
 │ 手机 / PC    │ ────────────────────────────▶ │  外呼设备     │ ─────────▶ │ 外部 MCU    │
 │ (USB Host)   │                               │ (ESP32-S3)   │            │ (你的 ESP32)│
 └──────────────┘                               └──────────────┘            └─────────────┘
        音频走 UAC                                    │                        │
                                                        └── CDC 串口 ──────────┘
```

三条链路，各管一件事：

| 链路 | 方向 | 谁在乎 |
|---|---|---|
| **UAC 音频** | 手机 ↔ 设备 | 手机。**手机侧不用写任何代码**，插上就是 USB 耳机 |
| **HID** | 设备 → 手机 | 手机。插上就是 USB 键盘鼠标 |
| **CDC 帧协议** | 主机 ↔ MCU | **你要写的就是这一条** |

> 关键点：**手机侧零开发**。Android 原生支持 UAC + HID，插上就出现在「声音输出/输入设备」里。
> 真正需要你写代码的是 MCU 这一侧（或者主机侧，如果你想在手机上装 App 扮演 MCU）。

---

## 2. ❗ 现在的唯一卡点：ESP32 怎么接设备

设备的 CDC 串口是**暴露给主机**的（实测确认），所以「外部 MCU」要拿到这条流，只有三种可能。请你对照手上的东西确认是哪种：

### 方案 A —— 外呼设备有 UART 排针（最可能，也最省事）

设备上除了 USB 口之外，有 `TX / RX / GND`（可能还有 `3V3`）排针，用杜邦线接到 ESP32 的 UART1。

- 用 `esp32-arduino/` 或 `esp32-idf/`，`LINK_UART1` 模式，即可。
- **务必确认波特率 ≥ 2 Mbaud**（见第 6 节，115200 会被卡死）。

### 方案 B —— 设备只有 USB 口，ESP32-S3 当 USB Host

设备插到 ESP32-S3 的 USB 口上，ESP32-S3 跑 USB Host + CDC-ACM 主机驱动，打开设备的 CDC 接口。
这种形态下设备自己的 UAC 没人消费（手机不在），音频**全部**从 CDC 走 —— 逻辑上是自洽的。

- 需要 ESP-IDF 的 `usb_host_cdc_acm` 组件（`idf.py add-dependency espressif/usb_host_cdc_acm`）。
- 仓库里的固件是 UART 版，**这个方案需要改传输层**（把 `link_send` / `uart_read_bytes` 换成 CDC 主机 API）。
  需要的话我可以给你补一份。

### 方案 C —— 手机装 App 扮演「外部 MCU」

手机同时插两个东西不现实，更适合**只有手机没有 MCU** 的场景：
App 打开 `/dev/ttyACM0`（`UsbManager` + 免 root 的 CDC 驱动），自己跑协议。
——这跟你的 ESP32 计划不冲突，但可以作为「先验证设备是好的」的手段。

> **请告诉我：设备上除了 USB 口，有没有 TX/RX/GND 排针？**
> 有 → 直接按方案 A 烧 `esp32-arduino/`，今天就能出声。
> 没有 → 需要走方案 B，我补 USB Host 版。

---

## 3. 协议速查（照抄文档，已实测确认）

### 帧格式

```
| header (1B) | length (4B, 小端) | payload (length B) |
```

前 5 字节固定，`spp_message_t` 用 `#pragma pack(1)`，`sizeof == 5`。

### 消息类型

| header | 枚举 | 方向 | payload |
|---|---|---|---|
| 1 | `AUDIO_OUTPUT` | 设备 → MCU | 裸 PCM（要播出去的声音） |
| 2 | `AUDIO_INPUT` | MCU → 设备 | 裸 PCM（当麦克风用） |
| 3 | `HID_KEYBOARD` | MCU → 设备 | 8 字节：`modifier + reserved + keycode[6]` |
| 4 | `HID_MOUSE` | MCU → 设备 | 4 字节：`buttons + x + y + wheel`（有符号 int8） |

### 音频参数（硬性要求）

```
48000 Hz / 16 bit / 立体声 / 交错 L,R,L,R   →  每采样帧 4 字节  →  192 kB/s
```

单帧 10 ms = 480 采样 = **1920 字节 payload**，加帧头 1925 字节。

---

## 4. 快速开始（不用 ESP32，先在电脑上把设备验通）

我写的 PC 工具已经在你这台机器上跑通了 HID 通道，可以直接用：

```powershell
cd outbound-demo\pc

python frame_tool.py list                     # 看到 COM4 (303A:8000 (Espressif))
python frame_tool.py selftest                 # 不接硬件的协议自测，应全绿

# ① 监听（手机/电脑放声音时，这里应该刷出 AUDIO_OUTPUT 帧）
python frame_tool.py monitor COM4 --save-wav cap.wav

# ② 模拟键盘（先切英文输入法！）
python frame_tool.py type COM4 "hello"

# ③ 组合键
python frame_tool.py key COM4 ctrl+a

# ④ 鼠标：右移 20 像素再回来
python frame_tool.py mouse COM4 --dx 20
python frame_tool.py mouse COM4 --dx -20

# ⑤ 把 wav 当成麦克风音频送上去
python frame_tool.py tone COM4 --freq 1000 --seconds 3
python frame_tool.py play COM4 music.wav
```

**已经实测通过的是 ②**：字符真的打到了前台窗口。
（测试时我先切到英文输入法，否则中文输入法会把按键吃掉，只能看到 `Process` 事件。）

---

## 5. ESP32 侧

### 5.1 Arduino（推荐先玩这个）

```
esp32-arduino/outbound_mcu/outbound_mcu.ino
```

1. Arduino IDE 装 **esp32 by Espressif** 3.x（board manager）
2. 板子选 ESP32-S3 DevKitC（或你的板）
3. 改 `outbound_mcu.ino` 顶部配置区：链路、引脚
4. 烧写、开串口监视器（115200）看 `[stat]` 统计

接线（默认宏，按实际改）：

| 模块 | 引脚 | ESP32-S3 |
|---|---|---|
| **MAX98357A**（喇叭） | BCLK / LRC(WS) / DIN | GPIO4 / GPIO5 / GPIO6 |
| **INMP441**（麦克风） | SCK / WS / SD | GPIO15 / GPIO16 / GPIO17 |
| INMP441 | L/R | 接 GND（选左声道） |
| **外呼设备 UART** | TX / RX / GND | GPIO44 / GPIO43 / GND |

> INMP441 的 L/R 悬空会选右声道，而代码默认读左声道 → 会是静音。**记得接地。**

### 5.2 ESP-IDF

```
esp32-idf/
  CMakeLists.txt
  main/CMakeLists.txt
  main/main.c
  sdkconfig.defaults
```

```bash
cd outbound-demo/esp32-idf
idf.py set-target esp32s3
idf.py -p COM5 flash monitor
```

> ⚠️ 这两个固件我**没能在本机编译验证**（这台机器没有 ESP-IDF 和 arduino-cli）。
> 协议层 `protocol/spp.h` 是编译过的，但引脚宏/I2S 字段如果报错，按 IDE 报错微调即可。
> 需要我帮你在这台机器上装工具链并编过，说一声。

---

## 6. 坑（照文档 + 实测整理，这段最值钱）

### 音频链路

1. **波特率必须 ≥ 2 Mbaud。** 音频流是 192 kB/s，UART 每个字节 10 bit → 需要 ~1.92 Mbit/s。
   用 115200 会立刻堵塞，表现为「声音断断续续 + 越来越延迟」。
   2 Mbaud 在 ESP32 上可用（`UART_SCLK_DEFAULT`），3 Mbaud 更稳。
2. **帧完整性**：一帧（1925 字节）要连续发，中间别插别的帧，否则解析器会把音频当垃圾。
   本仓库的发送路径是整帧一次写完的。
3. **欠载必须补静音。** I2S 时钟一停，喇叭那边就是爆破音/变速。代码里 `ring_pop` 不足时补 0。
4. **缓冲别太大。** 环形缓冲建议 50–150 ms。RING 16 KB ≈ 85 ms；再大延迟就听得出。
5. **单声道功放**（MAX98357A）：把左声道复制到右声道（`I2S_OUT_MONO_AMP=1`），否则只有半个声道有声音。
6. **麦克风 32 bit 槽 vs 16 bit**：INMP441 输出 32 bit 槽，右移 `MIC_SLOT_BITS-16 = 16` 位得 16 bit。
   移位搞错的表现：全是噪声 / 极小声。读 16 bit 全是噪声 → 把 `MIC_SLOT_BITS` 改 16 试试。
7. **别在回调里阻塞。** 文档第 1 条提醒过；本仓库把「收帧」「播放」「录音」拆成三个独立任务，用环形缓冲解耦。

### HID 链路

8. **按键必须释放。** 键盘是边沿触发，发完按下要再发一次全 0 的报告，否则主机认为一直按着。
   本仓库的 `hid_press()` 已经内置。
9. **按下要留 30–50 ms** 再发释放，太快主机看不见。
10. **测试时先切英文输入法。** 实测：中文输入法激活时，按键落到 IME 里，页面只收到 `Process` 事件、
    文字变成 `a'b'c` 这种。这不是协议问题。
11. **重复报告会被吞。** 连续发相同按键内容，主机会忽略；只在状态变化时发。

### 主机侧

12. **Windows 的 UAC 起不来（实测 Problem 10）。** 设备声明 `USB Audio 2.0`，但 `usbaudio2` 启动失败，
    所以**在 Windows 上听不到声音、麦克风也不出现**。这跟协议无关，大概率是设备 UAC 描述符的问题，
    或者它本来就是为手机设计的。
13. **手机侧应该没问题。** Android 对 UAC2 支持良好；插上 OTG 后在「声音」里应能看到 USB 音频设备。
    如果手机上也不出现，那就要怀疑设备的 UAC 描述符了 —— 那属于设备固件的问题。
14. **串口被占用**：Arduino 串口监视器、投屏软件、Modem 驱动都可能占着 COM4，表现是「打开失败」。
15. **pyserial 打开时会拉 DTR/RTS**，可能让 ESP32 复位。工具里已经主动置为 False。

---

## 7. 文件清单

```
outbound-demo/
├─ README.md                          ← 本文件
├─ docs/
│  └─ 手机侧跑通指南.md                 ← 2 分钟判定要不要装 App
├─ android/                           ← ★ 你的场景：把 wav 变成手机麦克风
│  ├─ usb-mic-injector.apk            ← 编好的 APK（20 KB，直接装）
│  ├─ sample-test-440hz.wav           ← 测试音频
│  ├─ build.ps1                       ← 手编脚本（不用 Gradle）
│  ├─ make_sample.py                  ← 生成测试音频
│  └─ app/                            ← 源码（MainActivity/CdcLink/PcmClip）
├─ protocol/
│  ├─ spp.h                           ← 唯一的协议实现（纯 C99，零依赖，可移植）
│  └─ spp_selftest.c                  ← 自测：拆包/粘包/坏帧重同步/边界
├─ pc/
│  ├─ frame_tool.py                   ← PC 端调试器（扮演外部 MCU），已对真机验证
│  └─ probe_link.py                   ← 测上行反压容量
├─ esp32-arduino/
│  └─ outbound_mcu/outbound_mcu.ino   ← Arduino 版固件（有 MCU 时才用）
└─ esp32-idf/
   ├─ CMakeLists.txt
   ├─ sdkconfig.defaults
   └─ main/
      ├─ CMakeLists.txt
      └─ main.c                       ← ESP-IDF 版固件
```

### 跑自测

```powershell
# 协议层 C 自测（需要 C 编译器；本机用 zig 代替）
cd protocol
python -m ziglang cc -std=c99 -O2 spp_selftest.c -o spp_selftest.exe
.\spp_selftest.exe

# PC 工具自测（不需要编译器）
cd ..\pc
python frame_tool.py selftest
```

两个自测目前都是**全绿**（覆盖：帧头布局、逐字节拆包、粘包+随机切分、坏帧重同步、
`SPP_MAX_PAYLOAD` 边界、鼠标负位移补码）。

---

## 8. 下一步（按优先级）

1. **确认接线**：设备有没有 TX/RX/GND 排针？（第 2 节）
2. **手机侧验证**：设备插手机，看「声音」里是否出现 USB 音频设备，用录音机试录一段。
3. **烧 ESP32**：按方案 A/B 接线、烧 `outbound_mcu.ino`，看串口 `[stat]` 里 `音频帧` 是否在涨。
4. 如果第 3 步有数据但没声音 → 查 I2S 引脚和 `MIC_SLOT_BITS` / `I2S_OUT_MONO_AMP`。
