# opd-ctrl — Pure-software OPD2515 iPadOS 27 remote control

Pure-software screenshot and native HID input control for **OPPO Pad Mini (`OPD2515`)** running iPadOS 27 (`24A446`) with `opd-debugd` — **no ESP32, no `p17` reflash, no system process injection**.

## How it works

- **Screen capture**: `IOMobileFramebufferGetMainDisplay` → `IOMobileFramebufferCopyLayerDisplayedSurface(conn, 0, &surf)` reads the native `1680×2520` BGRA `IOSurface` and encodes scaled JPEG/PNG via `CoreGraphics` + `ImageIO`.
- **Input injection**: `IOHIDUserDeviceCreate` registers three native virtual HID devices (`authenticated; builtIn` via `AppleUserHIDEventDriver` / `backboardd`):
  - Touch screen (`0x0D/0x04`): `tap` and `swipe` in normalized coordinates `[0..1]`
  - Consumer keys (`0x0C/0x01`): `home`, `power`/`wake`/`lock`, `volup`, `voldown`, `mute`, `play`
  - 6KRO USB keyboard (`0x01/0x06`): ASCII typing (`type`) and shortcuts (`combo`, e.g., `Cmd+Space`)
- **Transport**: Invokes `opd-debugd`'s `POST /v1/run-bin` endpoint (authenticated with `X-OPD-Token`). Note: `POST /v1/run-dylib` is currently blocked by `System Policy` (`deny(1) file-map-executable /private/var/tmp/opd-debug.app/mod_*.dylib`), even with `?resign=1`; running a standalone executable via `/v1/run-bin` works cleanly (see issue #6).

## Build (macOS with Xcode iPhoneOS SDK)

```bash
SDK="$(xcrun --sdk iphoneos --show-sdk-path)"
xcrun clang -target arm64e-apple-ios27.0 -isysroot "$SDK" \
  -fobjc-arc -O2 -Wall -Wextra \
  -framework Foundation -framework CoreGraphics -framework ImageIO \
  opd_ctrl.m -o opd_ctrl
codesign --force --sign - --pagesize 4096 --digest-algorithm sha256 \
  --identifier org.unixnu.opd-ctrl --entitlements opd_ctrl.ent opd_ctrl
```

## Usage

Set `OPD_IP` and either `OPD_TOKEN_FILE` or `OPD_TOKEN` (never commit tokens):

```bash
export OPD_IP="<tablet-lan-ip>"
export OPD_TOKEN_FILE="/path/to/.token"

python3 opdctl.py shot screen.jpg --max 1024
python3 opdctl.py key power          # wake screen from deep sleep
python3 opdctl.py key home           # home / unlock
python3 opdctl.py tap 0.50 0.50      # normalized (0..1)
python3 opdctl.py swipe 0.20 0.50 0.80 0.50 --ms 300 --steps 16
python3 opdctl.py combo space --mod 8
python3 opdctl.py type "Hello"
```

## License

MIT (standalone contributor tool; repository core scripts use MITNC-1.0).
