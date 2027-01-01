# Build #72 (`b72`) From Source — OPPO Pad Mini (OPD2515) iPadOS 27.0.1 (`24A446`)

Reproduce our exact live-verified **Build #72 (`b72`)** kernel, drivers, `NativeAdrenoMetal.bundle`, `UniXNUAppSync` / `libunixnu-ldid`, `Cryptex1,AppOS` runtime staging, `OPDControl`, and `p17` upgrade kit locally from pure-text source patches — with **zero Apple, OPPO, or Qualcomm binaries stored in this repository** (live silicon verified: **`1.17%` settled idle CPU, `36.4°C` SoC, `9.9 wakes/s` BT IRQ `-97.3%`, live TikTok Metal 1.x playback & Passkey/`SafariViewService` login, live Telegram unsigned `.ipa` auto-app-id install & launch, `0` crashes, `83/83` host tests PASS**). Superseded `Build #70`, `Build #69`, `Build #51.7`, `Build #51.3`, and `Build #50` patchsets remain archived under `patches/build70/`, `patches/build69/`, `patches/build51_7/`, `patches/build51_3/`, and `patches/build50/`.

> **Compliance & Separation of Inputs**:
> 1. **Pure-Text Patchset (`patches/build72/`)**: 10 UTF-8 unified patches (`0` binary hunks), retaining each upstream repository's SPDX license (`BSD-2-Clause-Patent` / `MIT`; see [`patches/build72/LICENSE.md`](../../../patches/build72/LICENSE.md)).
> 2. **Official Apple IPSW (BYO-IPSW)**: Download iPadOS 27.0.1 (`24A446`, `iPad17,3` / `J820AP`) directly from Apple on your own build host.
> 3. **Own-Device Hardware Firmware**: Extract GPU, Wi-Fi BDF, Iris 4 video decode, and factory-calibrated ADSP sensor registry blobs strictly read-only from your own rooted OPPO Pad Mini (`OPD2515` / `OP6548L1`) via [`extract_vendor_fw.py`](../scripts/extract_vendor_fw.py).
> 4. **Local Personal Build Only**: Because linked kernel images incorporate `GPL-2.0-only` Qualcomm Iris driver code and Apple `24A446` prelink inputs, keep locally built `boot.img` / `kernel.macho` / `.gpuaddon` / `.trustcache` strictly for personal use on your own device and **never redistribute** them.

---

## 1. Pinned Upstream Base Commits & Patchset (`patches/build72/`)

All 10 patches in [`patches/build72/manifest.json`](../../../patches/build72/manifest.json) are pinned to exact 40-character upstream base commits:

| # | Patch File | Upstream Repository | Pinned Base Commit | Target Path in Workspace | Upstream License |
|---|---|---|---|---|---|
| 1 | `opd2515-release.patch` | `https://github.com/GuangYiDing/OPPO-Pad-Mini-macOS-Release.git` | `a37fbc5ac46bce28b51e70884ec14977ab74fd40` (`a37fbc5`) | `.` | `BSD-2-Clause-Patent` |
| 2 | `unixnu.patch` | `https://github.com/GuangYiDing/UniXNU.git` | `d04083801401a720873e8facd3d19a2195b94182` (`d040838`) | `work/UniXNU` | `BSD-2-Clause-Patent` (`patches/mesa/*`: `MIT`) |
| 3 | `adreno-metal.patch` | `https://github.com/GuangYiDing/AdrenoMetal.git` | `3259f3a09f7381f622c9a093380e07234a4061d7` | `work/UniXNU/drivers/AdrenoMetal` | `MIT` |
| 4 | `adreno740.patch` | `https://github.com/UniXNU/Adreno740.git` | `fabdf173f4de125f4e5d09c961539658694e95f6` | `work/UniXNU/drivers/Adreno740` | `MIT` |
| 5 | `gop-framebuffer.patch` | `https://github.com/UniXNU/GopFramebuffer.git` | `2bb3503f0d6206a14011abe5104448e82700f19d` | `work/UniXNU/drivers/GopFramebuffer` | `BSD-2-Clause-Patent` |
| 6 | `software-aes.patch` | `https://github.com/UniXNU/SoftwareAES.git` | `e060206f9128b40569edf12b46991828fa4633d3` | `work/UniXNU/drivers/SoftwareAES` | `BSD-2-Clause-Patent` |
| 7 | `xnu-prelink.patch` | `https://github.com/GuangYiDing/XnuPrelink.git` | `13de59f8d644a3748385f6f0757e0cb9cf4ba52f` | `work/UniXNU/kits/XnuPrelink` | `BSD-2-Clause-Patent` |
| 8 | `air-nir.patch` | `https://github.com/UniXNU/AirNir.git` | `b356371a74cd158c2902f4886f373ebb0f833a36` | `work/UniXNU/kits/AirNir` | `MIT` |
| 9 | `apple-keystore-state.patch` | `https://github.com/UniXNU/AppleKeyStoreState.git` | `309cf58559f4671cc8541c9375440801a698c671` | `work/UniXNU/drivers/AppleKeyStoreState` | `BSD-2-Clause-Patent` |
| 10 | `apple-auth-store.patch` | `https://github.com/UniXNU/AppleAuthStore.git` (vendored into `work/UniXNU`) | `d04083801401a720873e8facd3d19a2195b94182` (`d040838`) | `work/UniXNU` (`kits/AppleAuthStore`) | `BSD-2-Clause-Patent` |

What each patch carries for Build #72 (all Build #50–#70 optimizations plus Build #71–#72 Metal 1.x AIR / descriptor `.label` / `Cryptex1,AppOS` upgrades):
- **`opd2515-release.patch`**: `board/opd2515/board.toml` (`ipados-27.0.1-24A446` native 2x Approach A profile, `text_fixups`, `kernel_args`), `opd2515_ipados27_defconfig`, `patches/xnu-ipados27/0050..0064` (App Store/Auth `0056`, AirDrop `0058`, `sched-daemon-ecore` `0059`, Skywalk RX stats `0060`, Thermal/Audio-EQ/DPU live control sysctls `0061`–`0063`, 0-button `efisp` tail-store Android switch `0064`), `PE_builtin_boot_args[]` iPadOS promoted defaults (`sched-daemon-ecore=1 dpu-hw-vblank=1 ufs-qd=31 bt_irq=3`, zero `unixnu.toml` bytes spent), `GuangYiDing#410` DPU SMMU `SCTLR.HUPCF` transient fault recovery, `GuangYiDing#412` Bluetooth QUP2 SE6 SPI 310 hardware UART IRQ wake (`bt_irq=3`, `-97.3%` idle BT wakeups), `GuangYiDing#422` BOE XN254 ESD `0x0a` panel watchdog (default-off), `GuangYiDing#471` internal UFS RootFS (`MNT_REMOVABLE=0`), `GuangYiDing#480` ADSP AudioPD stale `mapHandle` invalidation & spin survival + default Warm vocal speaker EQ, revived `gpu deadline` latch anchor fallback, AGX `SurfaceGenTable` 160-write Flex decoupling & alias peer promotion (`unsc=0, bad=0, cap=0, peer ovf=0`), `VtHost` HEIF tile probe cleanup (`unk=0`), `tools/ios/OPDControl` (device control + built-in Store tab with 9 preset sources across AltStore/SideStore/ESign/GitHub Releases, 8 enabled by default + optional aggregator, 1-tap IPA install, open-modal auto-dismiss on incoming `.ipa` shares, and strict `?filename=` percent-encoding), `opd-debugd` `Code=63` install diagnostics, `tools/android/opd-switch*` (0-button APK & KSU module), and 83 ASan/UBSan + Python host suites.
- **`unixnu.patch`**: iPadOS 27 `scripts/appsync/*` (including `UniXNUAppSync` + `libunixnu-ldid` automatic `application-identifier` synthesis for `.app` & nested `.appex` bundles missing it — preserving all existing entitlements with 4K XML+DER ad-hoc signatures to eliminate `MIInstallerErrorDomain Code=63` on unsigned/Telegram/TrollStore/GitHub-Releases IPAs), reproducible IPSW `Cryptex1,AppOS` (`043-69297-793.dmg` -> `preboot/Cryptexes/App` / `/System/Cryptexes/App`) staging in `scripts/build-boot-runtime.py`, `scripts/unixnu/runtime.py`, and `profiles/os/ipados-27.0.1-24A446/profile.toml` (restoring `AuthenticationServicesAgent`, `AuthenticationServicesUI`, `webbookmarksd`, `SafariBookmarksSyncAgent`, iOS Passkey XPC, and `SafariViewService` Google Sign-In out of the box), `scripts/build-apple-auth-store.py`, AirDrop/CoreFP/Music-Bridge sources, `scripts/build-adreno-metal-bridge.py` (`0001..0115`), and **66** Mesa Turnip patches (including Method 21 Flex ABI, pulled vertex stride, A8xx disjoint tile cull, GMEM MSAA transient, Darwin BO cache, lazy pipeline cache, surface lock waits, and no disk-cache echo on load).
- **`adreno-metal.patch`**: Render-server async Vulkan encode, `CI_ENABLE_MPS=0` (69.3× `CIBoxBlur`), `OpdCameraBuiltInShim.h` (`88.4°C -> 37.6°C`), `0105` GLVM OpenGL ES AIR & `TextureSwizzleWithWrites` fix (`Camera.app` / WeChat / Douyin under `agx-gles=1`), `0109` render-stage threadgroup barrier/fence, `0110` + `NativeMetalTexture.rs` 1:1 Depth/Stencil-only `m2v-memoryless` (true zero-DRAM GMEM depth/stencil while keeping Color `RenderBox` / `SpringBoard` programmable blending cleanly on `Private`), `0111` AIR SCCP fast-path, **`0112`–`0115` precompiled Metal 1.x / AIR 1.6 / MTLB 2.1–2.2 compatibility** (optional `MDSZ`, pre-LLVM-4 metadata & typed pointers, pre-LLVM-3.7 typed records, and inline `constexpr sampler` literal promotion — compiling 49/49 `.metallib` / 469/469 shaders in TikTok), **`NativeBridgeMetalFrontend.mm` descriptor `.label` propagation** onto render/tile pipeline, sampler, and depth-stencil states (eliminating async pipeline completion `strlen(NULL)` `SIGSEGV`), `m2v-memoryless` iPadOS default-ON policy, and `NBDeviceMethods -targetDeviceArchitecture` (`MTLAssetUpgraderD` `SIGABRT` fix).
- **`adreno740.patch`**: `NativeAdrenoABI.h` Method 21 `SubmitManifestFlex` ABI definitions (`NativeAdrenoMethodSubmitManifestFlex`, `NativeAdrenoAbiMaxFlexBuffers=32`, `NativeAdrenoAbiMaxFlexAccesses=160`, `NativeAdrenoAbiSubmitManifestFlexHdr`) shared by `Opd2515AgxAccelerator.cpp` and Mesa Turnip.
- **`gop-framebuffer.patch`**: `NativeLatchSchedule.h` & `NativeLegacyDisplay.cpp` (`120 Hz` latch scheduling, VRR/Film30 pacing, OLED wake-flash defer-to-CoreBrightness).
- **`software-aes.patch`**: `NativeAES.cpp` (`24A446` FairPlay `0xbb8` UID-derived selector eliminating `FairPlayCryptoUtilities.cpp:233 status == -22`, keeping `GID0`/`GID1` strictly refused, plus ARMv8 crypto updates).
- **`xnu-prelink.patch`**: `fileset_layout.py` & `24A446` OPD2515 fileset symbol fixtures.
- **`air-nir.patch`**: `AirNir` shader frontend fixes (`air.mad.*`).
- **`apple-keystore-state.patch`**: `AppleKeyStoreState` iPadOS 27 keybag, passcode policy, and hardware ref-key support.
- **`apple-auth-store.patch`**: Pure-text `AppleAuthStore` (Anisette / NAC / SAP / Compat / FairPlayPager) sources for native App Store / Apple ID support (`0` proprietary binaries).

---

## 2. Host Prerequisites (Apple Silicon macOS — or Mac-less Cloud Build Below)

> **No physical Mac? (Windows / Linux users)**: Jump directly to **[Section 2A — 没有 Mac 的 Windows / Linux 云端构建装机方案（私有 GitHub Actions + 本地生成 14.67 GiB 根镜像）](#2a-没有-mac-的-windows--linux-云端构建装机方案私有-github-actions--本地生成-1467-gib-根镜像)** right below Section 2.

- **Host OS & SDKs**: Apple Silicon Mac (macOS 15+) with full **Xcode** installed (`xcode-select -s /Applications/Xcode.app`, providing both `iphoneos` and `macosx` SDKs) and **≥ 55 GB** free disk space for first-time IPSW decryption + XNU/Mesa/Rust builds.
- **Core CLI & Cross-Build Toolchain**:
  ```bash
  brew install python@3.12 llvm lld openssl@3 zstd mtools dtc cmake unifdef android-platform-tools blacktop/tap/ipsw
  ```
  > **Python version note**: The flasher/patcher scripts in this repository run on Python 3.9+ (stdlib only), whereas `work/UniXNU/unixnu` requires **Python ≥ 3.11** (for stdlib `tomllib`). Put Homebrew Python and LLVM ahead on `PATH` when building:
  > ```bash
  > export PATH="/opt/homebrew/opt/python@3.12/bin:/opt/homebrew/opt/llvm/bin:$PATH"
  > ```
- **Mesa Turnip + Rust `AdrenoMetal` Bridge Dependencies** (required for first-time build of `NativeAdrenoMetal.bundle` / `libvulkan_freedreno.dylib`):
  ```bash
  brew install bison glslang shaderc spirv-tools meson ninja
  rustup toolchain install 1.98.0 --profile minimal --component rust-src
  ```
  (`scripts/build-adreno-metal-bridge.py` invokes `cargo +1.98.0 -Z build-std=std,panic_unwind` for `arm64e-apple-ios` with `RUSTC_BOOTSTRAP=1`.)

---

## 2A. 没有 Mac 的 Windows / Linux 云端构建装机方案（私有 GitHub Actions + 本地生成 14.67 GiB 根镜像）

如果你只有 **Windows** 或 **Linux** 电脑、没有实体 Apple Silicon Mac，可以使用本仓库内置的工作流模板 [`skills/opd2515-ipados27-flasher/resources/private-personal-build.yml`](../resources/private-personal-build.yml) 在你自己的**私有 GitHub 仓库**中调用 `macos-26` Runner 完成云端编译，同时在本地 Windows / Linux 电脑上一键流式生成 `14.672 GiB` 的 `SHNGROOT v2` 根镜像：

1. **导入为个人私有仓库（Private Import）并放置工作流文件**：
   - 打开 [`https://github.com/new/import`](https://github.com/new/import)，在源仓库 URL 填入 `https://github.com/aigogogo123/opd2515-ipados27-flasher.git`，将 Visibility 设为 **`Private`**。
   - 在你的私有仓库中将模板启用为 `.github/workflows/private-personal-build.yml`（二选一）：
     - **纯浏览器网页操作（无需本地配 Git）**：在私有仓库主页点击 **`Add file` → `Create new file`**，路径输入 `.github/workflows/private-personal-build.yml`，粘贴 [`skills/opd2515-ipados27-flasher/resources/private-personal-build.yml`](../resources/private-personal-build.yml) 的全部内容，点击 **`Commit changes`**。
     - **Git CLI 一行启用**：
       ```bash
       mkdir -p .github/workflows && cp skills/opd2515-ipados27-flasher/resources/private-personal-build.yml .github/workflows/ && git add .github/workflows && git commit -m "ci: enable private build" && git push
       ```
   - **安全门禁说明**：工作流仅支持手动 `workflow_dispatch` 触发，并在第 1 步同时校验 `github.event.repository.private == "true"` 与 `gh api repos/<owner>/<repo> --jq '.private'`；任何公开仓库都会立即 `exit 1` 拒绝构建。编译产物仅限你自己的平板个人使用，严禁公开分发。
2. **在 Windows / Linux 上提取本机固件并上传到私有仓库 Release**：
   - 将已解锁 BL 且已 Root 的 **OPPO Pad Mini（`OPD2515` / `OP6548L1`）** 开机进入 Android 并连上 USB，运行只读提取脚本：
     ```bash
     python skills/opd2515-ipados27-flasher/scripts/extract_vendor_fw.py \
       --mode build --out ./vendor-fw-build --dry-run

     python skills/opd2515-ipados27-flasher/scripts/extract_vendor_fw.py \
       --mode build --out ./vendor-fw-build
     ```
   - 确认 `./vendor-fw-build` 下包含全部 7 个本机文件（`gpu-firmware/gen80900_{gmu.bin,sqe.fw,zap.mbn}`、`wifi-bdf/{bdwlan.elf,regdb.bin}`、`video-firmware/vpu40_1v.mbn`、`sensors-registry/sensors_registry.bin`），将整个 `./vendor-fw-build` 打包为 `opd2515-my-fw.zip` 或 `opd2515-my-fw.tar.gz`。
   - 在你自己的**私有仓库**中创建 Private Release，Tag 填 `my-device-fw`，上传该压缩包（或留空 `firmware_release_tag`，改用私有仓库 Secrets `OPD2515_FIRMWARE_URL` + 可选 `OPD2515_FIRMWARE_AUTH_HEADER` + 可选 AES-256-CBC `OPD2515_FIRMWARE_PASSPHRASE`）。
   - **ColorOS 小版本自动适配**：云端工作流会自动校验 7 个固件文件的体积边界与 `OPDSNSR1` 魔数，并自动更新 `board/opd2515/configs/{gpu-firmware,wifi-bdf,video-firmware,sensors-registry}.pins`，无论是 `16.0.8.310`、`16.0.10.500/501` 还是后续小版本均可一次编译通过。
3. **触发 `Private Personal Build (iPadOS 27)` 云端构建**：
   - 打开私有仓库 `Actions` → **`Private Personal Build (iPadOS 27)`** → **`Run workflow`**：
     - `data_gib`：256 GB 版推荐 `128`（或 `96` / `64`）；512 GB 版选 `306`。
     - `boot_profile`：`appstore`（默认，自动编译并注入 `AppleAuthStore` / AirDrop / MusicBridge / CoreFP + 7 项启动参数，`1018 B < 1020 B`）或 `perf`（精简核心参数 `911 B`）。
     - `firmware_release_tag`：`my-device-fw`；`ipsw_url`：留空即从 Apple 官方 CDN 按需 Range 流式拉取 `24A446` IPSW；`runner`：`macos-26`。
   - 构建完成后（产物保留 3 天），下载 `opd2515-ipados27-personal-<profile>-<gib>g.zip` 并解压，内含已通过 Gate-1（4K 页签名 + `owner-trust.bundle` CDHash 100% 对齐）与 `atomic_upgrade_p17.py --dry-run` 校验的：
     - `full-kit/`（首次 `p17` 双系统装机目录，含 `kernel-stable.macho.vroot`）
     - `esp-update/`（5 秒原子升级目录，含 `kernel-stable.macho.vroot`）
     - `opd2515-ipados27.img.zst`、`OPDControl.ipa`、`opd2515-ipados-switch.apk`、`opd2515-ipados-switch-ksu.zip`、`SHA256SUMS.txt`
4. **（仅首次写入 `p16` 需要）在 Windows / Linux 本地一键生成 14.672 GiB `SHNGROOT v2` 根镜像**：
   - 安装 [`blacktop/ipsw`](https://github.com/blacktop/ipsw/releases)（Windows: `winget install blacktop.ipsw` 或 `scoop install ipsw`；Linux: 从 GitHub Releases 下载 `ipsw` 二进制放入 `PATH`）。
   - 在 Windows / Linux 终端执行（无需下载整个 IPSW 的无关固件，也无需 macOS `hdiutil`）：
     ```bash
     # 可选：先秒级预检远程/本地 IPSW BuildManifest 与本机 ipsw 工具链（不下载大容量镜像）
     python skills/opd2515-ipados27-flasher/scripts/extract_ipsw_ipados27.py \
       --mode auto-shngroot --check-only --json

     # 流式拉取 OS + SystemOS、调用 ipsw fw aea 解密（解密后立即删除 .aea 省 ~10.6 GiB 空间）、
     # 校验全部 24A446 SHA-256 及云端 full-kit 的 .vroot 签名策略，生成 14.672 GiB 根镜像：
     python skills/opd2515-ipados27-flasher/scripts/extract_ipsw_ipados27.py \
       --mode auto-shngroot \
       --delete-aea \
       --vroot-bundle ./full-kit/kernel-stable.macho.vroot \
       --out ./shngroot-opd2515-24A446.img
     ```
     （如已在本地下载好官方 `iPad17,1,iPad17,2,iPad17,3,iPad17,4_27.0.1_24A446_Restore.ipsw`，加上 `--ipsw ./iPad17,1,iPad17,2,iPad17,3,iPad17,4_27.0.1_24A446_Restore.ipsw` 即可纯本地离线读取。）
5. **在 Windows / Linux 本地刷入平板**：
   - 首次部署 `p16` + `p17`：将 `shngroot-opd2515-24A446.img` 写入 `p16 unixnu` 分区头部（预留至少 `20 GiB + data_gib + 1 GiB + 0.5 GiB` 的 `p16` 空间，例如 `data_gib=128` 建议 `p16 >= 150 GiB`），随后按 [SKILL.md](../SKILL.md) **Workflow 2** 运行 `preflight_check.py` → `backup_device.py` → `setup_dualboot_p17.py --backup-dir ./opd2515-backup --payload-dir ./full-kit`（首次全新空白 `SHNGDATA` 启动一次带 `data-reset=1` 的条目完成初始化后移除 `data-reset=1`）。
   - 已有双系统 `p17` 升级：按 **Workflow 3** 运行 `atomic_upgrade_p17.py --upgrade-dir ./esp-update --rotate-to-next --dry-run` 预检后去掉 `--dry-run` 5 秒完成升级。

---

## 3. Step-by-Step Local Build Flow

### Step 1 — Verify, Clone Pinned Upstreams & Apply All 10 Patches

Run from the root of this `opd2515-ipados27-flasher` repository using [`apply_build50_patches.py`](../scripts/apply_build50_patches.py) (stdlib-only, Python 3.9+):

```bash
# 1a. Offline integrity + zero-binary verification of all 10 patches in patches/build72/ (default)
python3 skills/opd2515-ipados27-flasher/scripts/apply_build50_patches.py --verify-only --json

# 1b. If you ALREADY have a clean pinned checkout at <dir>, dry-run check without modifying files:
python3 skills/opd2515-ipados27-flasher/scripts/apply_build50_patches.py \
  --workspace <dir> --dry-run --json

# 1c. Recommended (fresh build): clone all pinned upstreams + UniXNU submodules into a new/empty <dir>,
#     atomically run the full SHA-256 + commit + cumulative `git apply --check` gate, then apply all 10 patches:
python3 skills/opd2515-ipados27-flasher/scripts/apply_build50_patches.py \
  --workspace <dir> --clone --apply --json
```

> **Note**: `--clone` requires a new or empty `<dir>`. If you ran `--clone --dry-run` first, omit `--clone` on the subsequent `--apply` call (`--workspace <dir> --apply --json`). Exit codes: `0` OK, `1` runtime/git error, `2` usage/missing manifest, `3` safety/integrity refusal.

### Step 2 — Extract Own-Device OPD2515 Firmware (Read-Only ADB)

Boot your own rooted **OPPO Pad Mini (`OPD2515`)** into stock Android 16 with USB debugging enabled and run:

```bash
python3 skills/opd2515-ipados27-flasher/scripts/extract_vendor_fw.py \
  --mode build --out <dir>/vendor-fw-build --dry-run

python3 skills/opd2515-ipados27-flasher/scripts/extract_vendor_fw.py \
  --mode build --out <dir>/vendor-fw-build
```

Stage the extracted own-device blobs into `<dir>/inputs/` (gitignored; verified by `board/opd2515/scripts/build-opd2515-drivers.py` against `board/opd2515/configs/*.pins`):

```bash
mkdir -p <dir>/inputs/gpu-firmware <dir>/inputs/wifi-bdf \
         <dir>/inputs/video-firmware <dir>/inputs/sensors-registry <dir>/vendor-fw-out
cp <dir>/vendor-fw-build/gpu-firmware/gen80900_{gmu.bin,sqe.fw,zap.mbn} <dir>/inputs/gpu-firmware/
cp <dir>/vendor-fw-build/wifi-bdf/{bdwlan.elf,regdb.bin}               <dir>/inputs/wifi-bdf/
cp <dir>/vendor-fw-build/vpu40_1v.mbn                                  <dir>/inputs/video-firmware/
cp <dir>/vendor-fw-build/vpu40_1v.mbn                                  <dir>/vendor-fw-out/
cp <dir>/vendor-fw-build/sensors_registry.bin                          <dir>/inputs/sensors-registry/
cp <dir>/vendor-fw-build/sensors_registry.bin                          <dir>/vendor-fw-out/
```

> **ColorOS minor-version & per-unit `.pins` note**: Different ColorOS 16 CN minor releases ship slightly different signed `gen80900_zap.mbn` (`12,088 B`, e.g. `2d221950…` on `16.0.8.310(CN01)` vs `faf5692a…` on newer builds) and `vpu40_1v.mbn` (`2,478,792 B`, e.g. `6625c0f0…` on `16.0.10.501(CN01)`) blobs, and `sensors_registry.bin` is factory-calibrated per unit (both size and SHA-256 can differ across devices). If `build-opd2515-drivers.py` reports a SHA-256/size pin mismatch on any of these own-device blobs, update the corresponding entry in `board/opd2515/configs/{gpu-firmware,video-firmware,sensors-registry}.pins` to match your own tablet's extracted file.

### Step 3 — Configure `unixnu.local.toml`, Select iPadOS 27 Defconfig & Fetch Sources / Official `24A446` IPSW

Create `<dir>/work/UniXNU/unixnu.local.toml` (gitignored):

```toml
[build]
device = "../../board/opd2515"
clang_bin = "/opt/homebrew/opt/llvm/bin"
# Use a unique 16-hex value for your own build host; runtime per-device identity is
# overridden by your unique CSPRNG 64-byte DRID v2 IDENTITY.BIN on p17.
unique_chip_id = "0000060525150001"
```

Select the iPadOS 27 defconfig, fetch pinned Apple open-source references (`xnu-12377.121.6`, `corecrypto`, `libpthread`, `IOStorageFamily`, `IOHIDFamily`, etc.), and fetch/decrypt your official Apple **iPadOS 27.0.1 (`24A446`)** IPSW components:

```bash
cd <dir>/work/UniXNU
export PATH="/opt/homebrew/opt/python@3.12/bin:/opt/homebrew/opt/llvm/bin:$PATH"
unset SDKROOT

./unixnu defconfig opd2515_ipados27_defconfig
./unixnu fetch

# Fetch KernelCache, DeviceTree, and Apple TrustCaches from your local IPSW (or Apple CDN):
./unixnu ipsw fetch --ipsw /path/to/iPad17,1,iPad17,2,iPad17,3,iPad17,4_27.0.1_24A446_Restore.ipsw
```

Decrypt the `24A446` rootfs (`OS`) and `Cryptex1,SystemOS` `.dmg.aea` images locally (using `/usr/bin/aea` on macOS or `ipsw fw aea`) into `<dir>/work/UniXNU/out/ipsw/24A446/` (see [asset-extraction.md](./asset-extraction.md) for `extract_ipsw_ipados27.py --mode inspect-ipsw`).

### Step 4 — Build iPadOS 27 GPU Plugin (`Turnip` + `NativeAdrenoMetal.bundle`), Runtime Addon & Owner TrustCache

Build the `arm64e` iPadOS 27 Vulkan/Metal graphics stack (`ios27` target — automatically applies all **66** pinned Mesa patches in `scripts/data/adreno-compiler-inputs.json` and `0001..0111` `metal2vulkan` patches, and 4K-signs every Mach-O with `--pagesize 4096`):

```bash
cd <dir>/work/UniXNU
export PATH="/opt/homebrew/opt/python@3.12/bin:/opt/homebrew/opt/llvm/bin:$PATH"
unset SDKROOT

# 4a. First-time runtime build: generates
#     out/opd2515/ipados-27.0.1-24A446/opd2515_ipados27/runtime/{appsync-addon.bin,owner-trust.bundle,data.dbr}
#     (compiles Mesa Turnip ios27, Rust AdrenoMetal bridge, 4K-signed NativeAdrenoMetal.bundle,
#      wallpapers, AppSync/unixnu-appinst/BacklightMode, and merges Apple 24A446 TrustCaches + owner CDHashes).
#     Note: board.toml ships with [os_overrides."ipados-27.0.1-24A446".payload.runtime] enabled = false
#     and omits "AdrenoMetal" from components.include so incremental kernel builds stay fast and do not
#     require Adreno740 kernel archives. For the very first `./unixnu runtime --init-data`:
#       1. Temporarily set enabled = true under [os_overrides."ipados-27.0.1-24A446".payload.runtime]
#          AND temporarily add "AdrenoMetal" to components.include (and ensure tree/patches/mesa/* links
#          to work/UniXNU/patches/mesa/).
#       2. Invoke `scripts/build-boot-runtime.py --request <request.json>` directly (as shown in
#          `skills/opd2515-ipados27-flasher/resources/private-personal-build.yml`, which needs zero board.toml edits!), OR run
#          `./unixnu build runtime kernel --init-data` (note: standalone `./unixnu runtime --init-data`
#          requires `kernel` in the same command to bind `CONFIG_XNU_OWNER_DATA_VOLUME_UUID`).
#       3. Set enabled = false AND remove "AdrenoMetal" from components.include before standalone `./unixnu kernel`
#          (leaving "AdrenoMetal" in components.include causes `./unixnu kernel` to ask for Adreno740).
./unixnu build runtime kernel --init-data
```

Once `runtime/` is generated:
1. *(256 GB / 512 GB Data seed sizing)* If you want a larger blank `DBRDISK1` Data seed (`64`/`96`/`128 GiB` for 256 GB models, `306 GiB` for 512 GB models), grow the base seed upward with [`grow_data_seed.py`](../scripts/grow_data_seed.py) (see [asset-extraction.md](./asset-extraction.md)).
2. *(Recommended — Custom `BlueTool` for iPadOS 27 WCN7750 Bluetooth & `/usr/sbin` overlay)* A bare iPadOS 27 `runtime` build does not stage `sbin/BlueTool` into `appsync-addon.bin`. Without it, stock Apple `/usr/sbin/BlueTool` times out waiting for `AppleOLYHAL` (`kMGQWifiVendor`) and causes `bluetoothd` to emit a ~1 MB `BT BlueTool Stuck (0xbd15dead)` stackshot every ~31 s; additionally, kernel patch `0047` only mounts the `/private/var/ngpu/sbin -> /usr/sbin` overlay when `/private/var/ngpu/sbin/BlueTool` is present. Compile and 4K-sign `board/opd2515/tools/BlueTool.c` for `iphoneos` (`arm64e`), stage it into `appsync-addon.bin`, and append its CDHash to `owner-trust.bundle`:
   ```bash
   RT="<dir>/work/UniXNU/out/opd2515/ipados-27.0.1-24A446/opd2515_ipados27/runtime"
   IOS_SDK="$(xcrun --sdk iphoneos --show-sdk-path)"
   mkdir -p /tmp/opd-bt-stage/sbin
   xcrun --sdk iphoneos clang -arch arm64e -mios-version-min=18.0 -isysroot "$IOS_SDK" \
     -O2 -Wall -Wextra "<dir>/board/opd2515/tools/BlueTool.c" -o /tmp/opd-bt-stage/sbin/BlueTool
   codesign --force --sign - --pagesize 4096 \
     --identifier com.apple.BlueTool \
     --entitlements "<dir>/board/opd2515/tools/BlueTool.entitlements.plist" \
     /tmp/opd-bt-stage/sbin/BlueTool
   BT_CDHASH="$(codesign -dvvv /tmp/opd-bt-stage/sbin/BlueTool 2>&1 | awk -F= '/^CDHash=/{print $2}')"
   python3 "<dir>/work/UniXNU/scripts/addon-add-dir.py" \
     "$RT/appsync-addon.bin" "$RT/appsync-addon.bin" sbin /tmp/opd-bt-stage/sbin
   python3 "<dir>/work/UniXNU/scripts/trust-append-module.py" \
     "$RT/owner-trust.bundle" "$RT/owner-trust.bundle" "$BT_CDHASH"
   ```
3. *(Optional developer-only `opd-debugd`)* `opd-debugd` is a developer TCP diagnostic daemon and is **NOT required** to boot, flash, or use GPU/camera/Wi-Fi/audio. Its staging helper (`board/opd2515/tools/opd-debugd/build_and_stage.py`) expects an `appsync-addon.bin` that already contains `xpc/launchd.plist` (which a bare iPadOS 27 `runtime` build does not generate unless `xpc/launchd.plist` is merged from rootfs `/System/Library/xpc/launchd.plist` first), and runtime launch also relies on `sbin/BlueTool` above so kernel patch `0047` mounts the `/usr/sbin` overlay. Normal users can skip this step completely:
   ```bash
   cd <dir>
   python3 board/opd2515/tools/opd-debugd/build_and_stage.py --compile-only   # optional compile check only
   ```
4. *(Optional companion control app & built-in Store)* Build `OPDControl.ipa` locally (includes hardware toggles, 0-button Android switch, and built-in Store tab with 9 preset sources across AltStore/SideStore/ESign/GitHub Releases — 8 enabled by default + optional aggregator — and 1-tap IPA install):
   ```bash
   python3 tools/ios/OPDControl/build_ipa.py
   ```
5. Pin the generated runtime files in `<dir>/work/UniXNU/unixnu.local.toml` (and keep `enabled = false` under `[os_overrides."ipados-27.0.1-24A446".payload.runtime]` in `board.toml` so future kernel rebuilds preserve your Data UUID and skip recompiling Mesa/Rust):
   ```toml
   owner_trust_cache = "out/opd2515/ipados-27.0.1-24A446/opd2515_ipados27/runtime/owner-trust.bundle"
   gpu_addon         = "out/opd2515/ipados-27.0.1-24A446/opd2515_ipados27/runtime/appsync-addon.bin"
   data_ramdisk      = "out/opd2515/ipados-27.0.1-24A446/opd2515_ipados27/runtime/data-128g.dbr"
   ```

> **Rebuilding only `NativeAdrenoMetal.bundle` after editing `drivers/AdrenoMetal/*`**:
> ```bash
> cd <dir>/work/UniXNU
> python3 scripts/build-adreno-metal-plugin.py --target ios27 --no-replay --reuse-bridge
> ```
> Then verify `codesign --verify --strict --deep build/adreno-metal-plugin27/NativeAdrenoMetal.bundle` (`Page size=4096`), repack `appsync-addon.bin` with `scripts/make-gpu-addon.py` + `scripts/addon-add-dir.py`, and regenerate `owner-trust.bundle` with `scripts/trust-append-module.py` so **every** 4K-signed Mach-O's CDHash matches `owner-trust.bundle` with zero stale hashes.

### Step 5 — Compile Kernel, Verify Drivers & Build Payload

```bash
cd <dir>/work/UniXNU
export PATH="/opt/homebrew/opt/python@3.12/bin:/opt/homebrew/opt/llvm/bin:$PATH"
unset SDKROOT

./unixnu kernel
./unixnu payload
```

What `./unixnu kernel` validates automatically:
- Runs `board/opd2515/scripts/build-opd2515-drivers.py`: compiles all OPD2515 `arm64e` kernel drivers with `-Wall -Wextra -Werror -mgeneral-regs-only`, checks firmware `.pins` SHA-256s, runs `driver_obj_audit.py` (`0` errors, stack bounds, `0` FP/SIMD instructions), and verifies Virtual UVC PAC vtables via `build_uvc_24a446.py`.
- Builds the `fileset-reference` LTO reference and runs `kits/XnuPrelink/emit_prelink.py` against your `24A446` `kernelcache.decompressed` (expected baseline: `missing=2`, `0` new missing symbols).
- Generates `out/opd2515/ipados-27.0.1-24A446/opd2515_ipados27/{kernel/kernel.macho, payload/payload.img}`.

*(Optional — First-time `p16` install only)* Assemble and verify the `14.67 GiB` `SHNGROOT v2` image against the `VROOT01` headers emitted during `./unixnu kernel`:

```bash
cd <dir>
python3 scripts/build_shngroot_ipados27.py
```

*(Optional)* Run host ASan/UBSan unit tests (e.g., `work/UniXNU/tests/macos/test_software_aes_selectors.py`, `tests/power_host_test.cpp`, `tests/agx_surface_gen_host_test.cpp`, `tests/camera_host_test.cpp`, `tests/camera_shim_host_test.mm`).

### Step 6 — Pack Android Boot v0 Image & Stage `full-kit` / 5-File `esp-update`

Pack `out/opd2515-ipados27.img` using `scripts/pack_bootimg.py` (use either locally built EDK2 `UniXNU.efi` / `DarwinBoot.efi` or the open-source EFI binaries under `releases/efi/` from the pinned base repo):

```bash
cd <dir>
python3 scripts/pack_bootimg.py \
  --unixnu-efi releases/efi/UniXNU.efi \
  --payload work/UniXNU/out/opd2515/ipados-27.0.1-24A446/opd2515_ipados27/payload/payload.img \
  --darwinboot-efi releases/efi/DarwinBoot.efi \
  --no-identity-bin \
  --output out/opd2515-ipados27.img
```

> **Per-Device Identity**: Keep `--no-identity-bin` when packing a generic image; `setup_dualboot_p17.py` generates a unique CSPRNG 64-byte `DRID v2` `IDENTITY.BIN` directly on your tablet's `p17`, and `atomic_upgrade_p17.py` preserves it untouched across upgrades. (For `fastboot boot` RAM testing, generate your own gitignored `out/.opd2515-identity.bin` via `pack_bootimg.py --write-identity-bin out/.opd2515-identity.bin --seed <your-private-seed>` — never share or commit it.)

Unpack `out/opd2515-ipados27.img` with this repo's pure-Python [`extract_esp_kit.py`](../scripts/extract_esp_kit.py) (zero `mtools`/`hdiutil` needed):

```bash
# For first-time dual-boot install (`setup_dualboot_p17.py --payload-dir ./local-ipados27-kit`):
python3 <flasher-repo>/skills/opd2515-ipados27-flasher/scripts/extract_esp_kit.py \
  --boot-img <dir>/out/opd2515-ipados27.img \
  --mode full-kit \
  --out ./local-ipados27-kit

# For 5-second atomic p17 upgrade (`atomic_upgrade_p17.py --upgrade-dir ./esp-update --rotate-to-next`):
# Add `--include-vroot` when upgrading across a freshly generated local RSA-3072 root anchor so
# `kernel-stable.macho.vroot` is also rotated (including `stable -> next`) and cold-verified 6/6.
python3 <flasher-repo>/skills/opd2515-ipados27-flasher/scripts/extract_esp_kit.py \
  --boot-img <dir>/out/opd2515-ipados27.img \
  --mode upgrade-5 \
  --include-vroot \
  --out ./esp-update
```

Then proceed directly to **Workflow 2** (`setup_dualboot_p17.py`) or **Workflow 3** (`atomic_upgrade_p17.py --rotate-to-next`) in [SKILL.md](../SKILL.md).

---

## 4. Critical Boot-Arg & Build Pitfalls (Read Before Flashing!)

Builders mixing configs from older community forks often hit avoidable stutter, high thermals, or slow CoreImage blurs. Double-check every item below:

| Pitfall / Setting | Correct Build #72 Requirement | Why It Matters |
|---|---|---|
| **`PE_builtin_boot_args[]` promoted defaults** | `sched-daemon-ecore=1 dpu-hw-vblank=1 ufs-qd=31 bt_irq=3` + Depth/Stencil `m2v-memoryless` + Warm EQ (`audio-eq=warm`) are built-in on Build #72 (`0` `unixnu.toml` bytes spent). | Keeps `unixnu.toml` `args` safely `< 1020 B` (`1018 B` with all 7 App Store / AirDrop / GLES / Music / VRR flags); explicit `=0` / `audio-eq=stock` in `unixnu.toml` always overrides. |
| **`gpuprobe=215`** | Keep **`gpuprobe=215`** (`0x07 \| 0x10 ACD \| 0x40 GPU+HTW LLCC \| 0x80 CPUSS LLCC`; keep `0x20` ACTLR **OFF**). | Bit `0x10` enables GMU `HFI_FEATURE_ACD` + AOP QMP voltage-droop protection and **requires cold GMU boot** (cannot be hot-toggled after boot). Dropping bit `0x10` (e.g., `gpuprobe=199` or `7`) degrades sustained frequency/thermal stability. |
| **`opd-disable-ca-async=1`** | **Do NOT set `opd-disable-ca-async=1`.** | That flag comes from unrelated older community forks. Build #72 uses `dpu-scanout=2 vsync=120 vsync-fixed=1 ca-triple-buffer=1` together with `gop-framebuffer.patch` + `adreno-metal.patch` (`CA_FORCE_TRIPLE_BUFFERED_LATENCY` + single-ring FIFO `waitUntilScheduled` fast path). |
| **`ci-mps=0` without `adreno-metal.patch`** | **Apply `adreno-metal.patch`** and rebuild `NativeAdrenoMetal.bundle` for `ios27`. | Build #72's `adreno-metal.patch` sets `CI_ENABLE_MPS=0` and Depth/Stencil-only `METAL2VULKAN_MEMORYLESS=1` by default on `!TARGET_OS_OSX`, fixes GLVM GLES2 AIR (`0105`), adds Metal 1.x AIR (`0112`–`0115`) + pipeline `.label` propagation + `targetDeviceArchitecture`, and accelerates `CIBoxBlur r=25` **69.3×**. |
| **Core iPadOS 27 `unixnu.toml` args** | Keep `fb-bgra=1 fb-half=2 tu-cb=0 dpu-scanout=2 vsync=120 vsync-fixed=1 ca-triple-buffer=1 awdl=1 lite=1` (plus optional `ios-auth-compat=1 ios-store-compat=1 airdrop-compat=1 agx-gles=1 music-bridge=1 unixnu-fp-pager=1 dpu-vrr=1` = `1018 B`). | Matches [unixnu.toml.template](../resources/unixnu.toml.template). Omit `fb-10bit=1` (unless debugging with `--allow-10bit`), omit macOS Boot Guard keys (`fallback`, `max_failures`, `boot_guard_platform`), keep `[ui] scale = 4`, and keep `args < 1020` bytes. |
| **4K page signing & TrustCache** | Sign every custom Mach-O with `codesign --pagesize 4096` and match CDHashes 1:1 in `owner-trust.bundle`. | iPadOS 27 on OPD2515 runs a 4 KiB page kernel (`CONFIG_XNU_ARM64_16K_PAGES=n`). Missing or 16K-signed CDHashes cause silent AMFI `SIGKILL` of `NativeAdrenoMetal`, `libvulkan_freedreno.dylib`, or helper daemons. |
| **iPadOS 27 camera opt-outs** | Default Build #72 suppresses ANE-less `BWBackgroundBlurNode`/`PTEffect`/`RingLight`/`LensSmudge` Espresso pipelines and `Camera.app` CPU Quagga churn. | Optional debug overrides if needed: `opd-camera-qr=1` (re-enable `Camera.app` QR), `opd-camera-video-effects=1`, or `opd-camera-gpu-metadata=1`. External USB-C webcams are never altered. |
| **Migrating from `ShengUfs` (`Max1ne-Caulfield` Wave 4+5) to Build #72 (`disk1: errno 16`)** | **Do NOT run `data-reset=1` before backing up Wave 4+5 data!** Check `p16` size (`>= 20 GiB + DataSeed + 1 GiB`, i.e., `>= 149.004 GiB` for a `128 GiB` seed) and `usbcon` (`OPD2515-DATA` / `NativeRamBlock`). | `ShengUfs` (`native-ufs-root=1`) anchors `SHNGDATA` from the **tail** of `p16` (`p16.last + 1 - 1 GiB - windowBlocks`), whereas Build #72 `Opd2515RootWindows` (`ufsprobe=1 data-persist=2`) anchors `SHNGDATA` from the **head** (`p16.first + 20 GiB`, with `1 GiB` tail guard). When the offset or `scratch-data.img` `seedHash` differs (or `p16 < 149.004 GiB` for 128 GiB), `NativeRamBlock` refuses to overwrite foreign data (`state=7 Kept` or `state=4 window too small`); because `> 2 GiB` (`isBig`) seeds have no volatile RAM fallback, `disk1s1` mounts read-only from the seed and every write returns `kIOReturnNotReady` (`errno 16 / EBUSY`). Running `data-reset=1` initializes Build #72's `[+20 GiB .. -1 GiB]` window and **will overwrite** overlapping Wave 4+5 `SHNGDATA` blocks. |

---

## 5. Live Post-Boot Telemetry Verification (`usbcon`)

With `usbcon=1` active, connect a data USB-C cable to your Mac and open the CDC-ACM serial console (`/dev/cu.usbmodem*`) to verify every Build #72 subsystem directly from the running kernel:

| `usbcon` Command | What to Verify on a Healthy Build #72 Boot |
|---|---|
| `status` / `reboot status` | Overall boot state; `efisp_switch: probed=1 efisp=1 cur=unixnu` ready for 0-button `reboot android`. |
| `fb` / `dpu vblank status` / `dpu vrr status` | `fb` prints `fb5c` (`dpu-scanout=2` direct flips `cpu=0`, `latch ov=0`), `HUPCF` CB3 (`FSR=0x400`), `optin=1 attached=1 storm=0`, `vrr=1 film=1 hwVb=1`. |
| `gpu` / `gpu deadline` | `gpu` reports idle `ifpc=1 (100%)` (`0 MHz`, `0` faults); `gpu deadline` reports revived `taken > 0`, `boost/raised > 0`. |
| `gpu agx` | `SurfaceGenTable` `peer=0/512(ovf=0)`, `man bad=0 inc=0 rm=0x0`, `cpulock=1 refused=0`. |
| `bt irq` | `mode=3 wanted=3 rc=0x0`, `line 342` 1:1 with `taken`, `lost=0 late=0 doubt=0 gaveUp=0 overruns=0`, steady idle `~10 wakes/s`. |
| `ufs status` | `qd=31 irq=1`, `to=0 resets=0 failed=0`, `/` & `AppCryptex` internal UFS (`MNT_REMOVABLE=0`). |
| `audio` / `rproc audio` / `video status` | `eq=warm stereo=1`, ADSP AudioPD `run=1 errs=0 rec=0/0`, `video` `unk=0`. |
| `thermal gov` / `touch perf` | `profile=bal`, `soc_temp ~36°C` settled idle (`~1.2%` CPU); GT9966 `17.1 MHz` SPI (`tear=0`). |
