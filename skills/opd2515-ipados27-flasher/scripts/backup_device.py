#!/usr/bin/env python3
"""Mandatory read-only backup tool for OPPO Pad Mini (OPD2515) dual-boot.

Captures and cold-verifies the exact 4 factory recovery artifacts:
  1. sda-gpt-primary.bin  (first 6 x 4096 B = 24,576 B of /dev/block/sda)
  2. sda-gpt-backup.bin   (last  5 x 4096 B = 20,480 B of /dev/block/sda)
  3. efisp-sde88.bin      (full /dev/block/sde88 LUN4 efisp raw image)
  4. BOOTENTRIES.orig     (/mnt/vendor/persist/efisp/BOOTENTRIES)
  +  SHA256SUMS.txt       (exact 4-entry SHA-256 manifest)

Safety guarantees:
  - 100% READ-ONLY against all block devices and /mnt/vendor/persist/efisp/.
  - Refuses to overwrite an existing verified backup (or partial backup files)
    unless --force is explicitly provided.
  - Verifies exact GPT sizes, 'EFI PART' signatures, device-vs-host SHA-256,
    and performs cold verification after writing SHA256SUMS.txt.

Exit codes:
  0: Backup created and cold-verified 4/4.
  1: Runtime / ADB failure.
  2: Invalid CLI arguments.
  3: Safety-gate refusal (existing backup without --force, wrong device, no root).
  4: Integrity / cold verification failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2
EXIT_SAFETY = 3
EXIT_INTEGRITY = 4

SECTOR_SIZE = 4096
PRIMARY_GPT_BLOCKS = 6
BACKUP_GPT_BLOCKS = 5
PRIMARY_GPT_BYTES = PRIMARY_GPT_BLOCKS * SECTOR_SIZE  # 24,576 B
BACKUP_GPT_BYTES = BACKUP_GPT_BLOCKS * SECTOR_SIZE    # 20,480 B

ALLOWED_MODEL = "OPD2515"
ALLOWED_DEVICE = "OP6548L1"
REMOTE_TMP_DIR = "/data/local/tmp/opd2515-backup"

BACKUP_FILES = (
    "sda-gpt-primary.bin",
    "sda-gpt-backup.bin",
    "efisp-sde88.bin",
    "BOOTENTRIES.orig",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_sha256sums(text: str) -> dict[str, str]:
    sums: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, fname = parts[0].lower(), parts[1].strip()
        if fname.startswith("*"):
            fname = fname[1:]
        if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
            sums[Path(fname).name] = digest
    return sums


def inspect_existing_backup(out_dir: Path) -> dict[str, Any]:
    """Check whether out_dir already contains backup artifacts or a verified backup."""
    present = [name for name in (*BACKUP_FILES, "SHA256SUMS.txt") if (out_dir / name).exists()]
    if not present:
        return {"exists": False, "verified": False, "present": []}
    sums_path = out_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        return {"exists": True, "verified": False, "present": present}
    expected = parse_sha256sums(sums_path.read_text(encoding="utf-8", errors="replace"))
    verified = True
    for name in BACKUP_FILES:
        fp = out_dir / name
        if not fp.is_file() or name not in expected or sha256_file(fp) != expected[name]:
            verified = False
            break
    return {"exists": True, "verified": verified, "present": present}


def validate_gpt_blob(path: Path, expected_bytes: int, header_offset: int, label: str) -> str | None:
    if not path.is_file():
        return f"{label} missing at {path}"
    data = path.read_bytes()
    if len(data) != expected_bytes:
        return f"{label} size={len(data)} B, expected exact {expected_bytes} B"
    if data[header_offset:header_offset + 8] != b"EFI PART":
        return f"{label} missing 'EFI PART' signature at byte offset {header_offset}"
    return None


def build_adb_cmd(args: list[str], serial: str | None = None) -> list[str]:
    cmd = ["adb"]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    return cmd


def run_adb(args: list[str], serial: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        build_adb_cmd(args, serial),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def adb_su(remote_cmd: str, serial: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return run_adb(["shell", f"su -c {shlex.quote(remote_cmd)}"], serial=serial, timeout=timeout)


def run_backup(
    out_dir: Path,
    force: bool = False,
    serial: str | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    report: dict[str, Any] = {
        "ok": False,
        "dry_run": dry_run,
        "out_dir": str(out_dir),
        "serial": serial,
        "files": {},
    }

    # Gate 1: Refuse overwriting existing backup unless --force
    existing = inspect_existing_backup(out_dir)
    if existing["exists"] and not force:
        status_label = "verified 4/4 backup" if existing["verified"] else "existing backup files"
        report["error"] = (
            f"REFUSED: {out_dir} already contains a {status_label} ({', '.join(existing['present'])}). "
            "Pass --force to explicitly overwrite."
        )
        return EXIT_SAFETY, report

    if dry_run:
        report["ok"] = True
        report["planned_steps"] = [
            "Verify device identity (OPD2515 / OP6548L1), root access, and LUN0 4096 B sector size.",
            f"Read-only dump primary GPT (6x4K={PRIMARY_GPT_BYTES} B) from /dev/block/sda.",
            f"Read-only dump backup GPT (5x4K={BACKUP_GPT_BYTES} B at LAST_LBA-5) from /dev/block/sda.",
            "Read-only dump full /dev/block/sde88 (efisp-sde88.bin).",
            "Copy /mnt/vendor/persist/efisp/BOOTENTRIES (BOOTENTRIES.orig).",
            f"Pull all 4 files into {out_dir}, validate EFI PART headers & sizes, write SHA256SUMS.txt.",
            "Cold-verify SHA256SUMS.txt against local disk and live device readback, then clean /data/local/tmp.",
        ]
        return EXIT_OK, report

    # Gate 2: Device identity + root + LUN0 sector geometry
    try:
        st = run_adb(["get-state"], serial=serial, timeout=15)
        if st.returncode != 0 or st.stdout.strip() != "device":
            report["error"] = f"ADB device not ready: {st.stderr.strip() or st.stdout.strip()}"
            return EXIT_RUNTIME, report

        model = run_adb(["shell", "getprop", "ro.product.model"], serial=serial, timeout=15).stdout.strip()
        device = run_adb(["shell", "getprop", "ro.product.device"], serial=serial, timeout=15).stdout.strip()
        if model != ALLOWED_MODEL or device != ALLOWED_DEVICE:
            report["error"] = (
                f"REFUSED: Device mismatch (model={model!r}, device={device!r}); "
                f"expected {ALLOWED_MODEL!r} / {ALLOWED_DEVICE!r}."
            )
            return EXIT_SAFETY, report

        id_res = adb_su("id", serial=serial, timeout=15)
        if id_res.returncode != 0 or "uid=0" not in id_res.stdout:
            report["error"] = "REFUSED: Root ADB (su -c id -> uid=0) required for read-only backup."
            return EXIT_SAFETY, report

        geom = adb_su("blockdev --getsize64 /dev/block/sda && blockdev --getss /dev/block/sda", serial=serial)
        glines = [ln.strip() for ln in geom.stdout.splitlines() if ln.strip()]
        if geom.returncode != 0 or len(glines) < 2 or not glines[0].isdigit() or not glines[1].isdigit():
            report["error"] = f"Failed to read LUN0 geometry: {geom.stdout.strip()!r}"
            return EXIT_RUNTIME, report

        sda_bytes = int(glines[0])
        sector_size = int(glines[1])
        if sector_size != SECTOR_SIZE or sda_bytes < 100 * 1024 ** 3:
            report["error"] = f"REFUSED: Invalid LUN0 geometry (bytes={sda_bytes}, sector_size={sector_size})."
            return EXIT_SAFETY, report

        last_lba = sda_bytes // SECTOR_SIZE
        backup_skip = last_lba - BACKUP_GPT_BLOCKS
        report["lun0_bytes"] = sda_bytes
        report["last_lba"] = last_lba
        report["backup_gpt_lba"] = backup_skip

        # Step 1: Read-only dump to device temp dir + device-side sha256sum
        dump_script = (
            "set -e; "
            f"rm -rf {REMOTE_TMP_DIR} && mkdir -p {REMOTE_TMP_DIR}; "
            f"dd if=/dev/block/sda of={REMOTE_TMP_DIR}/sda-gpt-primary.bin bs=4096 count={PRIMARY_GPT_BLOCKS} 2>/dev/null; "
            f"dd if=/dev/block/sda of={REMOTE_TMP_DIR}/sda-gpt-backup.bin bs=4096 skip={backup_skip} count={BACKUP_GPT_BLOCKS} 2>/dev/null; "
            f"dd if=/dev/block/sde88 of={REMOTE_TMP_DIR}/efisp-sde88.bin bs=4096 2>/dev/null; "
            f"cp /mnt/vendor/persist/efisp/BOOTENTRIES {REMOTE_TMP_DIR}/BOOTENTRIES.orig; "
            f"chmod 644 {REMOTE_TMP_DIR}/*; "
            f"cd {REMOTE_TMP_DIR} && sha256sum sda-gpt-primary.bin sda-gpt-backup.bin efisp-sde88.bin BOOTENTRIES.orig"
        )
        dump_res = adb_su(dump_script, serial=serial, timeout=120)
        if dump_res.returncode != 0:
            report["error"] = f"Device backup dump failed: {dump_res.stderr.strip() or dump_res.stdout.strip()}"
            return EXIT_RUNTIME, report

        device_sums = parse_sha256sums(dump_res.stdout)
        if set(device_sums.keys()) != set(BACKUP_FILES):
            report["error"] = f"Incomplete device SHA-256 output: got {sorted(device_sums.keys())}"
            return EXIT_INTEGRITY, report

        # Step 2: Pull all 4 files into local staging directory
        out_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".opd2515-bk-", dir=str(out_dir)) as stage_raw:
            stage = Path(stage_raw)
            for name in BACKUP_FILES:
                pull_res = run_adb(["pull", f"{REMOTE_TMP_DIR}/{name}", str(stage / name)], serial=serial, timeout=120)
                if pull_res.returncode != 0:
                    report["error"] = f"adb pull {name} failed: {pull_res.stderr.strip() or pull_res.stdout.strip()}"
                    return EXIT_RUNTIME, report

            # Validate GPT blobs & non-empty files
            gpt_err = validate_gpt_blob(stage / "sda-gpt-primary.bin", PRIMARY_GPT_BYTES, SECTOR_SIZE, "sda-gpt-primary.bin")
            if gpt_err:
                report["error"] = f"Integrity error: {gpt_err}"
                return EXIT_INTEGRITY, report
            gpt_err = validate_gpt_blob(stage / "sda-gpt-backup.bin", BACKUP_GPT_BYTES, 4 * SECTOR_SIZE, "sda-gpt-backup.bin")
            if gpt_err:
                report["error"] = f"Integrity error: {gpt_err}"
                return EXIT_INTEGRITY, report
            for name in ("efisp-sde88.bin", "BOOTENTRIES.orig"):
                if (stage / name).stat().st_size == 0:
                    report["error"] = f"Integrity error: {name} is empty (0 bytes)."
                    return EXIT_INTEGRITY, report

            # Verify local SHA-256 == device SHA-256
            local_sums: dict[str, str] = {}
            for name in BACKUP_FILES:
                digest = sha256_file(stage / name)
                if digest != device_sums[name]:
                    report["error"] = (
                        f"Integrity mismatch on pulled {name}: host={digest} != device={device_sums[name]}"
                    )
                    return EXIT_INTEGRITY, report
                local_sums[name] = digest

            # Move atomically into out_dir and write SHA256SUMS.txt
            for name in BACKUP_FILES:
                os.replace(stage / name, out_dir / name)

            sums_lines = [f"{local_sums[name]}  {name}" for name in BACKUP_FILES]
            sums_tmp = stage / "SHA256SUMS.txt"
            sums_tmp.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
            os.replace(sums_tmp, out_dir / "SHA256SUMS.txt")

        # Step 3: Cold verification against disk + fresh direct readback from device
        cold_script = (
            "set -e; "
            f"echo \"$(dd if=/dev/block/sda bs=4096 count={PRIMARY_GPT_BLOCKS} 2>/dev/null | sha256sum | awk '{{print $1}}')  sda-gpt-primary.bin\"; "
            f"echo \"$(dd if=/dev/block/sda bs=4096 skip={backup_skip} count={BACKUP_GPT_BLOCKS} 2>/dev/null | sha256sum | awk '{{print $1}}')  sda-gpt-backup.bin\"; "
            "echo \"$(dd if=/dev/block/sde88 bs=4096 2>/dev/null | sha256sum | awk '{print $1}')  efisp-sde88.bin\"; "
            "echo \"$(sha256sum /mnt/vendor/persist/efisp/BOOTENTRIES | awk '{print $1}')  BOOTENTRIES.orig\""
        )
        cold_res = adb_su(cold_script, serial=serial, timeout=120)
        if cold_res.returncode != 0:
            report["error"] = f"Cold verification readback failed: {cold_res.stderr.strip() or cold_res.stdout.strip()}"
            return EXIT_INTEGRITY, report

        cold_sums = parse_sha256sums(cold_res.stdout)
        manifest_sums = parse_sha256sums((out_dir / "SHA256SUMS.txt").read_text(encoding="utf-8"))
        for name in BACKUP_FILES:
            disk_sha = sha256_file(out_dir / name)
            live_sha = cold_sums.get(name, "")
            if disk_sha != manifest_sums.get(name) or disk_sha != live_sha:
                report["error"] = (
                    f"Cold verification FAILED for {name}: disk={disk_sha}, "
                    f"manifest={manifest_sums.get(name)}, live={live_sha}"
                )
                return EXIT_INTEGRITY, report
            report["files"][name] = {
                "bytes": (out_dir / name).stat().st_size,
                "sha256": disk_sha,
                "cold_verified": True,
            }

        report["ok"] = True
        return EXIT_OK, report
    except FileNotFoundError:
        report["error"] = "adb not found in PATH; install Android Platform-Tools."
        return EXIT_RUNTIME, report
    except subprocess.TimeoutExpired:
        report["error"] = "Timed out during ADB backup operation."
        return EXIT_RUNTIME, report
    finally:
        if not dry_run:
            try:
                adb_su(f"rm -rf {REMOTE_TMP_DIR}", serial=serial, timeout=15)
            except Exception:
                pass


def format_human(report: dict[str, Any]) -> str:
    if report.get("dry_run") and report.get("ok"):
        lines = [f"=== OPD2515 Backup Dry-Run ({report['out_dir']}) ==="]
        for idx, step in enumerate(report.get("planned_steps", []), 1):
            lines.append(f"  {idx}. {step}")
        return "\n".join(lines)
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Backup failed')}"
    lines = [f"OK: Cold-verified 4/4 factory backup in {report['out_dir']}:"]
    for name, meta in report["files"].items():
        lines.append(f"  {name:22s} {meta['bytes']:10d} B  sha256={meta['sha256']}")
    lines.append(f"  SHA256SUMS.txt         written & cold-verified")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Mandatory read-only backup of LUN0 GPT, LUN4 efisp (sde88), and BOOTENTRIES on OPD2515."
    )
    p.add_argument("--out", required=True, type=Path, help="Local directory to store backup files + SHA256SUMS.txt.")
    p.add_argument("--force", action="store_true", help="Allow overwriting an existing backup directory.")
    p.add_argument("--serial", default=None, help="Target ADB device serial (-s SERIAL).")
    p.add_argument("--dry-run", action="store_true", help="Verify overwrite safety gate and print planned steps.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    code, report = run_backup(
        out_dir=args.out,
        force=args.force,
        serial=args.serial,
        dry_run=args.dry_run,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
