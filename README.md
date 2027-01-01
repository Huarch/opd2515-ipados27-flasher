# OPPO Pad Mini 刷 iPadOS 27 — 无损双系统刷机 Skill（OPD2515）

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0%20(MIT%20%2B%20NO%20CLAUDE)-red.svg)](LICENSE)
[![Python 3.9+ stdlib only](https://img.shields.io/badge/Python-3.9%2B%20stdlib%20only-green.svg)](#prerequisites--前置要求)

> 面向 **OPPO Pad Mini（OPD2515 / OP6548L1，骁龙 8 Gen 5 / SM8845P）** 的无损双系统刷 iPadOS 27 安全刷机工具与 Agent Skill，支持 **Android 16 ↔ iPadOS 27 脱线双系统部署**、**5 秒原子内核升级** 与 **1 分钟无损还原原厂**。

---

## 写在前面：从一台 iPod shuffle 说起

我买的第一件苹果产品，是一台小小的 iPod shuffle。

它轻得几乎没什么存在感，甚至连屏幕都没有。你只能凭手感摸着那几个简单的按键切歌，任由它在口袋里随机播放。可就是这么一个小东西，让我第一次隐约觉得，原来电子产品不必只是冷冰冰的参数堆砌，它可以被做得很克制、很体面，安静地陪你走过很长一段日常。

后来这些年，桌面上、包里的苹果设备越攒越多。谈不上什么品牌执念，大概只是单纯喜欢那种顺手、细腻、不打扰人的体验。

直到有一天，在网上看到别人给 OPPO 平板刷进了 macOS。那一刻心里突然痒了一下——手边其实并不缺设备，但还是没忍住，专门买了一台 **OPPO Pad Mini** 回来。

平心而论，OPPO 这台小平板的硬件打磨得很扎实，原厂 **ColorOS** 的动画和细节也做得很细腻；只是自带的各种捆绑软件，尤其是动辄弹出的层层权限与协议授权，总让人用着不太放心。索性趁着这股劲头动手折腾：先给它刷上了 macOS，用下来总觉得不够稳定，也不太贴合 8.8 寸小平板的习惯，于是干脆决定再试试刷进 **iPadOS**。

能点亮是一回事，能真正拿在手里顺手地用是另一回事。一路折腾下来，从触控、显示、相机对焦、功耗温控到拔线无损双系统，一点点把它磨成了现在这样一台愿意每天随手拿起来用的小平板。

有时候我会想，再往后走，也许电子产品本来就不该再有那么森严的“系统之分”了。玻璃、硅片和电池不该永远被背面的标识锁死，系统归根结底只是人和硬件沟通的语言。在那一天真正到来之前，总得有人出于纯粹的好奇，先试着把墙推开一条缝。

这个仓库和这套刷机 Skill，就是留给同样喜欢折腾的人的。如果你手里也正好有一台 OPPO Pad Mini，也喜欢亲手试探硬件的边界，欢迎拿去折腾，祝你玩得开心。

> **About this project**
> An Agent Skill and zero-dependency Python 3 safety-gated CLI suite (licensed under **[MITNC-1.0 / MIT + NO CLAUDE](LICENSE)** — MIT-style freedom for everyone except Excluded Parties under [the-shop/mitnc](https://github.com/the-shop/mitnc)) for lossless **Android ↔ iPadOS 27** untethered dual-boot setup, 5-second atomic `p17 unixnu_esp` kernel upgrades, 1-minute factory rollback, and boot diagnostics on **OPPO Pad Mini (`OPD2515` / `OP6548L1`, SM8845P)**.

---

## 我们针对 iPadOS 27 做了哪些底层优化与修复 / Key Engineering Optimizations

为了让 OPPO Pad Mini 上的 iPadOS 27 从“能开机演示”进化到“顺手、通透、低功耗、各模块都能用的日常小平板”，我们在多个底层子系统上做了数十轮实机剖析与架构级修复：

### 1. 显示观感、渲染错误修复、帧同步、OLED 真息屏与 144 Hz 触控
- **修复第三方 App 渲染错误与黑屏白块**：定位并根治 Metal-on-Vulkan / Turnip 渲染伪影（消除新装第三方应用标题栏散落黑点/小方块）、多任务卡片列表黑色背景（`w30r`/`b3a8` XR10 帧缓冲分配失败）、右滑侧栏地图组件黑屏与桌面小组件变白问题。
- **CoreImage `CI_ENABLE_MPS=0`（69.3× 提速）与 `nmb-cache-publish` 指数退避**：在 iPadOS 侧默认关闭无 ANE 模拟的 MPS CoreImage 路径（`CIBoxBlur r=25` 实机 **`578 ms → 8.3 ms`，提速 69.3×**），并将 `AdrenoMetal` 缓存发布轮询改为指数退避（`250 ms → 10 s`），空闲时减少 40× 无效目录扫描。
- **iPadOS 27 `IOMFB` 完整帧同步链路 & 电源键 OLED 真息屏/零闪白唤醒**：针对 `24A446` 内核提取并验证全部 9 个 PAC vtable 槽位，补齐 `FrameInfo` / `SwapInfo` / `RelbufInfo` 回调、120 帧 PLL 锚点与 SMMU CB3 预映射；电源键直发 BOE XN254 面板真 `SLEEP IN` / `WAKE OUT` 指令并由 `CoreBrightness` 接管首帧点亮，配合 **2.0 ms** ALS 首采样唤醒，彻底消除亮屏闪白。
- **还原 BOE XN254 OLED 通透质感、ProMotion 动态刷新率（VRR + 非 `VtHost` 30fps 影视节拍）、零轮询硬件 VBlank、真原彩、DPU SMMU 瞬态恢复与 ESD 守护**：切回干净的 8-bit BGRA sRGB 管线并按实测面板亮度点重标定 30%–80% 亮度曲线，消除背光 DMA 最高 `6.25 ms` 忙等；**Build #55–#73 新增硬件 VBlank IRQ（`dpu-hw-vblank=1`，Build #73 将 `latchTimer` 升级为 25 ms 单次安全兜底并由 `hwVblankTick` 立即取消，消除 ~750–840/s 轮询唤醒）、完整发布 `IOMFBDisplayRefresh` `[1/120s, 1/24s]` 动态刷新率区间与非 `VtHost` 稳态 30 fps（如 Telegram 贴纸/GIF）120→60 Hz 降频（`dpu-vrr=1`）、微提交 `gpu_deadline` 延迟收敛、ALS 真原彩与 `OPDControl` 实时调节（`0063`）**、恢复 `gpu deadline` 锁存兜底（`taken > 0`、`latch ov=0`），并合入 `GuangYiDing#410` DPU SMMU `SCTLR.HUPCF` 瞬态故障自愈（保持 `dir=100%, cpu=0` 直扫）与 `GuangYiDing#422` BOE XN254 `0x0a` ESD 面板守护（默认关闭可热切换）；8.85" 原生 `1680×2520 @ 2x`（`0.1484 mm/pt`，95.3% 对齐实机 iPad mini 点距）保持 1:1 像素锐利。
- **汇顶 GT9966 19 MHz 实跑 17.1 MHz SPI + 反极性死区 ~170 ms 自愈 + 亮屏 10 s ~20.3 Hz 超低功耗档与 OLED 拍频共模抑制**：自动握手验证高主频 SPI 速率（`17.1 MHz`，单帧读时 ~`1.7 ms`），触控线程提升至实时调度、切换 DMA 前 `spiT0` 真实时间戳，空闲时平滑切入与硬件锁相的低功耗空闲触控 PLL（`tear=0`，**Build #73 新增亮屏静置 10 s `kPollIdleUltra` ~`20.3 Hz` 轮询档位与弱 `approachingTouch` 双帧 OLED 噪声过滤**）；**Build #51.3–#51.5 新增反极性基线自愈算法与 HBP Rank-1 OLED 拍频共模抑制（CMR）**，彻底消除开机/亮屏时握持屏幕边缘导致的永久触控死区（如回车键区）、`fast=0` 锁死与屏幕显示拍频干扰，松手 ~170 ms 内自动恢复；同时优化 1-Euro 滤波延迟（`smoothLevel=1`）、按 8.8 寸屏调大原生 iPad 键盘比例、修复底部上滑手势与 Dock 触控，并修正顶部左右状态栏被屏幕圆角裁切的问题。

### 2. GPU 流水线、内核验签、系统守护进程排障、温控平衡与自主硬件 IFPC
- **解除单环 Adreno 829 `waitUntilScheduled` 同步死等、67 补丁 Mesa Turnip、`metal2vulkan`（`0105`–`0115`）、GMU 300 µs 自主硬件 IFPC 与 160 写 `SurfaceGenTable`**：针对单 FIFO 环 Adreno 829 移除冗余整帧 GPU 阻塞等待（`IOSurface` 调度延迟降 **7.8×**、`0.61 ms/帧`）；**Build #64–#73 升级 67 份 Mesa Turnip 补丁（新增 `turnip-b73-bo-ttl-autotune-lock-ro-ir3-cache.patch`：10 s / 64 MiB BO 缓存、80 µs/3 s `tu_autotune` 快速锁定与跨进程只读 `ir3` 着色器缓存回退）+ GMU 300 µs 自主硬件 IFPC（`gpu-ifpc-hw=1` 默认开启，提交环不再强拉 `OOB_GPU_SET`）+ `IOSurfaceID` 映射前 O(log N) 快速命中与只读 VM 区域单遍 `mBoImport` + Method 21 Flex 提交 + `0105` GLVM OpenGL ES AIR 与 `TextureSwizzleWithWrites` 修复（彻底根治 `agx-gles=1` 相机/微信/抖音闪退）、`0109` 渲染阶段 threadgroup barrier/fence、`0110`+`NativeMetalTexture.rs` 精确 Depth/Stencil 零 DRAM GMEM `m2v-memoryless`（保留 Color `RenderBox`/`SpringBoard` 可编程混合零报错）、`0111` AIR SCCP 快速路径、`0112`–`0115` 预编译 Metal 1.x / AIR 1.6 / MTLB 2.1–2.2 兼容栈（TikTok 全量 49 份 `.metallib` / 469 个着色器 100% 编译通过）+ 渲染/瓦片管线与采样器 `label` 属性透传修复、`MTLAssetUpgraderD` `targetDeviceArchitecture` 修复（0 崩溃），以及 AGX `SurfaceGenTable` 160 写解耦与多键别名晋升（`unsc=0, bad=0, cap=0, peer ovf=0, man bad=0`）**。
- **Build #67–#73 全栈系统效率、温控包络与守护进程收敛**：在 iPadOS 27 `PE_builtin_boot_args[]` 中无额外 `unixnu.toml` 字节开销地默认内置 `sched-daemon-ecore=2`（将自适应守护进程、`PacketTunnel` VPN 扩展及后台线程桶分流至 6 颗能效核）、`dpu-hw-vblank=1`、`ufs-qd=31`（UFS 4.0 31 槽并发）、**`bt_irq=3`（`GuangYiDing#412` 蓝牙 QUP2 SE6 硬件 UART 中断唤醒，静置 BT 唤醒从 `366.7/s` 降至 `9.9/s`，`-97.3%`）** 以及 4 项图形/数据保护固定参数（将 `appstore` `unixnu.toml` 启动参数从 `1018 B` 精简至 **`914 B`**）；**Build #73 同步补齐 `board.toml` ADT 内存上限属性（`kern.max_task_pmem=5120`，修复 `os_proc_available_memory()` 2 PB 溢出导致的进程缓存膨胀）、收敛无 ANE / Spotlight 25 项后台守护进程与 `biomed`/`searchd` 周期唤醒事件、加入 `SYS_THERM3`/`WLAN` 板级热点 NTC 融合与亮屏快充温控降档、消除空闲 `awdl` 1000 Hz 轮询并合入 Wi-Fi 32 包批量发送，同时将 `.csstore` 重建标记升级为单次持久化 `ls-store-rebuilt-b73`**；同步保留 `GuangYiDing#471` 内部 UFS 根挂载（`MNT_REMOVABLE=0`）。
- **根治 `SpringBoard` 卡顿、自动息屏失效、`dasd` 风暴与小组件闪退**：通过 `CommCenter-noncellular` 消除 `SpringBoard` 每秒 1 Hz `CTServerConnection` 主线程卡顿与反复重置背光空闲计时器的问题（原生自动锁屏恢复正常）；恢复 `contextstored` 彻底消除 `dasd` 18.3% CPU 的 CoreDuet 轮询风暴；恢复 `siriactionsd` 修复桌面/控制中心 `WidgetKit` `SIGTRAP` 闪退；停用无 Apple SEP 环境的 `prngseedd` 死循环。
- **内核 ARMv8 硬件 SHA-256 + 32 路分片锁 + Jetsam 死区保护**：在内核 `corecrypto_sha2` 接入叶安全 ARMv8 硬件 SHA-256 指令（`384` 条硬件指令，稳态 `830–1,000 MiB/s`），同时为 APFS/Sandbox 解锁硬件验签；将 `cs_native4k_lazy_lock` 拆分为 32 路分片锁，锁等待耗时降低 **56.5%**（`0.47 us/块`）；补齐内核 `Jetsam` 死区下限（为 `mediaplaybackd`、`airplayd`、`SBRendererService`、`assetsd` 及 `25–64 MiB` 区间 `MEMLIMIT_INACTIVE_FATAL` 守护进程抬升安全内存下限），防止 Metal/Turnip 与媒体后台服务被误杀。
- **Build #51.3–#51.4 极致流畅引擎 & YouTube AV1 硬解无跳播修复（同步上游 + 桌面壁纸修复 + 消除 3.4× GPU 195 MHz 降频陷阱）**：
  - 同步上游 UFS 并行读写/直传/缓存一致、Turnip 视口剔除/延迟管线缓存/表面锁等待（`0101`）、Metal `MTLArgumentEncoder`、Iris 视频、相机与 Wi-Fi/BT 底层演进；
  - **修复 Safari / YouTube AV1 播放中途自动跳下一个视频（Build #51.4）**：补齐 `IrisSession` / `VtHost` AV1 硬解管线属性同步与帧提交稳健性，消除 WebKit 媒体管线错误触发的提前切集；
  - 修复 iPadOS 桌面动态壁纸黑屏（将 `METAL2VULKAN_HONEST_SAMPLES` 严格限定为仅 macOS 默认开启，保留 iPadOS `supportsTextureSampleCount:4`）；
  - 恢复 `backboardd` 独立双核异步 Vulkan 编码线程（仅对渲染服务端关闭 `INLINE_ENCODE`，普通 App 保留低延迟直编）；
  - 解除插电温控误限频（`kBalanced` 对齐原厂 `43°C` 起点，`<= 39.9°C` 不限频，维持满血 `3.32 / 3.80 GHz`，保留全部 `120°C` 核心急停与高温安全上限）；
  - **彻底根治非触控/惯性滑屏/相机 30fps 的 `195 MHz` 降频陷阱**：修复开机 `gFixedGpuOpp` 被覆写回 OPP 10 的 bug，真正落到 **`OPP 13 (975 MHz)`** 交互底频（实机 1680×2520 全屏渲染+拷贝均值由 `2.52 ms` 降至 **`0.75 ms`，提速 3.4×**），非触控实打实渲染首拍直跳 `826–1100 MHz`，空闲掉频窗口放宽至 `200 ms` 防止 24/30/60 fps 帧间掉坑，惯性滑屏护航延长至 **`4.0 s`**（停滑后 `90 ms` 内回落省电，静态亮屏仍保持 `40 ms` 被动 IFPC）。

### 3. Wi-Fi、原生隔空投送（AirDrop）、蓝牙与 GPS / 地图定位
- **Wi-Fi 稳定连接与自动重连**：完成 WCN7750 固件/BDF/RegDB 管线加载，修复记住密码后需手动重连的问题，实现已知 Wi-Fi 开机自动连接，并门控高频扫描日志避免主线程干扰。
- **原生隔空投送（AirDrop / `awdl0`）与灭屏省电静默**：在 iPadOS 27 原生实现 `IO80211APIUserClient` / `IO80211P2PInterface` 与 BSD `awdl0` 接口（启动参数 `awdl=1`，配套 XNU `IOUserClient` 内存映射授权），打通 `wifip2pd` / `sharingd` 完整隔空投送栈；接入亮/灭屏联动静默逻辑，灭屏时即刻静默空闲 AWDL，正在进行的隔空投送完成后自动休眠。
- **蓝牙全栈打通与硬件中断低功耗唤醒（`bt_irq=3`）**：接通蓝牙芯片上电初始化与 `bluetoothd` UART 控制通道，支持正常扫描、配对与蓝牙外设连接；**Build #68–#69 合入 `GuangYiDing#412` QUP2 SE6 SPI 310 硬件中断唤醒并默认启用 `bt_irq=3`**，静置蓝牙线程唤醒降低 **97.3%**（`366.7 → 9.9 wakes/s`，`0` 丢中断、`0` 断路器触发）。
- **原生 App Store、Apple ID 登录、FairPlay `0xbb8` 与无损音乐栈**：集成纯源码 `AppleAuthStore`（Anisette / NAC / SAP / FairPlay 兼容与 `0056` 内核支持）、`AppleKeyStoreState` 密钥袋扩展与 `SoftwareAES` `0xbb8` 选择子修复（消除 `FairPlayCryptoUtilities.cpp:233 status == -22` 内核断言报错，支持原生 App Store 下载安装及无损音乐桥接）。
- **GPS / 地图定位**：打通 `locationd` 与 Wi-Fi 定位链路，修复系统地图无法定位的问题。

### 4. 音频（立体声扬声器 & 麦克风）与视频硬解低功耗
- **扬声器 + 麦克风按需休眠、默认「温暖人声」EQ、ADSP AudioPD 自愈与 `VtHost` 多流省电**：接入高通 ADSP / AudioReach 与 CoreAudio `IOAudio2Device`，实现清晰洪亮的立体声外放以及内置麦克风拾音/录音/FaceTime 通话；**Build #60–#67 新增实机调校的「温暖人声」默认扬声器 EQ 与响应音量曲线（`0062` 内核 sysctl 实时 1 键切换，支持 `audio-eq=stock` 还原）**、修复双扬声器立体声位宽与背景音乐独占打断，并合入 **`GuangYiDing#480` ADSP AudioPD 失效 `mapHandle` 自动清理与 `WRITE_DONE`/`READ_DONE` 异常自愈机制**（`errs=0`）；**Build #73 新增静音 `AVAudioSession` 门控、双 TFA9866 功放与 AudioReach 1.5 s 空闲休眠（`0 Hz` 空闲泵线程）、WCD9378/SoundWire 麦克风按需启停，以及 Iris4 `<=1080p60` `LOW_SVS` Corner-0 唤醒、RPMh `MM1` 总线释放提交、子 1080p 码流缓冲 13.5× 缩减（`54 → 4 MiB`）与 `VtHost` 16 并发会话 / 贴纸快速分流 / 同格式循环缓冲池复用**。

### 5. 前后双摄、单遍 4 线程 30 fps 内核 ISP、低功耗温控、硬件对焦与 50 Hz 防频闪 AE
- **前后置双摄（SC1320CS 后摄 + SC820CS 前摄）与单遍 4 条带 SWAR-CCM 内核 ISP**：将内核 RAW10→NV12 去马赛克与锐化融合为单遍 1 屏障 4 条带并行 SWAR-CCM 管线（较单线程加速 **6.2×**），配合 **Build #51.6 虚拟 UVC 30 fps 步调修复**（30 fps 档移除冗余前向休眠，稳定实测 **`29.9 FPS`**），解决相机方向校准、长时间预览黑屏、原生相机闪退与切换前置无响应，支持 FaceTime 前后摄流畅视频通话。
- **Build #51.6 根治开相机即爆热（`88.4°C → 37.6°C`）**：在 `OpdCameraBuiltInShim` 中全面拦截无 ANE 环境下 `cameracaptured` 自动拉起的 CoreMedia / Vision / Espresso / `ANODv5` 人脸与目标检测神经管线（`faceDetectionConfiguration`、7 个无 ANE AI/ML 开关、`visualIntelligenceCameraEnabled` 与 `FigObjectDetectionMetadataGenerator`）及 `RingLight` / `BWBackgroundBlurNode` / `PTEffect` / `LensSmudge` / Quagga 轮询，实机 `Espresso/Vision/ANODv5` 加载降为 **0 次**，相机最高芯片温度从 **`88.4°C` 直降至 `37.6°C`**（GPU `37.0°C`），`cameracaptured` 平均 GPU 等待减半（`5.46 ms → 2.76 ms`）、RSS 直降 **`-165 MB`**（真实外接 USB-C 摄像头完全不受影响）。
- **Build #51.7 彻底根治后摄画面忽明忽暗（原厂驱动反汇编实锤 + 50 Hz 防频闪阻尼 AE）**：反汇编原厂 Android `com.qti.sensor.ivymain.so`（`FillExposureSettings @0x5f98`）定位并修复后摄 SC1320CS 精细增益错写 `0x3e08` 寄存器的硬件 Bug（修正为前后摄统一写入真细增益 **`0x3e07`**，并显式清零数字粗增益 `0x3e06=0x00`），同时为 AE 引入 `Kp=0.55` 阻尼限幅与国内 **50 Hz 市电 10.0 ms 防频闪量化**（后摄 `960 / 1920 / 2880`、前摄 `750 / 1500 / 2250` + 15% 跨档滞回，余量交由 `0x3e07` 细增益无级平滑过渡），彻底消除 2×–8× 亮度跳变与室内灯光闪烁。
- **Build #51.6 后置 DW9800W VCM 11 步方向性 CDAF、工厂 EEPROM 标定与点按自动复追**：提高 `TFE0 WM[23]` 流工作线程实时调度预算并补齐 45 ms 整槽 DRAM 恢复机制，将 UVC 控制应用移出 `BUF_DONE` 临界路径（`rearm` 由 `23 → 1`）；修正后置 `ivymain_eeprom` 工厂微距/无穷远寄存器地址（`0x071f`/`0x0721`）直通工厂标定；升级为 11 步均匀 50-DAC 粗扫 + 方向性粗/细扫 + 早峰停扫 + 等中点抛物线插值保护，以及**点按单次对焦（`OneShot`）移动镜头后自动切回中心连续追焦（`CAF`）**，通过 UVC `CT_PANTILT_ABSOLUTE` 8 字节通道端到端打通原生 `AVCaptureDevice` 点按对焦与测光 ROI。

### 6. 全套传感器、电源按键、USB-C OTG 与无损双系统生态
- **全套传感器与自动旋转**：接齐加速度计、陀螺仪、磁力计、环境光与方向传感器，修复横竖屏旋转震颤/卡死与自动亮度跳变过于敏感的问题；同步保留汇顶 GT9966 手写笔（OPPO Pencil 3）HID 通道。
- **零按键双向双系统切换（Android ↔ iPadOS 27）、USB-C OTG、电源键、`Cryptex1,AppOS` 与控制面板 / 内置应用商店**：**Build #62 新增 `0064` 内核 `efisp` 尾扇区受保护单块切换引擎与 Android 端配套切换脚本/APK/KernelSU 模块**，在原厂 `BDS.efi` 下无需按任何物理键即可从 iPadOS（`OPDControl` / `usbcon reboot android`）与 Android 一键互相重启切换；同步在 `OPDControl` 中接通 **USB-C OTG 主机模式**、扬声器音效（标准原声 / 温暖人声）、ProMotion 动态刷新率、真原彩、性能档位切换以及**内置应用商店（9 个预设软件源，支持 AltStore / SideStore / ESign / GitHub Releases 格式，默认开启 8 个源 + 可选大型聚合源，支持按源筛选与一键安装 IPA）**；**Build #70–#72 在 `UniXNUAppSync` / `libunixnu-ldid` 中为未签名的 Telegram / TrollStore / GitHub Releases IPA 自动按 `CFBundleIdentifier` 补全缺失的 `application-identifier`（保留原权限并 4K 重签，根治 `MIInstallerErrorDomain Code=63`），并在 `build-boot-runtime.py` 中自动从用户官方 IPSW 挂载补齐 `Cryptex1,AppOS`（`/System/Cryptexes/App`，恢复 `AuthenticationServicesAgent` / Passkey XPC / `SafariViewService` Google 登录，彻底解除 TikTok 启动弹窗挂起）**；修复长按电源键呼出关机菜单、升级 `InstallCoordination` 原生 IPA 安装器，以及本仓库这套零依赖防变砖双系统刷机 Skill。

---

## 从源码复现 Build #73 优化内核 / Build #73 Pure-Source Patchset

本仓库现已完整导出通过 4 道预检门禁（4K 签名与 `owner-trust.bundle` 100% 对齐、`atomic_upgrade_p17.py` 4/4 预检、83 项 ASan/UBSan 主机测试与零二进制/隐私审计）的 **Build #73（`b73`）纯文本源码补丁集**（[`patches/build73/`](./patches/build73/)，共 **10 份** UTF-8 unified diff，**0 二进制补丁块、0 Apple/OPPO 闭源资产**；旧版 Build #72、Build #70、Build #69、Build #51.7、Build #51.3 与 Build #50 补丁集同步归档于 [`patches/build72/`](./patches/build72/)、[`patches/build70/`](./patches/build70/)、[`patches/build69/`](./patches/build69/)、[`patches/build51_7/`](./patches/build51_7/)、[`patches/build51_3/`](./patches/build51_3/) 与 [`patches/build50/`](./patches/build50/)）以及零依赖补丁验证/拉取/原子应用脚本 [`apply_build50_patches.py`](./skills/opd2515-ipados27-flasher/scripts/apply_build50_patches.py)（默认指向 `patches/build73/manifest.json`）。只要你自备官方 Apple iPadOS 27.0.1（`24A446`）IPSW 与自己已 Root 的 OPD2515 平板固件，即可在本地 Apple Silicon Mac 上 100% 复现上述全部 Build #73 底层优化：

```bash
# 1. 离线校验 patches/build73/ 下 10 份补丁的 SHA-256、UTF-8 与零二进制完整性
python3 skills/opd2515-ipados27-flasher/scripts/apply_build50_patches.py --verify-only --json

# 2. 对已有上游锁定工作区执行只读预检（核对全部 10 个精确基线 commit + 组合 git apply --check）
python3 skills/opd2515-ipados27-flasher/scripts/apply_build50_patches.py \
  --workspace ./opd2515-build73 --dry-run --json

# 3. 全新目录一键克隆全部锁定上游仓库 + 子模块，并原子化通过预检后打上全部 Build #73 补丁
python3 skills/opd2515-ipados27-flasher/scripts/apply_build50_patches.py \
  --workspace ./opd2515-build73 --clone --apply --json
```

完整 6 步本地编译、4K 签名、打包与 `gpuprobe=215` / `usbcon` 避坑指南，请阅读 **[BUILD_FROM_SOURCE.md](./skills/opd2515-ipados27-flasher/references/BUILD_FROM_SOURCE.md)**，补丁清单与上游许可证见 **[patches/build73/manifest.json](./patches/build73/manifest.json)** 与 **[patches/build73/LICENSE.md](./patches/build73/LICENSE.md)**（如需旧版，可附加 `--manifest patches/build72/manifest.json`、`--manifest patches/build70/manifest.json`、`--manifest patches/build69/manifest.json`、`--manifest patches/build51_7/manifest.json`、`--manifest patches/build51_3/manifest.json` 或 `--manifest patches/build50/manifest.json`）。

### 没有 Mac 的 Windows / Linux 云端构建装机方案（私有 GitHub Actions + 本地生成 14.67 GiB 根镜像）

手头只有 **Windows** 或 **Linux** 电脑、没有实体 Apple Silicon Mac 的用户，可以直接使用本仓库内置的**个人私有仓库云端构建工作流模板**（[`skills/opd2515-ipados27-flasher/resources/private-personal-build.yml`](./skills/opd2515-ipados27-flasher/resources/private-personal-build.yml)）在 GitHub 官方 `macos-26` Runner 上完成个人内核与刷机包编译，再在本机一键生成 `14.672 GiB` 的 `SHNGROOT v2` 根镜像完成刷机：

1. **导入为你的个人私有仓库（Private）并启用工作流**：
   - 打开 [`https://github.com/new/import`](https://github.com/new/import)，在旧仓库地址填入 `https://github.com/aigogogo123/opd2515-ipados27-flasher.git`，将仓库权限设为 **`Private`**（不要直接 Public Fork——工作流第 1 步同时校验事件负载与 GitHub API，任何公开仓库都会直接拒绝运行；请勿公开分发编译产物）。
   - 在你刚导入的**私有仓库**中启用该工作流（任选一种，10 秒搞定）：
     - **纯网页免 Git 方式**：在私有仓库页面点 **`Add file` → `Create new file`**，文件名填 `.github/workflows/private-personal-build.yml`，将仓库内 [`skills/opd2515-ipados27-flasher/resources/private-personal-build.yml`](./skills/opd2515-ipados27-flasher/resources/private-personal-build.yml) 的全文复制粘贴进去，点 **`Commit changes`**。
     - **Git 命令行方式**：
       ```bash
       mkdir -p .github/workflows
       cp skills/opd2515-ipados27-flasher/resources/private-personal-build.yml .github/workflows/
       git add .github/workflows && git commit -m "ci: enable private build" && git push
       ```
2. **在 Windows / Linux 上只读提取你自己的平板固件并上传至私有 Release**：
   将已解锁 BL 并获取 Root 的 **OPPO Pad Mini（`OPD2515`，Android 模式）** 通过 USB 连上电脑，安装 Python 3.9+ 与 `adb`，执行：
   ```bash
   python skills/opd2515-ipados27-flasher/scripts/extract_vendor_fw.py --mode build --out ./vendor-fw-build
   ```
   将生成的 `./vendor-fw-build` 目录打包为 `opd2515-my-fw.zip`（或 `opd2515-my-fw.tar.gz`，内含本机提取的 `gen80900_gmu.bin`、`gen80900_sqe.fw`、`gen80900_zap.mbn`、`bdwlan.elf`、`regdb.bin`、`vpu40_1v.mbn`、`sensors_registry.bin` 共 7 个文件），在你刚导入的**私有仓库**新建一个 Release，Tag 填 `my-device-fw`，把压缩包作为附件上传（工作流会自动校验并适配不同 ColorOS 小版本的固件哈希与每台机器独立的工厂传感器标定）。
3. **一键运行云端 `macos-26` 构建并下载刷机包**：
   进入你私有仓库的 `Actions` → **`Private Personal Build (iPadOS 27)`** → **`Run workflow`**：
   - `data_gib`：**12+256 GB** 机型推荐选 **`128`**（想给 Android 留更多空间可选 `96` 或 `64`）；**16+512 GB** 机型选 **`306`**。
   - `boot_profile`：默认选 **`appstore`**（完整集成原生 App Store / Apple ID、隔空投送 AirDrop、OpenGL ES 兼容、音乐桥接与 ProMotion 动态刷新率，启动参数严格 `< 1020 B`；追求极简核心可选 `perf`）。
   - `firmware_release_tag`：保持默认 `my-device-fw`；`runner`：保持默认 `macos-26`。
   等待构建完成后，下载名为 `opd2515-ipados27-personal-<profile>-<gib>g` 的 ZIP 产物并解压，里面直接包含：
   - `full-kit/`（首次 `p17` 无损双系统装机包）
   - `esp-update/`（已有 `p17` 时的 5 秒原子升级包，含 `.vroot`）
   - `OPDControl.ipa`（iPadOS 端硬件调节、零按键切回 Android 与内置 9 源应用商店）
   - `opd2515-ipados-switch.apk` & `opd2515-ipados-switch-ksu.zip`（Android 端零按键切入 iPadOS 27 应用与 KernelSU 模块）
4. **（仅首次创建 `p16` 时需要）在 Windows / Linux 本地一键生成 14.672 GiB `SHNGROOT v2` 根镜像**：
   先安装跨平台开源工具 [`blacktop/ipsw`](https://github.com/blacktop/ipsw/releases)（Windows 可执行 `winget install blacktop.ipsw` 或 `scoop install ipsw`，也可直接从 GitHub Releases 下载 `ipsw` 解压进 `PATH`；Linux 从 GitHub Releases 下载对应压缩包），然后在本地预留约 28 GB 可用磁盘空间并运行：
   ```bash
   python skills/opd2515-ipados27-flasher/scripts/extract_ipsw_ipados27.py \
     --mode auto-shngroot \
     --delete-aea \
     --vroot-bundle ./full-kit/kernel-stable.macho.vroot \
     --out ./shngroot-opd2515-24A446.img
   ```
   脚本通过纯标准库 HTTP Range 只从 Apple 官方 CDN 按需拉取 `24A446` IPSW 中的 `OS` 与 `Cryptex1,SystemOS` 两个分卷（若你已提前下载好本地 `.ipsw`，可加 `--ipsw ./iPad17,1,iPad17,2,iPad17,3,iPad17,4_27.0.1_24A446_Restore.ipsw`），调用 `ipsw fw aea` 本地解密后立即清理 `.aea` 临时文件，并逐块校验全部 SHA-256 与云端 `kernel-stable.macho.vroot` 签名策略，生成 `15,753,805,824` 字节的 `shngroot-opd2515-24A446.img`（若你的平板此前已写入过 `24A446` 的 `p16` `SHNGROOT v2`，可直接跳过本步）。
5. **在 Windows / Linux 本地完成备份与刷入**：
   按下方工作流依次执行 `preflight_check.py` → `backup_device.py --out ./opd2515-backup` → `setup_dualboot_p17.py --backup-dir ./opd2515-backup --payload-dir ./full-kit`（首次无损双系统）或 `atomic_upgrade_p17.py --upgrade-dir ./esp-update --rotate-to-next`（已有 `p17` 的 5 秒原子升级）。

---

## 特别鸣谢 & 上游署名 / Special Thanks & Upstream Credits

### 特别感谢 Gemini
**特别感谢 [Google Gemini](https://gemini.google.com/)（及 Antigravity 协作智能体）**。这一路从最早让系统点亮，到几十个版本的内核反汇编、驱动排错、实时性能画像、温控功耗压榨，再到最后把整套踩坑经验沉淀成安全防变砖的刷机 Skill，几乎每一个深夜的日志分析、补丁推演和实机验证，都有 Gemini 一起并肩折腾——没有 Gemini，一个人的业余时间很难把这么多底层细节打磨到今天这个程度。

### 致谢所有开源上游项目与贡献者
同样，能走到今天完全站在无数开源作者与社区先行者的肩膀上。向一路上用到的每一个上游项目和贡献者致以最诚挚的感谢：

| 上游项目 / 作者 | 贡献与致谢内容 | 许可证 |
|---|---|---|
| **[OPPO-Pad-Mini-macOS-Release](https://github.com/GuangYiDing/OPPO-Pad-Mini-macOS-Release)** & **[GuangYiDing/gbl_root_canoe](https://github.com/GuangYiDing/gbl_root_canoe)**（`GuangYiDing`） | 最初启发我入手 OPPO Pad Mini 的项目；提供了 `OPD2515` 硬件底包、双系统无损分区方案、驱动生态与 `0x3d`/`0x3e` GBL 引导扩展 | `BSD-2-Clause-Patent` / `GPL-3.0-only` |
| **[UniXNU](https://github.com/UniXNU/UniXNU)** 及核心组件（`UniXNU-sheng`、`DarwinBoot`、`XnuPrelink`、`RamBlock`、`ArmCpu`、`ArmVirtPlatform`、`ArmDTPlatform`、`GopFramebuffer`、`SoftwareAES`、`AdrenoFirmware`、`QcomGeniSpi`、`AppleKeyStoreState`、`AppleAuthStore`、`VerifiedRoot`、`QcomIris`） | **没有 UniXNU 就没有这一切**——整个 UEFI 引导链、内核预链接、显示/存储/安全/认证框架与驱动基座皆源于 UniXNU 社区贡献者的卓越工作 | `BSD-2-Clause-Patent` / `GPL-2.0-only`（`QcomIris`） |
| **[UniXNU-iceland](https://github.com/mzakamin-hub/UniXNU-iceland)** | 为 AGX 图形加速、音频与 USB xHCI 提供了关键适配参考 | `BSD-2-Clause-Patent` |
| **[AdrenoMetal](https://github.com/UniXNU/AdrenoMetal)**（及 [GuangYiDing/AdrenoMetal](https://github.com/GuangYiDing/AdrenoMetal)）、**Adreno740**、[ArmSmmu4K](https://github.com/UniXNU/ArmSmmu4K)（及 [GuangYiDing/ArmSmmu4K](https://github.com/GuangYiDing/ArmSmmu4K)）、**AdrenoPM4**、**AirNir**、**metal2vulkan** 与 **Mesa / Freedreno Turnip** | 让 Adreno 829 真正跑起高性能 Metal-on-Vulkan 硬件渲染的完整图形栈 | `MIT` / `GPL-2.0-or-later OR LGPL-3.0-or-later` |
| **[ShengUfs](https://github.com/UniXNU/ShengUfs)**（`blu-sharky`）与 **[QcomBaseband](https://github.com/UniXNU/QcomBaseband)**（`Trogdor-ipadOS` contributors） | 高通平台 UFS 存储与底层通信基础组件 | `BSD-2-Clause` |
| **[SuperTurtleDev/gbl_root_canoe](https://github.com/SuperTurtleDev/gbl_root_canoe)**（SuperFb / GBL）、**[TianoCore EDK2](https://github.com/tianocore/edk2)** 与 **UniXNURamDiskDxe** 贡献者（Andrei Warkentin、Bingxing Wang、DuoWoA authors、Samuel Tulach、Travis Geiselbrecht、Linaro、ARM 等） | 脱线双系统开机引导菜单、UEFI 工具链与内存盘引导支持 | `GPL-3.0-only` / `BSD-2-Clause-Patent` / `BSD-2-Clause` |
| **Linux Kernel Qualcomm Iris 驱动**（`drivers/media/platform/qcom/iris`，Qualcomm Innovation Center）与 **Apple Open Source**（`xnu`、`IOStorageFamily`、`IOHIDFamily`、`libdispatch`、`libplatform`、`libpthread`） | 视频编解码硬件驱动与开源内核基础（仅源码参考或本地个人编译时使用） | `GPL-2.0-only` / `APSL-2.0` / `Apache-2.0` |

*本仓库为独立社区折腾与研究项目，与 Apple Inc.、OPPO、Qualcomm、Google 及上述上游项目均无任何官方关联或背书。*

---

## License, Copyright & Compliance / 许可协议、版权与合规声明

- **License / 协议分离（[MITNC-1.0 — MIT + NO CLAUDE](LICENSE) 与上游补丁许可证 [patches/build73/LICENSE.md](./patches/build73/LICENSE.md)）**：
  - **本仓库原创刷机脚本、Agent Skill、单元测试与文档**（`skills/`、`tests/`、`README.md`）：采用 **[MIT + NO CLAUDE License (`MITNC-1.0`, `LicenseRef-MITNC-1.0`)](https://github.com/the-shop/mitnc)** 源码可用协议（Source-Available，非 OSI 开源协议）——对非排除方的个人、研究者与开发者授予 MIT 风格的自由使用、修改、分发与商用权限，同时明确排除 Anthropic, PBC 及其关联方与 Claude 相关抓取/训练/评估管道。
  - **纯文本源码补丁集**（`patches/build73/*.patch` 及归档 `patches/build72/*.patch`、`patches/build70/*.patch`、`patches/build69/*.patch`、`patches/build51_7/*.patch`、`patches/build51_3/*.patch`、`patches/build50/*.patch`）：作为对应上游开源仓库的衍生源码补丁，每份 `.patch` 严格保留各自上游的原始 SPDX 许可证（`BSD-2-Clause-Patent` / `MIT`，详见 [`patches/build73/LICENSE.md`](./patches/build73/LICENSE.md)），确保社区开发者可按上游条款干净合入与本地构建。
- **Zero proprietary binaries / 零闭源二进制分发**：This repository contains **only** pure-text documentation, templates, Python 3 standard-library scripts, and pure UTF-8 unified source patches (`patches/build73/*.patch`, `0` binary hunks). It does **not** host, bundle, or link to Apple IPSW/OS images, prebuilt `boot.img`/`kernel.macho`/`.trustcache`/Data seeds, or OPPO/Qualcomm proprietary firmware.（同时因 `qcom_iris` 源码为 `GPL-2.0-only`，禁止公开再分发链接后的组合内核镜像，仅限个人本机构建使用。）
- **Scope / 仓库范围**：本仓库发布的是 **Build #73 纯文本源码补丁集 + 刷机 Skill 与零依赖安全工具链**（用于从源码复现构建并安全完成备份、`p17` 双系统部署、5 秒原子升级与 1 分钟回滚）；装机所需的 `./local-ipados27-kit` 或 `./esp-update` 需由用户基于本仓库补丁集、官方 Apple IPSW、上述上游开源项目源码及本机提取的固件在本地自行构建。
- **BYO-IPSW & local extraction / 自备 IPSW 与本机提取**：Users must source official Apple IPSW assets directly from Apple and extract hardware firmware exclusively from their own rooted OPD2515 device.
- **Unique per-device identity / 每机独立硬件身份**：Every device receives a freshly generated, cryptographically random 64-byte `DRID v2` `IDENTITY.BIN` (`secrets.token_bytes`). Never reuse or share `IDENTITY.BIN` files across devices.

---

## Install / 安装方式

Compatible with **Antigravity (`agy-customizations`)**, **OpenAI Codex**, and the open **`npx skills`** / `SKILL.md` ecosystem.

### Option 1: `npx skills add` (Recommended / 推荐)

```bash
npx skills add aigogogo123/opd2515-ipados27-flasher
```

### Option 2: Manual Copy / 手动安装

Copy `skills/opd2515-ipados27-flasher/` into your agent's skills directory:

| Agent / Host | Target Directory |
|---|---|
| **Antigravity (workspace)** | `<repo>/.agents/skills/opd2515-ipados27-flasher/` |
| **Antigravity (global)** | `~/.gemini/config/skills/opd2515-ipados27-flasher/` |
| **Codex** | `~/.codex/skills/opd2515-ipados27-flasher/` |
| **Generic `SKILL.md` host** | `~/.agents/skills/opd2515-ipados27-flasher/` |

安装完成后，将已解锁并 Root 的 OPPO Pad Mini 连上电脑，直接对你的 Agent 说：
- 「帮我给 OPPO Pad Mini 装无损双系统 iPadOS 27」
- 「帮我把双系统内核无损升级到新版」
- 「帮我把平板 1 分钟还原回原厂分区」

---

## Prerequisites / 前置要求

| Requirement | Details / 说明 |
|---|---|
| **Device** | **OPPO Pad Mini (`OPD2515` / `OP6548L1`)** — 512 GB or 256 GB UFS 4.0 (4096 B sectors). `OPD2516` and other devices are hard-rejected. |
| **Bootloader & GBL** | Bootloader unlocked (`ro.boot.flash.locked=0`, `ro.boot.verifiedbootstate=orange`) with GBL/SuperFb (`product=canoe`, `/mnt/vendor/persist/efisp/BOOTENTRIES`). |
| **Android Root ADB** | Permanent root (`adb shell su -c id` → `uid=0(root)`), USB data cable connected in Android mode. |
| **Existing `p16 unixnu`** | Partition `p16 unixnu` already provisioned with `SHNGROOT v2` and sufficient headroom for a 512 MiB tail shrink. |
| **Host Environment** | Python 3.9+ (**stdlib only**, zero `pip` packages) and Android Platform-Tools (`adb`). |

---

## Five Workflows / 五大核心工作流

All 10 scripts use Python 3 stdlib only (`0` third-party deps) and support `--dry-run`, `--json`, (for ADB scripts) `--serial <adb-serial>`, and strict exit codes (`0` OK, `1` runtime/ADB error, `2` usage/input error, `3` safety-gate refusal, `4` integrity verification failure). For building Build #73 from source before flashing, see [从源码复现 Build #73 优化内核](#从源码复现-build-73-优化内核--build-73-pure-source-patchset) and [BUILD_FROM_SOURCE.md](./skills/opd2515-ipados27-flasher/references/BUILD_FROM_SOURCE.md).

### 0. Local Asset Extraction & Kit Staging (0→1) / 本地资产提取与刷机包准备

本仓库**不包含任何 Apple / OPPO / Qualcomm 专有二进制资产**；使用以下 4 个零依赖脚本从**你自己的设备**和**本地官方 IPSW**完成提取与解包（详见 [asset-extraction.md](./skills/opd2515-ipados27-flasher/references/asset-extraction.md)）：

```bash
SCRIPTS="skills/opd2515-ipados27-flasher/scripts"

# 0a. Read-only extract YOUR OWN OPD2515 Android 16 firmware + pack OPDSNSR1 sensors_registry.bin
python3 "$SCRIPTS/extract_vendor_fw.py" --mode build --out ./vendor-fw-build --dry-run
python3 "$SCRIPTS/extract_vendor_fw.py" --mode build --out ./vendor-fw-build

# 0b. Build deterministic 14.672 GiB iPadOS 27 (24A446) SHNGROOT v2 for p16 (1-command cross-platform Windows/Linux/macOS)
python3 "$SCRIPTS/extract_ipsw_ipados27.py" --mode auto-shngroot --check-only --json
python3 "$SCRIPTS/extract_ipsw_ipados27.py" --mode auto-shngroot --delete-aea --out ./shngroot-opd2515-24A446.img
# (Or inspect local .ipsw / assemble from pre-decrypted DMGs + VROOT01 headers:)
python3 "$SCRIPTS/extract_ipsw_ipados27.py" --mode inspect-ipsw --ipsw ./iPadOS_27.0.1_24A446.ipsw --json
python3 "$SCRIPTS/extract_ipsw_ipados27.py" --mode build-shngroot \
  --decrypted-dir ./ipsw-decrypted --vroot-dir ./verified-root-24A446 \
  --out ./shngroot-opd2515-24A446.img

# 0c. Inspect or grow blank DBRDISK1 SHNGDATA sparse seed (64/96/128 GiB for 256G; 306 GiB for 512G)
python3 "$SCRIPTS/grow_data_seed.py" --mode inspect --base ./data-ram2g.dbr --json
python3 "$SCRIPTS/grow_data_seed.py" --mode grow --base ./data-ram2g.dbr --out ./data-128g.dbr --gib 128 --dry-run

# 0d. Pure-Python Android Boot v0 + FAT32 unpacker (no mtools/hdiutil) -> full-kit or 5-file upgrade-5
python3 "$SCRIPTS/extract_esp_kit.py" --boot-img ./out/opd2515-ipados27.img --mode full-kit --out ./local-ipados27-kit
python3 "$SCRIPTS/extract_esp_kit.py" --boot-img ./out/opd2515-ipados27.img --mode upgrade-5 --out ./esp-update
```

### 1. First-Time Lossless Dual-Boot Install / 首次无损脱线双系统部署

```bash
SCRIPTS="skills/opd2515-ipados27-flasher/scripts"

# Step 1: Read-only hardware, BL, root, SKU (256G/512G), and p16/p17 preflight
python3 "$SCRIPTS/preflight_check.py"

# Step 2: Mandatory read-only backup (LUN0 primary+backup GPT, sde88, BOOTENTRIES)
python3 "$SCRIPTS/backup_device.py" --out ./opd2515-backup

# Step 3: Dry-run preview, then create 0700 FAT32 p17 + unique DRID v2 + dual slots
python3 "$SCRIPTS/setup_dualboot_p17.py" \
  --backup-dir ./opd2515-backup \
  --payload-dir ./local-ipados27-kit \
  --dry-run

python3 "$SCRIPTS/setup_dualboot_p17.py" \
  --backup-dir ./opd2515-backup \
  --payload-dir ./local-ipados27-kit

# If booted Android did not expose /dev/block/sda17 immediately (BLKRRPART EBUSY
# while /data is mounted), setup_dualboot_p17.py exits cleanly after sgdisk --verify.
# Reboot Android once (`adb reboot`), then resume Phase 2:
python3 "$SCRIPTS/setup_dualboot_p17.py" \
  --backup-dir ./opd2515-backup \
  --payload-dir ./local-ipados27-kit \
  --skip-partition --format-p17
```

### 2. 5-Second Atomic `p17` Kernel Upgrade / 5 秒原子 `p17` 内核升级

```bash
# Optionally rotate current kernel-stable.* -> kernel-next.* before atomic swap
python3 "$SCRIPTS/atomic_upgrade_p17.py" \
  --upgrade-dir ./esp-update \
  --rotate-to-next \
  --dry-run

python3 "$SCRIPTS/atomic_upgrade_p17.py" \
  --upgrade-dir ./esp-update \
  --rotate-to-next
```

Validates local 5-file `SHA256SUMS.txt`, rejects `fb-10bit=1` (unless `--allow-10bit`) and macOS Boot Guard keys, performs atomic `.tmp → sync → mv → umount → drop_caches → ro remount → cold-read SHA-256`, and verifies `IDENTITY.BIN` is untouched.

### 3. 1-Minute Factory Rollback / 1 分钟原厂无损回滚

```bash
python3 "$SCRIPTS/rollback_factory.py" --backup-dir ./opd2515-backup --dry-run
python3 "$SCRIPTS/rollback_factory.py" --backup-dir ./opd2515-backup
```

Requires a 4/4 `SHA256SUMS.txt` match + UEFI GPT header CRC-32 & cross-SKU `last_lba` verification before touching the tablet; restores LUN0 backup+primary GPT and `BOOTENTRIES.orig`, removes `/mnt/vendor/persist/efisp/UniXNU.efi`, and **never** touches `sde88`, `userdata`, or `SHNGDATA`.

### 4. Troubleshooting & Diagnostics / 排障与诊断

See [troubleshooting.md](./skills/opd2515-ipados27-flasher/references/troubleshooting.md) for:
- Stock Android ABL Fastboot (with icon) vs GBL Fastboot (`product=canoe`)
- Vol-Up SuperFb Boot Menu timing and `[ui] scale = 4`
- Why stock `BDS.efi` ignores `0x3e` one-shot Android reboot
- `ipados-next` fallback recovery
- macOS USB accessory authorization and charge-only USB-C cable traps

---

## Ironclad Safety Guarantees / 核心安全护栏

1. **`p17` hard-locked to `0700` Microsoft Basic Data (`EBD0A0A2-B9E5-4433-87C0-68B6B72699C7`)** — `EF00` (`C12A7328-F81F-11D2-BA4B-00A0C93EC93B`) is hard-refused so LUN0 never hijacks LUN4 `efisp` (`sde88`).
2. **Never flashes `boot_a`/`boot_b`, `abl_*`, `xbl_*`, `sde88`, `persist`, or `userdata`**, and never runs `adb reboot bootloader`.
3. **Refuses destructive actions without a verified 4/4 backup** (including UEFI GPT CRC-32 & cross-SKU capacity match on rollback) and refuses overwriting an existing verified backup unless `--force` is passed.
4. **Rejects macOS Boot Guard keys (`fallback`, `max_failures`, `boot_guard_platform`) and `fb-10bit=1` on iPadOS 27**, and enforces `< 1020 B` `DarwinBoot` kernel boot-args.

---

## Running Offline Unit Tests / 运行离线单元测试

```bash
python3 -m unittest discover -s tests -v
```

All tests run 100% offline with mocked `adb` calls and verify every safety gate, SKU auto-detection, `DRID v2` byte-level CRC/uniqueness, cold-read SHA mismatch handling, two-phase Android reboot resume, and cross-SKU factory rollback pre-checks.
