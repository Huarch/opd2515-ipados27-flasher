#!/usr/bin/env python3
"""1-minute 100% lossless factory rollback for OPPO Pad Mini (OPD2515) dual-boot.

Safety guarantees:
  1. Verifies backup_dir/SHA256SUMS.txt (4/4 exact match + GPT header signatures)
     BEFORE issuing a single ADB command.
  2. Restores LUN0 backup GPT first (at LAST_LBA - 5) with readback SHA-256 check,
     then primary GPT (at LBA 0) with readback SHA-256 check.
  3. Atomically restores /mnt/vendor/persist/efisp/BOOTENTRIES from BOOTENTRIES.orig
     and removes /mnt/vendor/persist/efisp/UniXNU.efi.
  4. NEVER touches /dev/block/sde88, userdata, or SHNGDATA.

Exit codes:
  0: Factory rollback completed and readback-verified.
  1: Runtime / ADB failure.
  2: Invalid CLI arguments.
  3: Safety-gate refusal (missing backup/SHA256SUMS, wrong device, locked BL, no root).
  4: Backup SHA-256 mismatch or post-write readback verification failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import struct
import subprocess
import sys
import zlib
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
REMOTE_STAGE_DIR = "/data/local/tmp/opd2515-rollback"

REQUIRED_BACKUP_FILES = (
    "sda-gpt-primary.bin",
    "sda-gpt-backup.bin",
    "efisp-sde88.bin",
    "BOOTENTRIES.orig",
)

# Strictly ONLY these 3 files are restored; efisp-sde88.bin is verified in backup
# but NEVER written back to /dev/block/sde88 during dual-boot rollback.
RESTORE_FILES = (
    "sda-gpt-primary.bin",
    "sda-gpt-backup.bin",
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


GPT_HEADER_FMT = "<8sIIIIQQQQ16sQIII"
GPT_HEADER_MIN_SIZE = 92
GPT_REVISION_V1 = 0x00010000


def parse_gpt_header(sector_bytes: bytes, label: str) -> dict[str, Any]:
    """Parse and CRC-validate a 4096-byte UEFI GPT header sector."""
    if len(sector_bytes) != SECTOR_SIZE:
        raise ValueError(f"{label} header sector is {len(sector_bytes)} B, expected {SECTOR_SIZE} B")
    vals = struct.unpack_from(GPT_HEADER_FMT, sector_bytes, 0)
    (
        sig,
        revision,
        hdr_size,
        hdr_crc,
        reserved,
        my_lba,
        alt_lba,
        first_usable,
        last_usable,
        disk_guid,
        part_entry_lba,
        num_entries,
        entry_size,
        part_array_crc,
    ) = vals
    if sig != b"EFI PART":
        raise ValueError(f"{label} missing 'EFI PART' signature")
    if revision != GPT_REVISION_V1 or hdr_size < GPT_HEADER_MIN_SIZE or hdr_size > SECTOR_SIZE or reserved != 0:
        raise ValueError(
            f"{label} unsupported GPT header (rev=0x{revision:08x}, size={hdr_size}, reserved={reserved})"
        )
    check = bytearray(sector_bytes[:hdr_size])
    struct.pack_into("<I", check, 16, 0)
    calc_crc = zlib.crc32(check) & 0xFFFFFFFF
    if calc_crc != hdr_crc:
        raise ValueError(f"{label} GPT header CRC-32 mismatch (got 0x{hdr_crc:08x}, expected 0x{calc_crc:08x})")
    if disk_guid == bytes(16):
        raise ValueError(f"{label} GPT disk GUID is all zeros")
    if entry_size != 128 or not (1 <= num_entries <= 4096):
        raise ValueError(f"{label} unsupported GPT entry geometry (count={num_entries}, width={entry_size})")
    return {
        "my_lba": my_lba,
        "alternate_lba": alt_lba,
        "first_usable_lba": first_usable,
        "last_usable_lba": last_usable,
        "disk_guid": disk_guid.hex(),
        "part_entry_lba": part_entry_lba,
        "num_part_entries": num_entries,
        "part_entry_size": entry_size,
        "part_array_crc32": part_array_crc,
    }


def verify_backup_strict(backup_dir: Path) -> tuple[int, str, dict[str, str], dict[str, Any]]:
    """Verify backup_dir/SHA256SUMS.txt 4/4 exact match + full UEFI GPT header/CRC consistency."""
    if not backup_dir.is_dir():
        return EXIT_SAFETY, f"REFUSED: Backup directory does not exist: {backup_dir}", {}, {}
    sums_path = backup_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        return EXIT_SAFETY, f"REFUSED: Missing {sums_path}; cannot roll back without verified 4/4 backup.", {}, {}

    manifest = parse_sha256sums(sums_path.read_text(encoding="utf-8", errors="replace"))
    verified: dict[str, str] = {}
    for name in REQUIRED_BACKUP_FILES:
        if name not in manifest:
            return EXIT_SAFETY, f"REFUSED: {sums_path} missing required entry '{name}' (need 4/4).", {}, {}
        fp = backup_dir / name
        if not fp.is_file():
            return EXIT_SAFETY, f"REFUSED: Missing backup file {fp} (need 4/4).", {}, {}
        actual = sha256_file(fp)
        if actual != manifest[name]:
            return (
                EXIT_INTEGRITY,
                f"REFUSED: SHA-256 mismatch on {name}: actual={actual} != manifest={manifest[name]}",
                {},
                {},
            )
        verified[name] = actual

    p_bytes = (backup_dir / "sda-gpt-primary.bin").read_bytes()
    b_bytes = (backup_dir / "sda-gpt-backup.bin").read_bytes()
    if len(p_bytes) != PRIMARY_GPT_BYTES:
        return EXIT_INTEGRITY, f"REFUSED: sda-gpt-primary.bin size={len(p_bytes)} B, expected {PRIMARY_GPT_BYTES} B.", {}, {}
    if len(b_bytes) != BACKUP_GPT_BYTES:
        return EXIT_INTEGRITY, f"REFUSED: sda-gpt-backup.bin size={len(b_bytes)} B, expected {BACKUP_GPT_BYTES} B.", {}, {}
    try:
        primary_hdr = parse_gpt_header(p_bytes[SECTOR_SIZE:2 * SECTOR_SIZE], "sda-gpt-primary.bin")
        backup_hdr = parse_gpt_header(b_bytes[4 * SECTOR_SIZE:5 * SECTOR_SIZE], "sda-gpt-backup.bin")
    except ValueError as exc:
        return EXIT_INTEGRITY, f"REFUSED: Invalid backup GPT header: {exc}", {}, {}

    if primary_hdr["my_lba"] != 1 or backup_hdr["alternate_lba"] != 1:
        return (
            EXIT_INTEGRITY,
            (
                f"REFUSED: Backup GPT LBA anchors invalid "
                f"(primary.my_lba={primary_hdr['my_lba']}, backup.alternate_lba={backup_hdr['alternate_lba']}; expected 1)."
            ),
            {},
            {},
        )
    if primary_hdr["alternate_lba"] != backup_hdr["my_lba"] or primary_hdr["alternate_lba"] <= 10:
        return (
            EXIT_INTEGRITY,
            (
                f"REFUSED: Backup primary/backup alternate_lba disagree "
                f"(primary.alternate_lba={primary_hdr['alternate_lba']}, backup.my_lba={backup_hdr['my_lba']})."
            ),
            {},
            {},
        )
    if primary_hdr["disk_guid"] != backup_hdr["disk_guid"]:
        return (
            EXIT_INTEGRITY,
            (
                f"REFUSED: Backup primary/backup disk_guid disagree "
                f"({primary_hdr['disk_guid']} != {backup_hdr['disk_guid']})."
            ),
            {},
            {},
        )
    if (backup_dir / "efisp-sde88.bin").stat().st_size == 0 or (backup_dir / "BOOTENTRIES.orig").stat().st_size == 0:
        return EXIT_INTEGRITY, "REFUSED: Backup artifact is unexpectedly empty (0 bytes).", {}, {}

    gpt_meta = {
        "primary": primary_hdr,
        "backup": backup_hdr,
        "expected_total_lba": primary_hdr["alternate_lba"] + 1,
        "disk_guid": primary_hdr["disk_guid"],
    }
    return EXIT_OK, "Verified 4/4 backup SHA256SUMS.txt and UEFI GPT headers.", verified, gpt_meta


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


def run_rollback(
    backup_dir: Path,
    serial: str | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    report: dict[str, Any] = {
        "ok": False,
        "dry_run": dry_run,
        "backup_dir": str(backup_dir),
        "serial": serial,
        "never_touched": ["/dev/block/sde88", "/dev/block/by-name/userdata", "SHNGDATA"],
    }

    # Gate 1: Strict 4/4 backup SHA-256 + GPT header CRC/consistency pre-check BEFORE touching ADB
    v_code, v_msg, verified, gpt_meta = verify_backup_strict(backup_dir)
    if v_code != EXIT_OK:
        report["error"] = v_msg
        return v_code, report
    report["backup_sha256"] = verified
    report["backup_gpt_total_lba"] = gpt_meta["expected_total_lba"]
    report["backup_gpt_disk_guid"] = gpt_meta["disk_guid"]

    if dry_run:
        report["ok"] = True
        report["planned_steps"] = [
            "Verify device == OPD2515 / OP6548L1, unlocked BL, root uid=0, LUN0 sector size == 4096 B, "
            "and cross-SKU GPT geometry match (primary/backup LBA & disk GUID == live /dev/block/sda).",
            "Push ONLY sda-gpt-primary.bin, sda-gpt-backup.bin, and BOOTENTRIES.orig and verify staged SHA-256.",
            "Restore backup GPT to /dev/block/sda at seek=(LAST_LBA - 5) with conv=notrunc,fsync and verify readback SHA-256.",
            "Restore primary GPT to /dev/block/sda at seek=0 with conv=notrunc,fsync and verify readback SHA-256.",
            "Atomically restore /mnt/vendor/persist/efisp/BOOTENTRIES from BOOTENTRIES.orig and verify SHA-256.",
            "Remove /mnt/vendor/persist/efisp/UniXNU.efi and sync.",
            "NEVER touch /dev/block/sde88, userdata, or SHNGDATA.",
        ]
        return EXIT_OK, report

    # Live execution
    try:
        st = run_adb(["get-state"], serial=serial, timeout=15)
        if st.returncode != 0 or st.stdout.strip() != "device":
            report["error"] = f"ADB device not ready: {st.stderr.strip() or st.stdout.strip()}"
            return EXIT_RUNTIME, report

        model = run_adb(["shell", "getprop", "ro.product.model"], serial=serial, timeout=15).stdout.strip()
        device = run_adb(["shell", "getprop", "ro.product.device"], serial=serial, timeout=15).stdout.strip()
        locked = run_adb(["shell", "getprop", "ro.boot.flash.locked"], serial=serial, timeout=15).stdout.strip()
        vboot = run_adb(["shell", "getprop", "ro.boot.verifiedbootstate"], serial=serial, timeout=15).stdout.strip()
        if model != ALLOWED_MODEL or device != ALLOWED_DEVICE:
            report["error"] = f"REFUSED: Device mismatch ({model!r} / {device!r}); expected OPD2515 / OP6548L1."
            return EXIT_SAFETY, report
        if locked != "0" or vboot.lower() != "orange":
            report["error"] = f"REFUSED: Bootloader not unlocked (locked={locked!r}, verifiedbootstate={vboot!r})."
            return EXIT_SAFETY, report

        id_res = adb_su("id", serial=serial, timeout=15)
        if id_res.returncode != 0 or "uid=0" not in id_res.stdout:
            report["error"] = "REFUSED: Root ADB (uid=0) required."
            return EXIT_SAFETY, report

        geom = adb_su("blockdev --getsize64 /dev/block/sda && blockdev --getss /dev/block/sda", serial=serial)
        glines = [ln.strip() for ln in geom.stdout.splitlines() if ln.strip()]
        if geom.returncode != 0 or len(glines) < 2 or not glines[0].isdigit() or int(glines[1]) != SECTOR_SIZE:
            report["error"] = f"REFUSED: Invalid LUN0 geometry: {geom.stdout.strip()!r}"
            return EXIT_SAFETY, report

        sda_bytes = int(glines[0])
        last_lba = sda_bytes // SECTOR_SIZE
        backup_seek = last_lba - BACKUP_GPT_BLOCKS
        report["last_lba"] = last_lba
        report["backup_gpt_seek"] = backup_seek

        # Cross-SKU / cross-capacity GPT safety gate: backup GPT geometry MUST match live device LUN0!
        p_hdr = gpt_meta["primary"]
        b_hdr = gpt_meta["backup"]
        if (
            p_hdr["my_lba"] != 1
            or p_hdr["alternate_lba"] != last_lba - 1
            or b_hdr["my_lba"] != last_lba - 1
            or b_hdr["alternate_lba"] != 1
            or p_hdr["disk_guid"] != b_hdr["disk_guid"]
        ):
            report["error"] = (
                "HARD REFUSAL: Cross-SKU / capacity GPT geometry mismatch! "
                f"Backup GPT targets total_lba={p_hdr['alternate_lba'] + 1} "
                f"({(p_hdr['alternate_lba'] + 1) * SECTOR_SIZE / (1024 ** 3):.1f} GiB), "
                f"but connected /dev/block/sda has total_lba={last_lba} "
                f"({sda_bytes / (1024 ** 3):.1f} GiB). Zero bytes written."
            )
            return EXIT_SAFETY, report

        # Push ONLY the 3 restored files (NEVER efisp-sde88.bin!)
        adb_su(f"rm -rf {REMOTE_STAGE_DIR} && mkdir -p {REMOTE_STAGE_DIR} && chmod 0777 {REMOTE_STAGE_DIR}", serial=serial, timeout=20)
        for name in RESTORE_FILES:
            pr = run_adb(["push", str(backup_dir / name), f"{REMOTE_STAGE_DIR}/{name}"], serial=serial, timeout=60)
            if pr.returncode != 0:
                report["error"] = f"adb push {name} failed: {pr.stderr.strip() or pr.stdout.strip()}"
                return EXIT_RUNTIME, report

        # Verify device-side staged SHA-256 BEFORE writing anything to disk
        stg_res = adb_su(
            f"cd {REMOTE_STAGE_DIR} && sha256sum sda-gpt-primary.bin sda-gpt-backup.bin BOOTENTRIES.orig",
            serial=serial,
            timeout=30,
        )
        staged = parse_sha256sums(stg_res.stdout)
        for name in RESTORE_FILES:
            if staged.get(name) != verified[name]:
                report["error"] = f"Staged SHA-256 mismatch on {name}: device={staged.get(name)} != local={verified[name]}"
                return EXIT_INTEGRITY, report

        # Restore backup GPT -> primary GPT -> BOOTENTRIES -> remove UniXNU.efi, with immediate readback checks
        restore_cmd = (
            "set -e; "
            f"dd if={REMOTE_STAGE_DIR}/sda-gpt-backup.bin of=/dev/block/sda bs=4096 seek={backup_seek} conv=notrunc,fsync 2>/dev/null; "
            f"dd if={REMOTE_STAGE_DIR}/sda-gpt-primary.bin of=/dev/block/sda bs=4096 seek=0 conv=notrunc,fsync 2>/dev/null; "
            f"cp {REMOTE_STAGE_DIR}/BOOTENTRIES.orig /mnt/vendor/persist/efisp/BOOTENTRIES.tmp; "
            "sync; "
            "mv -f /mnt/vendor/persist/efisp/BOOTENTRIES.tmp /mnt/vendor/persist/efisp/BOOTENTRIES; "
            "rm -f /mnt/vendor/persist/efisp/UniXNU.efi; "
            "sync; "
            f"echo \"$(dd if=/dev/block/sda bs=4096 count={PRIMARY_GPT_BLOCKS} 2>/dev/null | sha256sum | awk '{{print $1}}')  sda-gpt-primary.bin\"; "
            f"echo \"$(dd if=/dev/block/sda bs=4096 skip={backup_seek} count={BACKUP_GPT_BLOCKS} 2>/dev/null | sha256sum | awk '{{print $1}}')  sda-gpt-backup.bin\"; "
            "echo \"$(sha256sum /mnt/vendor/persist/efisp/BOOTENTRIES | awk '{print $1}')  BOOTENTRIES.orig\"; "
            "test ! -e /mnt/vendor/persist/efisp/UniXNU.efi && echo 'UNIXNU_REMOVED=1'"
        )
        res = adb_su(restore_cmd, serial=serial, timeout=90)
        if res.returncode != 0:
            report["error"] = f"Factory rollback failed: {res.stderr.strip() or res.stdout.strip()}"
            return EXIT_INTEGRITY, report

        readback = parse_sha256sums(res.stdout)
        unixnu_removed = "UNIXNU_REMOVED=1" in res.stdout.splitlines()
        for name in RESTORE_FILES:
            if readback.get(name) != verified[name]:
                report["error"] = (
                    f"Rollback readback SHA-256 mismatch on {name}: got {readback.get(name)}, expected {verified[name]}"
                )
                return EXIT_INTEGRITY, report
        if not unixnu_removed:
            report["error"] = "Failed to verify removal of /mnt/vendor/persist/efisp/UniXNU.efi."
            return EXIT_INTEGRITY, report

        report["ok"] = True
        report["readback_verified"] = readback
        report["unixnu_efi_removed"] = True
        report["next_step"] = "Run `adb reboot` to apply the restored LUN0 partition table."
        return EXIT_OK, report
    except FileNotFoundError:
        report["error"] = "adb not found in PATH; install Android Platform-Tools."
        return EXIT_RUNTIME, report
    except subprocess.TimeoutExpired:
        report["error"] = "Timed out during factory rollback."
        return EXIT_RUNTIME, report
    finally:
        if not dry_run:
            try:
                adb_su(f"rm -rf {REMOTE_STAGE_DIR}", serial=serial, timeout=15)
            except Exception:
                pass


def format_human(report: dict[str, Any]) -> str:
    if report.get("dry_run") and report.get("ok"):
        lines = [f"=== OPD2515 Factory Rollback Dry-Run ({report['backup_dir']}) ==="]
        lines.append("  Backup Pre-Check : 4/4 SHA256SUMS.txt + EFI PART signatures OK")
        lines.append("  Never Touched    : " + ", ".join(report["never_touched"]))
        lines.append("  Planned Steps    :")
        for idx, step in enumerate(report.get("planned_steps", []), 1):
            lines.append(f"    {idx}. {step}")
        return "\n".join(lines)
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Rollback failed')}"
    return (
        "OK: Factory LUN0 primary+backup GPT and BOOTENTRIES restored & readback-verified; "
        "/mnt/vendor/persist/efisp/UniXNU.efi removed (sde88/userdata/SHNGDATA untouched). "
        "Run `adb reboot` to finish."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="1-minute lossless factory rollback for OPPO Pad Mini (OPD2515) dual-boot."
    )
    p.add_argument("--backup-dir", required=True, type=Path, help="Verified backup directory with SHA256SUMS.txt (4/4).")
    p.add_argument("--serial", default=None, help="Target ADB device serial (-s SERIAL).")
    p.add_argument("--dry-run", action="store_true", help="Verify 4/4 backup and print planned rollback steps without touching device.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    code, report = run_rollback(
        backup_dir=args.backup_dir,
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
