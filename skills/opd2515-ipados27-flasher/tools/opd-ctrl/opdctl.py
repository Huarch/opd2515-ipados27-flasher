#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Mac CLI wrapper for pure-software OPD2515 iPadOS 27 remote control.

No ESP32, no p17 reflash, no system process injection.
Uses IOMobileFramebuffer for screenshots and IOHIDUserDevice for native HID input
via opd-debugd's /v1/run-bin endpoint.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import sys
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
DEBUGD_PORT = 2727
CTRL_PORT = 2729
REMOTE_BIN = "/private/var/tmp/opd-ctrl/opd_ctrl"


def read_token(token_file: str | None) -> str:
    env_tok = os.environ.get("OPD_TOKEN", "").strip()
    if env_tok:
        return env_tok
    path_str = token_file or os.environ.get("OPD_TOKEN_FILE", "")
    if not path_str:
        sys.exit("error: set OPD_TOKEN, OPD_TOKEN_FILE, or pass --token-file")
    return pathlib.Path(path_str).expanduser().read_text(encoding="utf-8").strip()


def require_ip(ip: str | None) -> str:
    val = (ip or os.environ.get("OPD_IP", "")).strip()
    if not val:
        sys.exit("error: set OPD_IP or pass --ip <tablet-lan-ip>")
    return val


def debugd_req(
    ip: str,
    token: str,
    path: str,
    data: bytes | None = None,
    content_type: str | None = None,
    timeout: int = 20,
):
    headers = {"X-OPD-Token": token}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(
        f"http://{ip}:{DEBUGD_PORT}{path}",
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def ctrl_req(
    ip: str,
    token: str,
    path: str,
    payload: dict | None = None,
    timeout: int = 10,
):
    headers = {"X-OPD-Token": token}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"http://{ip}:{CTRL_PORT}{path}",
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        ctype = r.headers.get("Content-Type", "")
        raw = r.read()
        if "application/json" in ctype:
            return json.loads(raw.decode("utf-8")), ctype
        return raw, ctype


def ctrl_alive(ip: str, token: str) -> bool:
    try:
        res, _ = ctrl_req(ip, token, "/ping", timeout=2)
        return bool(res.get("ok"))
    except Exception:
        return False


def run_oneshot(ip: str, token: str, bin_path: pathlib.Path, args: list[str], timeout_ms: int = 20000):
    b = bin_path.read_bytes()
    ab64 = base64.b64encode(json.dumps(args).encode("utf-8")).decode("ascii")
    return debugd_req(
        ip,
        token,
        f"/v1/run-bin?timeout_ms={timeout_ms}&args_b64={urllib.parse.quote(ab64)}",
        data=b,
        content_type="application/octet-stream",
        timeout=max(10, timeout_ms // 1000 + 5),
    )


def finish_oneshot(res: dict) -> None:
    if res.get("exit_code") == 0:
        print("ok")
        return
    print(res, file=sys.stderr)
    sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description="OPD2515 pure-software remote controller")
    ap.add_argument("--ip", default=None, help="Tablet LAN IP (or set OPD_IP)")
    ap.add_argument("--token-file", default=None, help="Path to opd-debugd token file (or set OPD_TOKEN / OPD_TOKEN_FILE)")
    ap.add_argument("--bin", default=str(ROOT / "opd_ctrl"), help="Path to compiled opd_ctrl arm64e binary")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("shot", help="Capture screen to jpg/png")
    p.add_argument("out", nargs="?", default="opd_shot.jpg")
    p.add_argument("--max", type=int, default=1024)

    p = sub.add_parser("tap", help="Tap normalized coordinates (0..1)")
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    p.add_argument("--ms", type=int, default=60)

    p = sub.add_parser("swipe", help="Swipe normalized coordinates (0..1)")
    p.add_argument("x1", type=float)
    p.add_argument("y1", type=float)
    p.add_argument("x2", type=float)
    p.add_argument("y2", type=float)
    p.add_argument("--ms", type=int, default=300)
    p.add_argument("--steps", type=int, default=16)

    p = sub.add_parser("key", help="Consumer key: home/power/wake/lock/volup/voldown/mute/play")
    p.add_argument("name")
    p.add_argument("--ms", type=int, default=80)

    p = sub.add_parser("combo", help="Keyboard shortcut (mod bitmask: 8=Cmd, 2=Shift, 1=Ctrl, 4=Opt)")
    p.add_argument("key")
    p.add_argument("--mod", type=int, default=0)

    p = sub.add_parser("type", help="Type ASCII text via virtual USB keyboard")
    p.add_argument("text")

    sub.add_parser("status", help="Check debugd and optional daemon status")
    sub.add_parser("daemon-stop", help="Stop optional fast daemon on tablet")

    args = ap.parse_args()
    ip = require_ip(args.ip)
    token = read_token(args.token_file)
    bin_path = pathlib.Path(args.bin)

    if args.cmd == "shot":
        out = pathlib.Path(args.out)
        fmt = "png" if out.suffix.lower() == ".png" else "jpg"
        if ctrl_alive(ip, token):
            raw, _ = ctrl_req(ip, token, f"/shot?max={args.max}&fmt={fmt}", timeout=15)
            out.write_bytes(raw)
            print(f"saved {out} ({len(raw)} bytes, daemon)")
            return
        remote = "/private/var/tmp/opd_shot." + fmt
        r = run_oneshot(ip, token, bin_path, ["shot", remote, str(args.max)])
        if r.get("exit_code") != 0:
            sys.exit(f"shot failed: {r}")
        try:
            d = debugd_req(ip, token, "/v1/fs/read?path=" + urllib.parse.quote(remote), timeout=20)
            b64_payload = d.get("data_b64") or d.get("data")
            if not isinstance(b64_payload, str) or not b64_payload:
                sys.exit(f"shot read failed: {d}")
            raw = base64.b64decode(b64_payload)
            out.write_bytes(raw)
        finally:
            try:
                debugd_req(
                    ip,
                    token,
                    "/v1/fs/rm",
                    data=json.dumps({"path": remote}).encode("utf-8"),
                    content_type="application/json",
                    timeout=5,
                )
            except Exception:
                pass
        print(f"saved {out} ({len(raw)} bytes, oneshot)")
    elif args.cmd == "tap":
        if ctrl_alive(ip, token):
            print(ctrl_req(ip, token, "/tap", {"x": args.x, "y": args.y, "ms": args.ms})[0])
        else:
            r = run_oneshot(ip, token, bin_path, ["tap", str(args.x), str(args.y), str(args.ms)])
            finish_oneshot(r)
    elif args.cmd == "swipe":
        if ctrl_alive(ip, token):
            print(ctrl_req(ip, token, "/swipe", {"x1": args.x1, "y1": args.y1, "x2": args.x2, "y2": args.y2, "ms": args.ms, "steps": args.steps})[0])
        else:
            r = run_oneshot(ip, token, bin_path, ["swipe", str(args.x1), str(args.y1), str(args.x2), str(args.y2), str(args.ms), str(args.steps)])
            finish_oneshot(r)
    elif args.cmd == "key":
        if ctrl_alive(ip, token):
            print(ctrl_req(ip, token, "/key", {"name": args.name, "ms": args.ms})[0])
        else:
            r = run_oneshot(ip, token, bin_path, ["key", args.name, str(args.ms)])
            finish_oneshot(r)
    elif args.cmd == "combo":
        if ctrl_alive(ip, token):
            print(ctrl_req(ip, token, "/combo", {"mod": args.mod, "key": args.key})[0])
        else:
            r = run_oneshot(ip, token, bin_path, ["combo", str(args.mod), args.key])
            finish_oneshot(r)
    elif args.cmd == "type":
        if ctrl_alive(ip, token):
            print(ctrl_req(ip, token, "/type", {"text": args.text})[0])
        else:
            r = run_oneshot(ip, token, bin_path, ["type", args.text])
            finish_oneshot(r)
    elif args.cmd == "status":
        print("debugd:", debugd_req(ip, token, "/v1/ping", timeout=4))
        print("fast_daemon:", ctrl_alive(ip, token))
    elif args.cmd == "daemon-stop":
        if ctrl_alive(ip, token):
            print(ctrl_req(ip, token, "/stop", timeout=4)[0])
        else:
            print("not running")


if __name__ == "__main__":
    main()
