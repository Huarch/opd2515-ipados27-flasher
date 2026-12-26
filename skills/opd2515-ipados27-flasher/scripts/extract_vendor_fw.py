#!/usr/bin/env python3
"""Read-only vendor firmware & ADSP sensor registry extractor for OPPO Pad Mini (OPD2515).

Extracts YOUR OWN device's proprietary runtime and/or build-time firmware blobs
strictly from rooted stock Android 16 via ADB (never bundled in Git), and packs
`sensors_registry.bin` in-process using the exact `OPDSNSR1` binary format.

Safety guarantee:
  100% READ-ONLY on Android. Never modifies /vendor, /odm, /mnt/vendor/persist,
  or any block device. Rejects non-OPD2515 devices and non-root ADB sessions.

Exit codes:
  0: Extraction (or dry-run) succeeded and SHA256SUMS.txt verified.
  1: Runtime / ADB failure or missing firmware on device.
  2: Invalid CLI arguments.
  3: Safety-gate refusal (wrong model/device, OPD2516, no root, unsafe tar path).
  4: Integrity / archive verification failure.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import shlex
import struct
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2
EXIT_SAFETY = 3
EXIT_INTEGRITY = 4

ALLOWED_MODEL = "OPD2515"
ALLOWED_DEVICE = "OP6548L1"

# Exact OPDSNSR1 archive format (mirror of pack_sensors_registry.py)
OPDSNSR1_MAGIC = b"OPDSNSR1"
OPDSNSR1_HEADER_FMT = "<8sII"
OPDSNSR1_HEADER_SIZE = struct.calcsize(OPDSNSR1_HEADER_FMT)  # 16 bytes
OPDSNSR1_ENTRY_FMT = "<96sII"
OPDSNSR1_ENTRY_SIZE = struct.calcsize(OPDSNSR1_ENTRY_FMT)    # 104 bytes

# SM8845P (alor / OPD2515) fallback /sys/devices/soc0/* read-only values
SYNTHETIC_SOCINFO: dict[str, bytes] = {
    "socinfo/soc_id": b"727\n",
    "socinfo/hw_platform": b"MTP\n",
    "socinfo/platform_subtype": b"Unknown\n",
    "socinfo/platform_subtype_id": b"0\n",
    "socinfo/platform_version": b"65536\n",
    "socinfo/revision": b"1.0\n",
}

SOC0_FIELDS = (
    "soc_id",
    "hw_platform",
    "platform_subtype",
    "platform_subtype_id",
    "platform_version",
    "revision",
)

VPU_SEARCH_PATHS = (
    "/vendor/firmware/vpu40_1v.mbn",
    "/vendor/firmware_mnt/image/vpu40_1v.mbn",
    "/odm/firmware/vpu40_1v.mbn",
)

GPU_FIRMWARE_FILES = (
    "gen80900_gmu.bin",
    "gen80900_sqe.fw",
    "gen80900_zap.mbn",
)
GPU_SEARCH_DIRS = (
    "/vendor/firmware",
    "/vendor/firmware_mnt/image",
    "/odm/firmware",
)

WIFI_BDF_FILES = (
    "bdwlan.elf",
    "regdb.bin",
)
WIFI_SEARCH_DIRS = (
    "/odm/etc/wifi/wcn7750",
    "/vendor/firmware/wcn7750",
    "/vendor/firmware_mnt/image/wcn7750",
)

# Optional BT firmware (XNU normally reads directly from UFS LUN4 bluetooth_a)
BT_OPTIONAL_FILES = (
    "ornbtfw10.tlv",
    "ornbtfw10.mbn",
    "ornnv10.bin",
)
BT_SEARCH_DIRS = (
    "/vendor/bt_firmware/image",
    "/vendor/firmware_mnt/image",
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_extract_tar_bytes(tar_bytes: bytes, dest_dir: Path) -> int:
    """Safely extract regular files from a tar byte stream, blocking path traversal."""
    if not tar_bytes:
        return 0
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    count = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as tf:
        for member in tf.getmembers():
            raw_name = member.name
            if raw_name.startswith("/") or raw_name.startswith("\\"):
                raise PermissionError(f"Unsafe absolute path in tar stream: {raw_name!r}")
            rel = Path(raw_name)
            if ".." in rel.parts:
                raise PermissionError(f"Path traversal detected in tar stream: {raw_name!r}")
            if member.issym() or member.islnk() or member.isdev():
                continue
            target = (dest_root / rel).resolve()
            if target != dest_root and dest_root not in target.parents:
                raise PermissionError(f"Target escapes destination root: {raw_name!r}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is not None:
                    target.write_bytes(src.read())
                    count += 1
    return count


def collect_sensor_registry_files(capture_root: Path) -> list[tuple[str, bytes]]:
    """Collect OPD2515 sensor registry files in exact pack_sensors_registry.py layout."""
    entries: dict[str, bytes] = {}

    # 1. /sys/devices/soc0/* (live-pulled preferred, fallback to SM8845P soc_id=727)
    soc0_dir = capture_root / "soc0"
    for k, default_v in SYNTHETIC_SOCINFO.items():
        fname = k.split("/", 1)[1]
        p = soc0_dir / fname
        if p.is_file() and p.stat().st_size > 0:
            raw = p.read_bytes().replace(b"\r\n", b"\n")
            if not raw.endswith(b"\n"):
                raw += b"\n"
            entries[k] = raw
        else:
            entries[k] = default_v

    # 2. /vendor/etc/sensors/sns_reg_config & config/*
    vendor_sns = capture_root / "vendor" / "etc" / "sensors"
    reg_cfg = vendor_sns / "sns_reg_config"
    if not reg_cfg.is_file():
        raise FileNotFoundError(f"Missing {reg_cfg}")
    entries["sensors/sns_reg.conf"] = reg_cfg.read_bytes()

    cfg_dir = vendor_sns / "config"
    if cfg_dir.is_dir():
        for p in sorted(cfg_dir.iterdir()):
            if not p.is_file():
                continue
            vpath = f"sensors/config/{p.name}"
            if len(vpath.encode("utf-8")) >= 96:
                raise ValueError(f"Virtual path too long (>=96 B): {vpath}")
            entries[vpath] = p.read_bytes()

    # 2b. /odm/etc/sensor/* & /odm/etc/sensor/config/* (OPD2515 board-specific sensors)
    odm_sns = capture_root / "odm" / "etc" / "sensor"
    if not (odm_sns / "config" / "json_list").is_file():
        raise FileNotFoundError(f"Missing OPD2515 ODM sensor configs at {odm_sns / 'config' / 'json_list'}")
    for p in sorted(odm_sns.iterdir()):
        if not p.is_file():
            continue
        vpath = f"odm/sensor/{p.name}"
        if len(vpath.encode("utf-8")) >= 96:
            raise ValueError(f"Virtual path too long (>=96 B): {vpath}")
        entries[vpath] = p.read_bytes()
    for p in sorted((odm_sns / "config").iterdir()):
        if not p.is_file():
            continue
        vpath = f"odm/config/{p.name}"
        if len(vpath.encode("utf-8")) >= 96:
            raise ValueError(f"Virtual path too long (>=96 B): {vpath}")
        entries[vpath] = p.read_bytes()

    # 3. /mnt/vendor/persist/sensors/registry/{sns_reg_version, parsed_file_list.csv}
    persist_root = capture_root / "mnt" / "vendor" / "persist" / "sensors" / "registry"
    for fname in ("sns_reg_version", "parsed_file_list.csv"):
        p = persist_root / fname
        if not p.is_file():
            raise FileNotFoundError(f"Missing {p}")
        entries[f"sensors/regroot/{fname}"] = p.read_bytes()

    # 4. /mnt/vendor/persist/sensors/registry/registry/*
    reg_dir = persist_root / "registry"
    if not reg_dir.is_dir():
        raise FileNotFoundError(f"Missing {reg_dir}")
    for p in sorted(reg_dir.iterdir()):
        if not p.is_file():
            continue
        vpath = f"sensors/registry/{p.name}"
        if len(vpath.encode("utf-8")) >= 96:
            raise ValueError(f"Virtual path too long (>=96 B): {vpath}")
        entries[vpath] = p.read_bytes()

    return sorted(entries.items(), key=lambda kv: kv[0].encode("utf-8"))


def build_opdsnsr1_archive(items: list[tuple[str, bytes]]) -> bytes:
    """Pack sorted (vpath, bytes) pairs into deterministic OPDSNSR1 archive."""
    count = len(items)
    data_start = OPDSNSR1_HEADER_SIZE + count * OPDSNSR1_ENTRY_SIZE
    cursor = (data_start + 3) & ~3

    table = bytearray()
    payload = bytearray()
    if cursor > data_start:
        payload.extend(b"\x00" * (cursor - data_start))

    for vpath, blob in items:
        path_b = vpath.encode("utf-8")
        if len(path_b) >= 96:
            raise ValueError(f"Virtual path too long (>=96 B): {vpath}")
        table.extend(struct.pack(OPDSNSR1_ENTRY_FMT, path_b, cursor, len(blob)))
        payload.extend(blob)
        cursor += len(blob)
        pad = (4 - (cursor & 3)) & 3
        if pad:
            payload.extend(b"\x00" * pad)
            cursor += pad

    total_bytes = OPDSNSR1_HEADER_SIZE + len(table) + len(payload)
    if total_bytes != cursor:
        raise ValueError(f"OPDSNSR1 size invariant failed: {total_bytes} != {cursor}")
    header = struct.pack(OPDSNSR1_HEADER_FMT, OPDSNSR1_MAGIC, count, total_bytes)
    return bytes(header) + bytes(table) + bytes(payload)


def verify_opdsnsr1_archive(blob: bytes) -> dict[str, Any]:
    """Verify structural integrity of an OPDSNSR1 binary blob."""
    if len(blob) < OPDSNSR1_HEADER_SIZE:
        raise ValueError("OPDSNSR1 blob truncated (<16 B)")
    magic, count, total_bytes = struct.unpack_from(OPDSNSR1_HEADER_FMT, blob, 0)
    if magic != OPDSNSR1_MAGIC:
        raise ValueError(f"Invalid OPDSNSR1 magic: {magic!r}")
    if total_bytes != len(blob):
        raise ValueError(f"OPDSNSR1 totalBytes mismatch: header={total_bytes}, actual={len(blob)}")
    table_end = OPDSNSR1_HEADER_SIZE + count * OPDSNSR1_ENTRY_SIZE
    if table_end > len(blob):
        raise ValueError("OPDSNSR1 entry table exceeds archive size")
    paths: list[str] = []
    for i in range(count):
        raw_path, off, sz = struct.unpack_from(OPDSNSR1_ENTRY_FMT, blob, OPDSNSR1_HEADER_SIZE + i * OPDSNSR1_ENTRY_SIZE)
        vpath = raw_path.split(b"\x00", 1)[0].decode("utf-8")
        if (off & 3) != 0 or off < table_end or off + sz > len(blob):
            raise ValueError(f"OPDSNSR1 entry {vpath!r} out of bounds or unaligned (off={off}, sz={sz})")
        paths.append(vpath)
    if paths != sorted(paths, key=lambda s: s.encode("utf-8")):
        raise ValueError("OPDSNSR1 entries are not sorted lexicographically")
    return {"magic": "OPDSNSR1", "entry_count": count, "total_bytes": total_bytes, "sha256": sha256_bytes(blob)}


def pack_sensors_registry(capture_root: Path) -> tuple[bytes, dict[str, Any]]:
    items = collect_sensor_registry_files(capture_root)
    blob = build_opdsnsr1_archive(items)
    meta = verify_opdsnsr1_archive(blob)
    return blob, meta


def build_adb_cmd(args: list[str], serial: str | None = None) -> list[str]:
    cmd = ["adb"]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    return cmd


def run_adb_text(args: list[str], serial: str | None = None, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        build_adb_cmd(args, serial),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def run_adb_bytes(args: list[str], serial: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        build_adb_cmd(args, serial),
        capture_output=True,
        text=False,
        timeout=timeout,
        check=False,
    )


def adb_su_text(remote_cmd: str, serial: str | None = None, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return run_adb_text(["shell", f"su -c {shlex.quote(remote_cmd)}"], serial=serial, timeout=timeout)


def adb_exec_out_su(remote_cmd: str, serial: str | None = None, timeout: int = 90) -> subprocess.CompletedProcess[bytes]:
    return run_adb_bytes(["exec-out", f"su -c {shlex.quote(remote_cmd)}"], serial=serial, timeout=timeout)


def find_first_remote_file(candidates: tuple[str, ...], serial: str | None = None) -> str | None:
    quoted = " ".join(shlex.quote(p) for p in candidates)
    res = adb_su_text(f"for p in {quoted}; do if [ -f \"$p\" ]; then echo \"$p\"; break; fi; done", serial=serial)
    if res.returncode != 0:
        return None
    line = res.stdout.strip().splitlines()[0].strip() if res.stdout.strip() else ""
    return line or None


def pull_remote_blob(remote_path: str, serial: str | None = None) -> bytes:
    res = adb_exec_out_su(f"cat {shlex.quote(remote_path)}", serial=serial, timeout=90)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"Failed reading {remote_path} from device (rc={res.returncode})")
    return res.stdout


def run_extract(
    out_dir: Path,
    mode: str = "runtime",
    serial: str | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    if mode not in ("runtime", "build"):
        return EXIT_USAGE, {"ok": False, "error": f"--mode must be 'runtime' or 'build' (got {mode!r})"}

    report: dict[str, Any] = {
        "ok": False,
        "dry_run": dry_run,
        "mode": mode,
        "out_dir": str(out_dir),
        "serial": serial,
        "files": {},
        "optional_missing": [],
    }

    if dry_run:
        steps = [
            "Verify connected Android ADB device == OPD2515 / OP6548L1 and root `su -c id` -> uid=0 (100% read-only).",
            f"Locate and stream Iris 4 video firmware (`vpu40_1v.mbn`) from {', '.join(VPU_SEARCH_PATHS)}.",
            "Read /sys/devices/soc0/* (fallback SM8845P soc_id=727), /vendor/etc/sensors, /odm/etc/sensor, "
            "and /mnt/vendor/persist/sensors/registry via read-only tar streams.",
            "Pack deterministic `OPDSNSR1` archive -> sensors_registry.bin in-process.",
        ]
        if mode == "build":
            steps.extend([
                f"Extract GPU firmware ({', '.join(GPU_FIRMWARE_FILES)}) from {', '.join(GPU_SEARCH_DIRS)}.",
                f"Extract Wi-Fi BDF/RegDB ({', '.join(WIFI_BDF_FILES)}) from {', '.join(WIFI_SEARCH_DIRS)}.",
                f"Optionally extract BT firmware ({', '.join(BT_OPTIONAL_FILES)}) if present under {', '.join(BT_SEARCH_DIRS)}.",
            ])
        steps.append(f"Write SHA256SUMS.txt and manifest.json into {out_dir} (zero blobs ever committed to Git).")
        report["ok"] = True
        report["planned_steps"] = steps
        return EXIT_OK, report

    # Gate 1: ADB device + OPD2515 / OP6548L1 + root
    try:
        st = run_adb_text(["get-state"], serial=serial, timeout=15)
        if st.returncode != 0 or st.stdout.strip() != "device":
            report["error"] = f"ADB device not ready: {st.stderr.strip() or st.stdout.strip()}"
            return EXIT_RUNTIME, report

        model = run_adb_text(["shell", "getprop", "ro.product.model"], serial=serial, timeout=15).stdout.strip()
        device = run_adb_text(["shell", "getprop", "ro.product.device"], serial=serial, timeout=15).stdout.strip()
        if model != ALLOWED_MODEL or device != ALLOWED_DEVICE:
            report["error"] = (
                f"REFUSED: Device mismatch (model={model!r}, device={device!r}); "
                f"expected {ALLOWED_MODEL!r} / {ALLOWED_DEVICE!r}."
            )
            return EXIT_SAFETY, report

        id_res = adb_su_text("id", serial=serial, timeout=15)
        if id_res.returncode != 0 or "uid=0" not in id_res.stdout:
            report["error"] = "REFUSED: Root ADB (su -c id -> uid=0) required to read /mnt/vendor/persist/sensors/registry."
            return EXIT_SAFETY, report

        out_dir.mkdir(parents=True, exist_ok=True)
        extracted: dict[str, dict[str, Any]] = {}

        def record_file(rel_path: str, data: bytes, source: str) -> None:
            dest = out_dir / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            extracted[rel_path] = {
                "bytes": len(data),
                "sha256": sha256_bytes(data),
                "source": source,
            }

        # 1. Iris 4 VPU firmware
        vpu_src = find_first_remote_file(VPU_SEARCH_PATHS, serial=serial)
        if not vpu_src:
            report["error"] = f"Could not find vpu40_1v.mbn under {', '.join(VPU_SEARCH_PATHS)}."
            return EXIT_RUNTIME, report
        vpu_data = pull_remote_blob(vpu_src, serial=serial)
        vpu_rel = "video-firmware/vpu40_1v.mbn" if mode == "build" else "vpu40_1v.mbn"
        record_file(vpu_rel, vpu_data, vpu_src)

        # 2. ADSP Sensor Registry -> OPDSNSR1
        with tempfile.TemporaryDirectory(prefix=".opd2515-sns-") as td:
            stage = Path(td)
            soc0_dir = stage / "soc0"
            soc0_dir.mkdir(parents=True, exist_ok=True)
            for field in SOC0_FIELDS:
                res = adb_exec_out_su(f"cat /sys/devices/soc0/{field} 2>/dev/null || true", serial=serial, timeout=15)
                if res.returncode == 0 and res.stdout.strip():
                    (soc0_dir / field).write_bytes(res.stdout)

            tar_specs = [
                ("tar -cf - -C /vendor/etc sensors 2>/dev/null", stage / "vendor" / "etc"),
                ("tar -cf - -C /odm/etc sensor 2>/dev/null", stage / "odm" / "etc"),
                ("tar -cf - -C /mnt/vendor/persist/sensors registry 2>/dev/null", stage / "mnt" / "vendor" / "persist" / "sensors"),
            ]
            for tar_cmd, dst in tar_specs:
                tres = adb_exec_out_su(tar_cmd, serial=serial, timeout=90)
                if tres.returncode != 0 or not tres.stdout:
                    report["error"] = f"Failed streaming sensor files via `{tar_cmd}` (rc={tres.returncode})."
                    return EXIT_RUNTIME, report
                safe_extract_tar_bytes(tres.stdout, dst)

            sns_blob, sns_meta = pack_sensors_registry(stage)
            sns_rel = "sensors-registry/sensors_registry.bin" if mode == "build" else "sensors_registry.bin"
            record_file(sns_rel, sns_blob, "packed:OPDSNSR1(/vendor/etc/sensors+/odm/etc/sensor+/mnt/vendor/persist/sensors/registry)")
            report["sensors_registry"] = sns_meta

        # 3. Build-time GPU, Wi-Fi BDF, and optional BT firmware
        if mode == "build":
            for fname in GPU_FIRMWARE_FILES:
                cands = tuple(f"{d}/{fname}" for d in GPU_SEARCH_DIRS)
                src = find_first_remote_file(cands, serial=serial)
                if not src:
                    report["error"] = f"Could not find GPU firmware {fname} under {', '.join(GPU_SEARCH_DIRS)}."
                    return EXIT_RUNTIME, report
                record_file(f"gpu-firmware/{fname}", pull_remote_blob(src, serial=serial), src)

            for fname in WIFI_BDF_FILES:
                cands = tuple(f"{d}/{fname}" for d in WIFI_SEARCH_DIRS)
                src = find_first_remote_file(cands, serial=serial)
                if not src:
                    report["error"] = f"Could not find Wi-Fi BDF {fname} under {', '.join(WIFI_SEARCH_DIRS)}."
                    return EXIT_RUNTIME, report
                record_file(f"wifi-bdf/{fname}", pull_remote_blob(src, serial=serial), src)

            for fname in BT_OPTIONAL_FILES:
                cands = tuple(f"{d}/{fname}" for d in BT_SEARCH_DIRS)
                src = find_first_remote_file(cands, serial=serial)
                if src:
                    record_file(f"bt-firmware/{fname}", pull_remote_blob(src, serial=serial), src)
                else:
                    report["optional_missing"].append(f"bt-firmware/{fname}")

        # 4. Write SHA256SUMS.txt + manifest.json and verify back from disk
        sums_lines = [f"{extracted[rel]['sha256']}  {rel}" for rel in sorted(extracted)]
        (out_dir / "SHA256SUMS.txt").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")

        for rel, meta in extracted.items():
            if sha256_file(out_dir / rel) != meta["sha256"]:
                report["error"] = f"Post-write SHA-256 verification failed on {rel}."
                return EXIT_INTEGRITY, report

        report["ok"] = True
        report["files"] = extracted
        manifest_out = {
            "device": f"{ALLOWED_MODEL}/{ALLOWED_DEVICE}",
            "mode": mode,
            "files": extracted,
            "optional_missing": report["optional_missing"],
        }
        if "sensors_registry" in report:
            manifest_out["sensors_registry"] = report["sensors_registry"]
        (out_dir / "manifest.json").write_text(json.dumps(manifest_out, indent=2) + "\n", encoding="utf-8")
        return EXIT_OK, report
    except PermissionError as exc:
        report["error"] = f"REFUSED: {exc}"
        return EXIT_SAFETY, report
    except FileNotFoundError as exc:
        if exc.filename == "adb":
            report["error"] = "adb not found in PATH; install Android Platform-Tools."
            return EXIT_RUNTIME, report
        report["error"] = f"Missing required sensor registry source: {exc}"
        return EXIT_RUNTIME, report
    except (RuntimeError, ValueError, tarfile.TarError, subprocess.TimeoutExpired) as exc:
        report["error"] = str(exc)
        return EXIT_RUNTIME, report


def format_human(report: dict[str, Any]) -> str:
    if report.get("dry_run") and report.get("ok"):
        lines = [f"=== OPD2515 Vendor Firmware Extraction Dry-Run (mode={report['mode']}) ==="]
        for idx, step in enumerate(report.get("planned_steps", []), 1):
            lines.append(f"  {idx}. {step}")
        return "\n".join(lines)
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Extraction failed')}"
    lines = [f"OK: Extracted {len(report['files'])} own-device firmware files ({report['mode']}) -> {report['out_dir']}:"]
    for rel, meta in sorted(report["files"].items()):
        lines.append(f"  {rel:38s} {meta['bytes']:10d} B  sha256={meta['sha256'][:16]}...")
    if report.get("sensors_registry"):
        sr = report["sensors_registry"]
        lines.append(f"  OPDSNSR1 archive: {sr['entry_count']} entries, {sr['total_bytes']} B verified.")
    lines.append("  Manifests: SHA256SUMS.txt, manifest.json (DO NOT commit extracted blobs to Git).")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Read-only extractor for YOUR OWN OPD2515 proprietary firmware & OPDSNSR1 sensor registry."
    )
    p.add_argument("--out", required=True, type=Path, help="Local output directory for extracted firmware + SHA256SUMS.txt.")
    p.add_argument(
        "--mode",
        choices=("runtime", "build"),
        default="runtime",
        help="runtime: vpu40_1v.mbn + sensors_registry.bin; build: adds GPU/Wi-Fi BDF (+ optional BT).",
    )
    p.add_argument("--serial", default=None, help="Target ADB device serial (-s SERIAL).")
    p.add_argument("--dry-run", action="store_true", help="Print planned read-only extraction steps without touching ADB.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    code, report = run_extract(out_dir=args.out, mode=args.mode, serial=args.serial, dry_run=args.dry_run)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
