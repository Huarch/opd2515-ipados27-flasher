#!/usr/bin/env python3
"""First-time lossless untethered dual-boot installer (p17 unixnu_esp) for OPD2515 iPadOS 27.

Ironclad safety gates:
  1. HARD-LOCKED GPT type 0700 (Microsoft Basic Data EBD0A0A2-B9E5-4433-87C0-68B6B72699C7).
     HARD-REFUSES EF00 (C12A7328-F81F-11D2-BA4B-00A0C93EC93B) to prevent hijacking LUN4 sde88.
  2. Requires a locally verified 4/4 backup (backup_dir/SHA256SUMS.txt) BEFORE touching ADB.
  3. Rejects macOS Boot Guard keys (`fallback`, `max_failures`, `boot_guard_platform`) and
     `fb-10bit=1` (unless --allow-10bit) in unixnu.toml, plus enforces boot-args < 1020 bytes.
  4. Generates a UNIQUE per-device 64-byte DRID v2 IDENTITY.BIN via secrets.token_bytes(32)
     (exact byte-for-byte mirror of DarwinIdentity.h; NEVER uses a hardcoded ECID).
  5. NEVER touches /dev/block/sde88, boot_a, boot_b, abl_*, xbl_*, or userdata.

Exit codes:
  0: Setup (or dry-run) succeeded and verified cleanly.
  1: Runtime / ADB execution failure.
  2: Invalid CLI arguments or missing local payload files.
  3: Safety-gate refusal (missing/corrupt backup, EF00 rejected, wrong device, Boot Guard/10-bit
     rejected, insufficient p16 headroom).
  4: Post-write integrity / sgdisk / cold-read verification failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import shlex
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.9/3.10 fallback
    tomllib = None  # type: ignore[assignment]

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2
EXIT_SAFETY = 3
EXIT_INTEGRITY = 4

GIB = 1024 ** 3
MIB = 1024 ** 2
SECTOR_SIZE = 4096
P17_SIZE_BYTES = 512 * MIB
P17_SECTORS_4K = P17_SIZE_BYTES // SECTOR_SIZE  # 131,072 sectors (1 MiB aligned)
ALIGN_1MIB_SECTORS = MIB // SECTOR_SIZE         # 256 sectors

ALLOWED_MODEL = "OPD2515"
ALLOWED_DEVICE = "OP6548L1"

ALLOWED_P17_TYPE_CODE = "0700"
ALLOWED_P17_TYPE_GUID = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
FORBIDDEN_EF00_CODE = "EF00"
FORBIDDEN_EF00_GUID = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"

FORBIDDEN_BOOT_GUARD_KEYS = ("fallback", "max_failures", "boot_guard_platform")
MAX_BOOT_ARGS_BYTES = 1019

PRIMARY_GPT_BYTES = 6 * SECTOR_SIZE
BACKUP_GPT_BYTES = 5 * SECTOR_SIZE
REQUIRED_BACKUP_FILES = (
    "sda-gpt-primary.bin",
    "sda-gpt-backup.bin",
    "efisp-sde88.bin",
    "BOOTENTRIES.orig",
)

# DRID v2 exact layout (mirror of DarwinIdentity.h / pack_bootimg.py)
DRID_MAGIC = b"DRID"
DRID_VERSION = 2
DRID_SIZE = 64
DRID_ECID_LEN = 8
DRID_MAC_LEN = 6
DRID_SERIAL_LEN = 10
DRID_MLB_LEN = 17
DRID_SEED_ALPHA = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

REMOTE_STAGE_DIR = "/data/local/tmp/opd2515-setup-p17"
REMOTE_MNT_DIR = "/data/local/tmp/opd2515-esp-mnt"

SLOT_SUFFIXES = ("", ".adt", ".gpuaddon", ".trustcache")
OPTIONAL_SUFFIXES = (".vroot",)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_upper_alnum(b: int) -> bool:
    return (0x30 <= b <= 0x39) or (0x41 <= b <= 0x5A)


def validate_drid_v2(data: bytes, label: str = "IDENTITY.BIN") -> dict[str, str]:
    """Validate a 64-byte DRID v2 binary record matching DarwinIdentityParse()."""
    if len(data) != DRID_SIZE:
        raise ValueError(f"{label} size is {len(data)} bytes, expected {DRID_SIZE}")
    if data[:4] != DRID_MAGIC or struct.unpack_from("<H", data, 4)[0] != DRID_VERSION or data[6:8] != b"\x00\x00":
        raise ValueError(f"{label} invalid DRID v2 header")
    crc_calc = zlib.crc32(data[:60]) & 0xFFFFFFFF
    crc_stored = struct.unpack_from("<I", data, 60)[0]
    if crc_calc != crc_stored:
        raise ValueError(f"{label} CRC-32 mismatch (got 0x{crc_stored:08x}, expected 0x{crc_calc:08x})")
    if any(data[22:28]) or any(data[55:60]):
        raise ValueError(f"{label} non-zero reserved bytes")
    ecid = data[8:16]
    if not any(ecid):
        raise ValueError(f"{label} ECID must be non-zero")
    mac = data[16:22]
    if not any(mac) or (mac[0] & 1) != 0:
        raise ValueError(f"{label} MAC must be non-zero unicast")
    serial_b = data[28:38]
    if not all(_is_upper_alnum(b) for b in serial_b):
        raise ValueError(f"{label} serial must be {DRID_SERIAL_LEN} uppercase ASCII alnum chars")
    mlb_b = data[38:55]
    if not all(_is_upper_alnum(b) for b in mlb_b):
        raise ValueError(f"{label} MLB must be {DRID_MLB_LEN} uppercase ASCII alnum chars")
    return {
        "ecid": ecid.hex(),
        "mac": ":".join(f"{b:02x}" for b in mac),
        "serial": serial_b.decode("ascii"),
        "mlb": mlb_b.decode("ascii"),
    }


def pack_drid_v2(ecid: bytes, mac: bytes, serial: str, mlb: str) -> bytes:
    """Pack a validated 64-byte DRID v2 record matching DarwinIdentityPack()."""
    if len(ecid) != DRID_ECID_LEN:
        raise ValueError(f"ECID must be {DRID_ECID_LEN} bytes (got {len(ecid)})")
    if len(mac) != DRID_MAC_LEN:
        raise ValueError(f"MAC must be {DRID_MAC_LEN} bytes (got {len(mac)})")
    serial_b = serial.encode("ascii")
    mlb_b = mlb.encode("ascii")
    if len(serial_b) != DRID_SERIAL_LEN:
        raise ValueError(f"serial must be {DRID_SERIAL_LEN} ASCII chars (got {len(serial_b)})")
    if len(mlb_b) != DRID_MLB_LEN:
        raise ValueError(f"MLB must be {DRID_MLB_LEN} ASCII chars (got {len(mlb_b)})")
    buf = bytearray(DRID_SIZE)
    buf[0:4] = DRID_MAGIC
    struct.pack_into("<H", buf, 4, DRID_VERSION)
    buf[8:16] = ecid
    buf[16:22] = mac
    buf[28:38] = serial_b
    buf[38:55] = mlb_b
    struct.pack_into("<I", buf, 60, zlib.crc32(buf[:60]) & 0xFFFFFFFF)
    out = bytes(buf)
    validate_drid_v2(out, "packed DRID v2")
    return out


def derive_drid_v2_from_seed(seed: bytes) -> bytes:
    """Derive a 64-byte DRID v2 record deterministically, matching DarwinIdentityFromSeed()."""
    if not seed:
        raise ValueError("identity seed must be non-empty")
    h0 = hashlib.sha256(b"unixnu-darwin-identity-v2:" + seed).digest()
    h1 = hashlib.sha256(b"unixnu-darwin-identity-v2-ext:" + seed).digest()
    ecid = bytearray(h0[:DRID_ECID_LEN])
    if not any(ecid):
        ecid[0] = 1
    mac = bytearray(h0[8:8 + DRID_MAC_LEN])
    mac[0] = (mac[0] & 0xFE) | 0x02
    serial = "".join(DRID_SEED_ALPHA[h0[14 + i] & 31] for i in range(DRID_SERIAL_LEN))
    mlb = "".join(DRID_SEED_ALPHA[h1[i] & 31] for i in range(DRID_MLB_LEN))
    return pack_drid_v2(bytes(ecid), bytes(mac), serial, mlb)


def generate_unique_drid_v2() -> bytes:
    """Generate a cryptographically unique 64-byte DRID v2 IDENTITY.BIN via secrets.token_bytes."""
    return derive_drid_v2_from_seed(secrets.token_bytes(32))


def validate_p17_gpt_type(gpt_type: str) -> tuple[bool, str]:
    """Hard-lock p17 GPT type to 0700 (Microsoft Basic Data); HARD-REFUSE EF00."""
    norm = gpt_type.strip().upper()
    if norm in (FORBIDDEN_EF00_CODE, FORBIDDEN_EF00_GUID):
        return False, (
            f"HARD REFUSAL: GPT type '{gpt_type}' (EF00 / EFI System Partition) is FORBIDDEN for p17! "
            "SuperFb scans LUN0 -> LUN4 and binds the first EF00 partition as efisp, which would hijack "
            f"LUN4 sde88. p17 MUST be 0700 ({ALLOWED_P17_TYPE_GUID})."
        )
    if norm not in (ALLOWED_P17_TYPE_CODE, ALLOWED_P17_TYPE_GUID):
        return False, (
            f"HARD REFUSAL: Unsupported p17 GPT type '{gpt_type}'. "
            f"Only 0700 ({ALLOWED_P17_TYPE_GUID}) is permitted."
        )
    return True, f"GPT type locked to 0700 ({ALLOWED_P17_TYPE_GUID})."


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


def verify_backup_dir(backup_dir: Path) -> tuple[bool, str, dict[str, str]]:
    """Verify backup_dir/SHA256SUMS.txt exists and passes exact 4/4 verification."""
    if not backup_dir.is_dir():
        return False, f"REFUSED: Backup directory does not exist: {backup_dir}", {}
    sums_file = backup_dir / "SHA256SUMS.txt"
    if not sums_file.is_file():
        return False, f"REFUSED: Missing mandatory {sums_file}; run backup_device.py first!", {}
    expected = parse_sha256sums(sums_file.read_text(encoding="utf-8", errors="replace"))
    verified: dict[str, str] = {}
    for name in REQUIRED_BACKUP_FILES:
        if name not in expected:
            return False, f"REFUSED: {sums_file} missing required entry '{name}'.", {}
        fp = backup_dir / name
        if not fp.is_file():
            return False, f"REFUSED: Backup file missing: {fp}", {}
        actual = sha256_file(fp)
        if actual != expected[name]:
            return False, f"REFUSED: Backup SHA-256 mismatch on {name}: got {actual}, expected {expected[name]}", {}
        verified[name] = actual

    p_data = (backup_dir / "sda-gpt-primary.bin").read_bytes()
    b_data = (backup_dir / "sda-gpt-backup.bin").read_bytes()
    if len(p_data) != PRIMARY_GPT_BYTES or p_data[SECTOR_SIZE:SECTOR_SIZE + 8] != b"EFI PART":
        return False, "REFUSED: sda-gpt-primary.bin failed size/EFI PART signature validation.", {}
    if len(b_data) != BACKUP_GPT_BYTES or b_data[4 * SECTOR_SIZE:4 * SECTOR_SIZE + 8] != b"EFI PART":
        return False, "REFUSED: sda-gpt-backup.bin failed size/EFI PART signature validation.", {}
    if (backup_dir / "efisp-sde88.bin").stat().st_size == 0 or (backup_dir / "BOOTENTRIES.orig").stat().st_size == 0:
        return False, "REFUSED: Backup contains an empty artifact.", {}
    return True, "Verified 4/4 factory backup SHA256SUMS.txt.", verified


def _strip_toml_comment(line: str) -> str:
    in_sq = False
    in_dq = False
    esc = False
    for idx, ch in enumerate(line):
        if esc:
            esc = False
            continue
        if ch == "\\" and in_dq:
            esc = True
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == "#" and not in_sq and not in_dq:
            return line[:idx]
    return line


def validate_unixnu_toml(toml_text: str, allow_10bit: bool = False) -> tuple[bool, list[str]]:
    """Validate unixnu.toml for iPadOS 27 safety rules.

    Rejects:
      - macOS Boot Guard keys (`fallback`, `max_failures`, `boot_guard_platform`)
      - `fb-10bit=1` unless allow_10bit=True
      - Any kernel `args` >= 1020 bytes (DarwinBoot CommandLine[1024] limit)
    """
    errors: list[str] = []
    args_values: list[tuple[str, str]] = []

    if tomllib is not None:
        try:
            doc = tomllib.loads(toml_text)
        except Exception as exc:
            return False, [f"Invalid TOML syntax in unixnu.toml: {exc}"]

        def scan_dict(obj: Any, path: str = "") -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k in FORBIDDEN_BOOT_GUARD_KEYS:
                        errors.append(
                            f"Forbidden macOS Boot Guard key '{path}{k}' found in unixnu.toml "
                            "(Opd2515BootGuard only disarms on macOS WindowServer, not iPadOS SpringBoard)."
                        )
                    scan_dict(v, f"{path}{k}.")
            elif isinstance(obj, list):
                for idx, item in enumerate(obj):
                    scan_dict(item, f"{path}[{idx}].")

        scan_dict(doc)
        entries = doc.get("entry", [])
        if not isinstance(entries, list) or not any(e.get("type") == "xnu" for e in entries if isinstance(e, dict)):
            errors.append("unixnu.toml must define at least one [[entry]] with type = 'xnu'.")
        for ent in entries:
            if isinstance(ent, dict) and isinstance(ent.get("args"), str):
                args_values.append((str(ent.get("id", "?")), ent["args"]))
    else:  # pragma: no cover - Python 3.9/3.10 fallback
        has_xnu = False
        for raw in toml_text.splitlines():
            clean = _strip_toml_comment(raw).strip()
            if not clean:
                continue
            m = re.match(r"^([A-Za-z0-9_-]+)\s*=\s*(.+)$", clean)
            if not m:
                continue
            key, val = m.group(1), m.group(2).strip()
            if key in FORBIDDEN_BOOT_GUARD_KEYS:
                errors.append(f"Forbidden macOS Boot Guard key '{key}' found in unixnu.toml.")
            if key == "type" and val.strip('"\'') == "xnu":
                has_xnu = True
            if key == "args" and len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                args_values.append(("entry", val[1:-1]))
        if not has_xnu:
            errors.append("unixnu.toml must define at least one [[entry]] with type = 'xnu'.")

    for entry_id, arg_str in args_values:
        tokens = arg_str.split()
        if not allow_10bit and "fb-10bit=1" in tokens:
            errors.append(
                f"Entry '{entry_id}' contains forbidden 'fb-10bit=1' (pass --allow-10bit only for display debug)."
            )
        arg_len = len(arg_str.encode("utf-8"))
        if arg_len > MAX_BOOT_ARGS_BYTES:
            errors.append(
                f"Entry '{entry_id}' kernel args length is {arg_len} bytes (> {MAX_BOOT_ARGS_BYTES} B safety limit; "
                "DarwinBoot CommandLine[1024] aborts at >= 1023 B)."
            )

    return len(errors) == 0, errors


def min_unixnu_bytes(data_gib: int) -> int:
    pages = (data_gib * GIB) // SECTOR_SIZE
    bitmap_blocks = (pages + 32767) // 32768
    return 20 * GIB + (1 + bitmap_blocks + pages) * SECTOR_SIZE + 1 * GIB


def pick_data_gib(lun0_bytes: int, p16_bytes: int, explicit_data_gib: int | None) -> int:
    """Choose SHNGDATA GiB size matching preflight_check.py (512GB->306; 256GB->128/96/64)."""
    if explicit_data_gib is not None:
        return explicit_data_gib
    if lun0_bytes >= 400 * GIB:
        return 306
    for candidate in (128, 96, 64):
        if p16_bytes - P17_SIZE_BYTES >= min_unixnu_bytes(candidate):
            return candidate
    return 128


def resolve_payload_kit(payload_dir: Path, unixnu_toml_override: Path | None = None) -> tuple[bool, str, dict[str, Path]]:
    """Locate all required dual-boot payload files inside payload_dir."""
    if not payload_dir.is_dir():
        return False, f"Payload directory does not exist: {payload_dir}", {}

    def find_first(candidates: list[Path]) -> Path | None:
        for c in candidates:
            if c.is_file():
                return c
        return None

    resolved: dict[str, Path] = {}
    unixnu_efi = find_first([
        payload_dir / "UniXNU.efi",
        payload_dir / "EFI" / "UniXNU" / "UniXNU.efi",
    ])
    darwin_efi = find_first([
        payload_dir / "DarwinBoot.efi",
        payload_dir / "Drivers" / "DarwinBoot.efi",
        payload_dir / "EFI" / "UniXNU" / "Drivers" / "DarwinBoot.efi",
    ])
    toml_path = unixnu_toml_override or find_first([
        payload_dir / "unixnu.toml",
        payload_dir / "EFI" / "UniXNU" / "unixnu.toml",
    ])
    scratch_img = find_first([
        payload_dir / "scratch-data.img",
        payload_dir / "Payloads" / "scratch-data.img",
        payload_dir / "EFI" / "UniXNU" / "Payloads" / "scratch-data.img",
    ])

    missing = []
    if not unixnu_efi:
        missing.append("UniXNU.efi")
    else:
        resolved["UniXNU.efi"] = unixnu_efi
    if not darwin_efi:
        missing.append("DarwinBoot.efi")
    else:
        resolved["DarwinBoot.efi"] = darwin_efi
    if not toml_path or not toml_path.is_file():
        missing.append("unixnu.toml")
    else:
        resolved["unixnu.toml"] = toml_path
    if not scratch_img:
        missing.append("scratch-data.img")
    else:
        resolved["scratch-data.img"] = scratch_img

    payload_roots = [
        payload_dir,
        payload_dir / "Payloads",
        payload_dir / "EFI" / "UniXNU" / "Payloads",
    ]
    for suf in SLOT_SUFFIXES:
        stable_p = find_first(
            [r / f"kernel-stable.macho{suf}" for r in payload_roots]
            + [r / f"kernel.macho{suf}" for r in payload_roots]
        )
        if not stable_p:
            missing.append(f"kernel-stable.macho{suf}")
        else:
            resolved[f"kernel-stable.macho{suf}"] = stable_p
            next_p = find_first([r / f"kernel-next.macho{suf}" for r in payload_roots]) or stable_p
            resolved[f"kernel-next.macho{suf}"] = next_p

    for suf in OPTIONAL_SUFFIXES:
        stable_v = find_first(
            [r / f"kernel-stable.macho{suf}" for r in payload_roots]
            + [r / f"kernel.macho{suf}" for r in payload_roots]
        )
        if stable_v:
            resolved[f"kernel-stable.macho{suf}"] = stable_v
            next_v = find_first([r / f"kernel-next.macho{suf}" for r in payload_roots]) or stable_v
            resolved[f"kernel-next.macho{suf}"] = next_v

    if missing:
        return False, f"Missing required local kit files in {payload_dir}: {', '.join(missing)}", {}
    return True, "All local payload files resolved.", resolved


def parse_sgdisk_info(output: str) -> dict[str, Any] | None:
    if not output or "does not exist" in output.lower() or "out of range" in output.lower():
        return None
    guid_m = re.search(r"Partition GUID code:\s*([0-9A-Fa-f-]+)\s*\(([^)]*)\)", output)
    uniq_m = re.search(r"Partition unique GUID:\s*([0-9A-Fa-f-]+)", output)
    first_m = re.search(r"First sector:\s*(\d+)", output)
    last_m = re.search(r"Last sector:\s*(\d+)", output)
    name_m = re.search(r"Partition name:\s*'([^']*)'", output)
    if not (guid_m and first_m and last_m):
        return None
    first_lba = int(first_m.group(1))
    last_lba = int(last_m.group(1))
    return {
        "type_guid": guid_m.group(1).upper(),
        "type_desc": guid_m.group(2).strip(),
        "unique_guid": uniq_m.group(1).upper() if uniq_m else "",
        "first_lba": first_lba,
        "last_lba": last_lba,
        "sectors": last_lba - first_lba + 1,
        "size_bytes": (last_lba - first_lba + 1) * SECTOR_SIZE,
        "name": name_m.group(1) if name_m else "",
    }


def compute_p16_p17_lba(p16_first: int, p16_last: int) -> tuple[int, int, int]:
    """Compute 1 MiB-aligned shrunk p16 end and 512 MiB p17 start..end LBAs."""
    p17_end = p16_last
    raw_p17_start = p17_end - P17_SECTORS_4K + 1
    p17_start = (raw_p17_start // ALIGN_1MIB_SECTORS) * ALIGN_1MIB_SECTORS
    p16_new_last = p17_start - 1
    if p16_new_last <= p16_first:
        raise ValueError("p16 is too small to shrink by 512 MiB")
    return p16_new_last, p17_start, p17_end


def build_adb_cmd(args: list[str], serial: str | None = None) -> list[str]:
    cmd = ["adb"]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    return cmd


def run_adb(args: list[str], serial: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        build_adb_cmd(args, serial),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def adb_su(remote_cmd: str, serial: str | None = None, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return run_adb(["shell", f"su -c {shlex.quote(remote_cmd)}"], serial=serial, timeout=timeout)


def run_setup(
    backup_dir: Path,
    payload_dir: Path,
    gpt_type: str = ALLOWED_P17_TYPE_CODE,
    unixnu_toml_override: Path | None = None,
    data_gib: int | None = None,
    menu_label: str = "iPadOS 27",
    allow_10bit: bool = False,
    skip_partition: bool = False,
    format_p17: bool = False,
    regenerate_identity: bool = False,
    serial: str | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    report: dict[str, Any] = {
        "ok": False,
        "dry_run": dry_run,
        "serial": serial,
        "gpt_type": ALLOWED_P17_TYPE_CODE,
        "gpt_type_guid": ALLOWED_P17_TYPE_GUID,
    }

    if format_p17 and not skip_partition:
        report["error"] = "--format-p17 is only valid with --skip-partition (fresh partition creation always formats p17)."
        return EXIT_USAGE, report

    # Safety Gate 1: HARD-LOCK 0700 / HARD-REFUSE EF00
    gpt_ok, gpt_msg = validate_p17_gpt_type(gpt_type)
    if not gpt_ok:
        report["error"] = gpt_msg
        return EXIT_SAFETY, report

    # Safety Gate 2: Mandatory verified 4/4 backup MUST exist BEFORE touching device
    bk_ok, bk_msg, bk_sums = verify_backup_dir(backup_dir)
    if not bk_ok:
        report["error"] = bk_msg
        return EXIT_SAFETY, report
    report["backup_verified"] = True
    report["backup_files"] = sorted(bk_sums.keys())

    # Safety Gate 3: Resolve local payload kit & validate unixnu.toml
    kit_ok, kit_msg, kit = resolve_payload_kit(payload_dir, unixnu_toml_override=unixnu_toml_override)
    if not kit_ok:
        report["error"] = kit_msg
        return EXIT_USAGE, report

    toml_text = kit["unixnu.toml"].read_text(encoding="utf-8")
    toml_ok, toml_errors = validate_unixnu_toml(toml_text, allow_10bit=allow_10bit)
    if not toml_ok:
        report["error"] = "REFUSED: unixnu.toml failed safety validation: " + "; ".join(toml_errors)
        report["toml_errors"] = toml_errors
        return EXIT_SAFETY, report

    # Validate menu_label has no newlines/colons that would corrupt BOOTENTRIES
    if not menu_label or any(ch in menu_label for ch in ("\n", "\r", ":")):
        report["error"] = f"Invalid --menu-label {menu_label!r} (must be non-empty without ':' or newlines)."
        return EXIT_USAGE, report

    # Generate fresh unique per-device 64-byte DRID v2 IDENTITY.BIN (never hardcoded!)
    identity_bytes = generate_unique_drid_v2()
    identity_meta = validate_drid_v2(identity_bytes, "generated IDENTITY.BIN")
    identity_sha = sha256_bytes(identity_bytes)
    report["generated_identity"] = {
        "size_bytes": len(identity_bytes),
        "sha256": identity_sha,
        "format": "DRID v2",
        "serial_preview": identity_meta["serial"][:4] + "******",
    }

    if dry_run:
        report["ok"] = True
        report["planned_steps"] = [
            "Verify connected device == OPD2515 / OP6548L1, unlocked BL, root uid=0, LUN0 4096 B sectors.",
            *(
                [
                    "Skip GPT repartitioning (--skip-partition); verify existing p17 is named 'unixnu_esp' and type 0700 (NEVER EF00)."
                    + (
                        " Format p17 as 4096 B sector FAT32 (--format-p17)."
                        if format_p17
                        else ""
                    )
                ]
                if skip_partition
                else [
                    "Shrink p16 'unixnu' tail by 512 MiB (131,072 4K sectors, 1 MiB aligned) preserving original p16 GUIDs.",
                    f"Create p17 'unixnu_esp' HARD-LOCKED to GPT type 0700 ({ALLOWED_P17_TYPE_GUID}).",
                    "Run `sgdisk --verify /dev/block/sda` and assert p17 type == Microsoft basic data (0700).",
                    "Check `[ -b /dev/block/by-name/unixnu_esp ] || [ -b /dev/block/sda17 ]`; if Android kernel has not exposed sda17 yet (BLKRRPART EBUSY), exit cleanly instructing `adb reboot` + resume with `--skip-partition --format-p17`.",
                    "Format exposed p17 block node as 4096 B sector FAT32 (`mkfs.vfat -F 32 -S 4096 -n UNIXNU_ESP`).",
                ]
            ),
            "Stage UniXNU.efi, DarwinBoot.efi, unixnu.toml, unique 64-byte DRID v2 IDENTITY.BIN, "
            "kernel-stable.*, kernel-next.*, and scratch-data.img atomically (.tmp -> sync -> mv).",
            "Unmount p17, drop page caches (`echo 3 > /proc/sys/vm/drop_caches`), remount -o ro, "
            "and cold-verify SHA-256 of every file.",
            f"Install UniXNU.efi into /mnt/vendor/persist/efisp/ and append '{menu_label}:UniXNU.efi' to BOOTENTRIES.",
            "PROTECTED (0 bytes touched): /dev/block/sde88, boot_a, boot_b, abl_*, xbl_*, userdata.",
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
        if geom.returncode != 0 or len(glines) < 2 or int(glines[1]) != SECTOR_SIZE:
            report["error"] = f"REFUSED: LUN0 sector size check failed: {geom.stdout.strip()!r}"
            return EXIT_SAFETY, report
        lun0_bytes = int(glines[0])

        # Inspect p16 & p17
        p16_info = parse_sgdisk_info(adb_su("sgdisk --info=16 /dev/block/sda 2>&1 || true", serial=serial).stdout)
        p17_info = parse_sgdisk_info(adb_su("sgdisk --info=17 /dev/block/sda 2>&1 || true", serial=serial).stdout)
        if p16_info is None or p16_info["name"] != "unixnu":
            report["error"] = f"REFUSED: Expected p16 named 'unixnu' on /dev/block/sda (got {p16_info})."
            return EXIT_SAFETY, report

        if p17_info is not None and p17_info["type_guid"] == FORBIDDEN_EF00_GUID:
            report["error"] = (
                f"HARD REFUSAL: Existing p17 has FORBIDDEN type EF00 ({FORBIDDEN_EF00_GUID})! "
                "Refusing to proceed; fix or roll back GPT first."
            )
            return EXIT_SAFETY, report

        need_format_p17 = False
        if not skip_partition:
            if p17_info is not None:
                report["error"] = (
                    "REFUSED: p17 already exists on /dev/block/sda. Pass --skip-partition (and --format-p17 "
                    "if unformatted after Phase 1 reboot) or use atomic_upgrade_p17.py for upgrades."
                )
                return EXIT_SAFETY, report

            target_gib = pick_data_gib(lun0_bytes, p16_info["size_bytes"], data_gib)
            p16_new_last, p17_start, p17_end = compute_p16_p17_lba(p16_info["first_lba"], p16_info["last_lba"])
            new_p16_bytes = (p16_new_last - p16_info["first_lba"] + 1) * SECTOR_SIZE
            if new_p16_bytes < min_unixnu_bytes(target_gib):
                report["error"] = (
                    f"REFUSED: Shrinking p16 by 512 MiB leaves {new_p16_bytes / GIB:.3f} GiB < "
                    f"strict minimum {min_unixnu_bytes(target_gib) / GIB:.3f} GiB for {target_gib} GiB SHNGDATA."
                )
                return EXIT_SAFETY, report
            report["target_data_gib"] = target_gib

            sg_cmd = (
                "set -e; "
                f"sgdisk --delete=16 "
                f"--new=16:{p16_info['first_lba']}:{p16_new_last} "
                f"--change-name=16:unixnu "
                f"--typecode=16:{p16_info['type_guid']} "
                + (f"--partition-guid=16:{p16_info['unique_guid']} " if p16_info["unique_guid"] else "")
                + f"--new=17:{p17_start}:{p17_end} "
                f"--typecode=17:{ALLOWED_P17_TYPE_CODE} "
                "--change-name=17:unixnu_esp "
                "/dev/block/sda; "
                "sgdisk --verify /dev/block/sda; "
                "sync"
            )
            sg_res = adb_su(sg_cmd, serial=serial, timeout=60)
            if sg_res.returncode != 0 or "No problems found" not in sg_res.stdout:
                report["error"] = f"GPT partition/verify failed: {sg_res.stdout.strip()} {sg_res.stderr.strip()}"
                return EXIT_INTEGRITY, report

            # Post-create hard assertion: p17 MUST be named 'unixnu_esp' and type 0700 (NEVER EF00)
            p17_after = parse_sgdisk_info(adb_su("sgdisk --info=17 /dev/block/sda 2>&1", serial=serial).stdout)
            if p17_after is None or p17_after["type_guid"] != ALLOWED_P17_TYPE_GUID or p17_after["name"] != "unixnu_esp":
                report["error"] = f"CRITICAL: Post-create p17 type/name check failed: {p17_after}"
                return EXIT_INTEGRITY, report

            # On booted Android, mounted /data (sda15) causes BLKRRPART EBUSY so sda17 may not appear until reboot.
            node_chk = adb_su(
                "if [ -b /dev/block/by-name/unixnu_esp ]; then echo /dev/block/by-name/unixnu_esp; "
                "elif [ -b /dev/block/sda17 ]; then echo /dev/block/sda17; "
                "else echo NOT_EXPOSED; fi",
                serial=serial,
                timeout=15,
            )
            p17_dev_node = node_chk.stdout.strip().splitlines()[-1].strip() if node_chk.stdout.strip() else "NOT_EXPOSED"
            if p17_dev_node == "NOT_EXPOSED":
                resume_cmd = (
                    f"python3 {Path(__file__).name} --backup-dir {shlex.quote(str(backup_dir))} "
                    f"--payload-dir {shlex.quote(str(payload_dir))} --skip-partition --format-p17"
                    + (f" --serial {shlex.quote(serial)}" if serial else "")
                )
                report["ok"] = True
                report["completed"] = False
                report["reboot_required"] = True
                report["phase"] = "partition_created_reboot_required"
                report["resume_command"] = resume_cmd
                report["next_step"] = (
                    "GPT updated and verified (p17 'unixnu_esp' type 0700), but Android kernel has not exposed "
                    "/dev/block/sda17 yet (normal because /data is mounted). Run `adb reboot`, wait for Android, "
                    f"then resume Phase 2 with: {resume_cmd}"
                )
                return EXIT_OK, report
            need_format_p17 = True
        else:
            if (
                p17_info is None
                or p17_info["type_guid"] != ALLOWED_P17_TYPE_GUID
                or p17_info["name"] != "unixnu_esp"
            ):
                report["error"] = (
                    f"REFUSED: --skip-partition requires existing p17 named 'unixnu_esp' with GPT type 0700 "
                    f"({ALLOWED_P17_TYPE_GUID}); got {p17_info}."
                )
                return EXIT_SAFETY, report
            node_chk = adb_su(
                "if [ -b /dev/block/by-name/unixnu_esp ]; then echo /dev/block/by-name/unixnu_esp; "
                "elif [ -b /dev/block/sda17 ]; then echo /dev/block/sda17; "
                "else echo NOT_EXPOSED; fi",
                serial=serial,
                timeout=15,
            )
            p17_dev_node = node_chk.stdout.strip().splitlines()[-1].strip() if node_chk.stdout.strip() else "NOT_EXPOSED"
            if p17_dev_node == "NOT_EXPOSED":
                report["error"] = (
                    "REFUSED: Neither /dev/block/by-name/unixnu_esp nor /dev/block/sda17 is exposed as a block device. "
                    "Run `adb reboot` so Android reloads the GPT table before resuming."
                )
                return EXIT_RUNTIME, report
            need_format_p17 = format_p17

        if need_format_p17:
            fmt_cmd = (
                "set -e; "
                f"DEV={shlex.quote(p17_dev_node)}; "
                "[ -b \"$DEV\" ]; "
                "if command -v mkfs.vfat >/dev/null 2>&1; then "
                "  mkfs.vfat -F 32 -S 4096 -n UNIXNU_ESP \"$DEV\"; "
                "elif command -v mkfs.fat >/dev/null 2>&1; then "
                "  mkfs.fat -F 32 -S 4096 -n UNIXNU_ESP \"$DEV\"; "
                "elif command -v newfs_msdos >/dev/null 2>&1; then "
                "  newfs_msdos -F 32 -S 4096 -c 1 -L UNIXNU_ESP \"$DEV\"; "
                "else "
                "  echo 'No FAT32 formatter found (tried mkfs.vfat, mkfs.fat, newfs_msdos)' >&2; exit 1; "
                "fi; sync"
            )
            fmt_res = adb_su(fmt_cmd, serial=serial, timeout=60)
            if fmt_res.returncode != 0:
                report["error"] = f"FAT32 format of p17 failed: {fmt_res.stderr.strip() or fmt_res.stdout.strip()}"
                return EXIT_RUNTIME, report

        # Stage all files onto device temp dir
        adb_su(f"rm -rf {REMOTE_STAGE_DIR} && mkdir -p {REMOTE_STAGE_DIR} && chmod 0777 {REMOTE_STAGE_DIR}", serial=serial)
        expected_esp_sha: dict[str, str] = {}

        with tempfile.TemporaryDirectory(prefix="opd2515-id-") as td:
            id_local = Path(td) / "IDENTITY.BIN"
            id_local.write_bytes(identity_bytes)

            push_plan: list[tuple[Path, str, str]] = [
                (kit["UniXNU.efi"], "UniXNU.efi", "EFI/UniXNU/UniXNU.efi"),
                (kit["DarwinBoot.efi"], "DarwinBoot.efi", "EFI/UniXNU/Drivers/DarwinBoot.efi"),
                (kit["unixnu.toml"], "unixnu.toml", "EFI/UniXNU/unixnu.toml"),
                (kit["scratch-data.img"], "scratch-data.img", "EFI/UniXNU/Payloads/scratch-data.img"),
                (id_local, "IDENTITY.BIN", "EFI/UniXNU/IDENTITY.BIN"),
            ]
            for key, path in kit.items():
                if key.startswith(("kernel-stable.macho", "kernel-next.macho")):
                    push_plan.append((path, key, f"EFI/UniXNU/Payloads/{key}"))

            pushed_remote: set[str] = set()
            for local_p, stage_name, esp_rel in push_plan:
                if stage_name not in pushed_remote:
                    pr = run_adb(["push", str(local_p), f"{REMOTE_STAGE_DIR}/{stage_name}"], serial=serial, timeout=180)
                    if pr.returncode != 0:
                        report["error"] = f"adb push {stage_name} failed: {pr.stderr.strip() or pr.stdout.strip()}"
                        return EXIT_RUNTIME, report
                    pushed_remote.add(stage_name)
                expected_esp_sha[esp_rel] = sha256_file(local_p)
            expected_esp_sha["EFI/BOOT/BOOTAA64.EFI"] = expected_esp_sha["EFI/UniXNU/UniXNU.efi"]

        # Atomic copy onto p17 + drop_caches + RO cold readback verification
        copy_cmds = [
            "set -e",
            f"DEV={shlex.quote(p17_dev_node)}",
            "[ -b \"$DEV\" ]",
            f"mkdir -p {REMOTE_MNT_DIR}",
            f"mount -t vfat -o rw \"$DEV\" {REMOTE_MNT_DIR}",
            f"mkdir -p {REMOTE_MNT_DIR}/EFI/BOOT {REMOTE_MNT_DIR}/EFI/UniXNU/Drivers {REMOTE_MNT_DIR}/EFI/UniXNU/Payloads",
            f"if [ -f {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN ]; then "
            f"echo \"IDENTITY_BEFORE=$(sha256sum {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN | awk '{{print $1}}')\"; "
            "else echo 'IDENTITY_BEFORE=MISSING'; fi",
        ]
        # Copy UniXNU.efi to both EFI/BOOT/BOOTAA64.EFI and EFI/UniXNU/UniXNU.efi
        for stage_name, esp_rel in [
            ("UniXNU.efi", "EFI/BOOT/BOOTAA64.EFI"),
            ("UniXNU.efi", "EFI/UniXNU/UniXNU.efi"),
            ("DarwinBoot.efi", "EFI/UniXNU/Drivers/DarwinBoot.efi"),
            ("unixnu.toml", "EFI/UniXNU/unixnu.toml"),
            ("scratch-data.img", "EFI/UniXNU/Payloads/scratch-data.img"),
        ] + [
            (k, f"EFI/UniXNU/Payloads/{k}")
            for k in kit
            if k.startswith(("kernel-stable.macho", "kernel-next.macho"))
        ]:
            copy_cmds.append(
                f"cp {REMOTE_STAGE_DIR}/{stage_name} {REMOTE_MNT_DIR}/{esp_rel}.tmp && sync && "
                f"mv -f {REMOTE_MNT_DIR}/{esp_rel}.tmp {REMOTE_MNT_DIR}/{esp_rel}"
            )

        preserve_existing_id = skip_partition and (not need_format_p17) and (not regenerate_identity)
        if not preserve_existing_id:
            copy_cmds.append(
                f"cp {REMOTE_STAGE_DIR}/IDENTITY.BIN {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN.tmp && sync && "
                f"mv -f {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN.tmp {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN"
            )
        else:
            copy_cmds.append(
                f"if [ ! -f {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN ]; then "
                f"cp {REMOTE_STAGE_DIR}/IDENTITY.BIN {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN.tmp && sync && "
                f"mv -f {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN.tmp {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN; fi"
            )

        copy_cmds.extend([
            "sync",
            f"umount {REMOTE_MNT_DIR}",
            "echo 3 > /proc/sys/vm/drop_caches",
            f"mount -t vfat -o ro \"$DEV\" {REMOTE_MNT_DIR}",
        ])
        rel_list = " ".join(shlex.quote(rel) for rel in sorted(expected_esp_sha.keys()))
        copy_cmds.append(f"(cd {REMOTE_MNT_DIR} && sha256sum {rel_list})")
        copy_cmds.append(f"umount {REMOTE_MNT_DIR}")

        stage_res = adb_su("; ".join(copy_cmds), serial=serial, timeout=240)
        if stage_res.returncode != 0:
            report["error"] = f"p17 staging/cold-read failed: {stage_res.stderr.strip() or stage_res.stdout.strip()}"
            return EXIT_INTEGRITY, report

        identity_before = ""
        cold_sums: dict[str, str] = {}
        for raw_line in stage_res.stdout.splitlines():
            line = raw_line.strip()
            if line.startswith("IDENTITY_BEFORE="):
                identity_before = line.split("=", 1)[1].strip().lower()
                continue
            parts = line.split(None, 1)
            if len(parts) == 2 and len(parts[0]) == 64:
                cold_sums[parts[1].strip().lstrip("./")] = parts[0].lower()

        for esp_rel, exp_sha in expected_esp_sha.items():
            got_sha = cold_sums.get(esp_rel, "")
            if esp_rel == "EFI/UniXNU/IDENTITY.BIN":
                if preserve_existing_id and identity_before and identity_before != "missing":
                    if got_sha != identity_before:
                        report["error"] = (
                            f"Cold-read IDENTITY.BIN alteration detected on --skip-partition: "
                            f"got {got_sha!r}, expected preserved {identity_before!r}"
                        )
                        return EXIT_INTEGRITY, report
                else:
                    if got_sha != exp_sha:
                        report["error"] = (
                            f"Cold-read SHA-256 mismatch on p17 EFI/UniXNU/IDENTITY.BIN: "
                            f"got {got_sha!r}, expected fresh {exp_sha!r}"
                        )
                        return EXIT_INTEGRITY, report
                continue
            if got_sha != exp_sha:
                report["error"] = f"Cold-read SHA-256 mismatch on p17 {esp_rel}: got {got_sha}, expected {exp_sha}"
                return EXIT_INTEGRITY, report

        # Step: Install UniXNU.efi into /mnt/vendor/persist/efisp/ and append menu entry (NEVER touch sde88!)
        menu_line = f"{menu_label}:UniXNU.efi"
        efisp_cmd = (
            "set -e; "
            f"cp {REMOTE_STAGE_DIR}/UniXNU.efi /mnt/vendor/persist/efisp/UniXNU.efi.tmp; "
            "sync; "
            "mv -f /mnt/vendor/persist/efisp/UniXNU.efi.tmp /mnt/vendor/persist/efisp/UniXNU.efi; "
            f"if ! grep -Fxq {shlex.quote(menu_line)} /mnt/vendor/persist/efisp/BOOTENTRIES 2>/dev/null; then "
            "  if [ -s /mnt/vendor/persist/efisp/BOOTENTRIES ] && "
            "     [ \"$(tail -c 1 /mnt/vendor/persist/efisp/BOOTENTRIES | wc -l)\" -eq 0 ]; then "
            f"    printf '\\n%s\\n' {shlex.quote(menu_line)} >> /mnt/vendor/persist/efisp/BOOTENTRIES; "
            "  else "
            f"    printf '%s\\n' {shlex.quote(menu_line)} >> /mnt/vendor/persist/efisp/BOOTENTRIES; "
            "  fi; "
            "fi; "
            "sync; "
            "sha256sum /mnt/vendor/persist/efisp/UniXNU.efi"
        )
        efisp_res = adb_su(efisp_cmd, serial=serial, timeout=60)
        if efisp_res.returncode != 0:
            report["error"] = f"Failed updating /mnt/vendor/persist/efisp/: {efisp_res.stderr.strip() or efisp_res.stdout.strip()}"
            return EXIT_RUNTIME, report

        efisp_sha = efisp_res.stdout.strip().split()[0].lower() if efisp_res.stdout.strip() else ""
        if efisp_sha != expected_esp_sha["EFI/UniXNU/UniXNU.efi"]:
            report["error"] = (
                f"SHA-256 mismatch on /mnt/vendor/persist/efisp/UniXNU.efi: got {efisp_sha}, "
                f"expected {expected_esp_sha['EFI/UniXNU/UniXNU.efi']}"
            )
            return EXIT_INTEGRITY, report

        report["ok"] = True
        report["completed"] = True
        report["reboot_required"] = False
        report["bootentries_line"] = menu_line
        report["cold_verified_files"] = len(expected_esp_sha)
        return EXIT_OK, report
    except FileNotFoundError:
        report["error"] = "adb not found in PATH; install Android Platform-Tools."
        return EXIT_RUNTIME, report
    except subprocess.TimeoutExpired:
        report["error"] = "Timed out during dual-boot setup."
        return EXIT_RUNTIME, report
    finally:
        if not dry_run:
            try:
                adb_su(f"umount {REMOTE_MNT_DIR} 2>/dev/null || true; rm -rf {REMOTE_STAGE_DIR}", serial=serial, timeout=15)
            except Exception:
                pass


def format_human(report: dict[str, Any]) -> str:
    if report.get("dry_run") and report.get("ok"):
        lines = ["=== OPD2515 p17 Dual-Boot Setup Dry-Run (ALL LOCAL SAFETY GATES PASSED) ==="]
        lines.append(f"  GPT Type Lock : {report['gpt_type']} ({report['gpt_type_guid']})")
        lines.append(f"  Backup Verify : 4/4 OK ({', '.join(report.get('backup_files', []))})")
        lines.append(f"  DRID v2 ID    : fresh 64 B unique identity generated (sha256={report['generated_identity']['sha256'][:16]}...)")
        lines.append("  Planned Steps :")
        for idx, step in enumerate(report.get("planned_steps", []), 1):
            lines.append(f"    {idx}. {step}")
        return "\n".join(lines)
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Setup failed')}"
    if report.get("reboot_required"):
        return (
            "PHASE 1 COMPLETE (REBOOT REQUIRED): p17 unixnu_esp (0700) created and verified via sgdisk, "
            "but Android kernel has not exposed /dev/block/sda17 yet.\n"
            "  1. Run: adb reboot\n"
            f"  2. After Android boots back up, resume Phase 2:\n     {report['resume_command']}"
        )
    return (
        f"OK: p17 unixnu_esp (0700 FAT32) configured, {report['cold_verified_files']} files cold-verified, "
        f"and '{report['bootentries_line']}' added to /mnt/vendor/persist/efisp/BOOTENTRIES."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="First-time lossless p17 unixnu_esp (0700 FAT32) dual-boot installer for OPD2515 iPadOS 27."
    )
    p.add_argument("--backup-dir", required=True, type=Path, help="Directory with verified 4/4 backup + SHA256SUMS.txt.")
    p.add_argument("--payload-dir", required=True, type=Path, help="Local directory with UniXNU.efi, DarwinBoot.efi, unixnu.toml, kernels, scratch-data.img.")
    p.add_argument("--unixnu-toml", type=Path, default=None, help="Optional explicit path to unixnu.toml.")
    p.add_argument(
        "--gpt-type",
        default=ALLOWED_P17_TYPE_CODE,
        help="GPT type code/GUID for p17 (HARD-LOCKED to 0700 / EBD0A0A2-B9E5-4433-87C0-68B6B72699C7; EF00 is hard-refused).",
    )
    p.add_argument("--data-gib", type=int, default=None, help="Explicit SHNGDATA size in GiB for headroom guard.")
    p.add_argument("--menu-label", default="iPadOS 27", help="SuperFb BOOTENTRIES label (default: 'iPadOS 27').")
    p.add_argument("--allow-10bit", action="store_true", help="Allow fb-10bit=1 in unixnu.toml (debug only).")
    p.add_argument("--skip-partition", action="store_true", help="Reuse existing 0700 p17 partition without repartitioning.")
    p.add_argument(
        "--format-p17",
        action="store_true",
        help="With --skip-partition, format verified 0700 'unixnu_esp' as 4096 B FAT32 (Phase 2 after reboot).",
    )
    p.add_argument("--regenerate-identity", action="store_true", help="Overwrite existing IDENTITY.BIN on --skip-partition.")
    p.add_argument("--serial", default=None, help="Target ADB device serial (-s SERIAL).")
    p.add_argument("--dry-run", action="store_true", help="Validate all local safety gates and print planned steps without touching device.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    code, report = run_setup(
        backup_dir=args.backup_dir,
        payload_dir=args.payload_dir,
        gpt_type=args.gpt_type,
        unixnu_toml_override=args.unixnu_toml,
        data_gib=args.data_gib,
        menu_label=args.menu_label,
        allow_10bit=args.allow_10bit,
        skip_partition=args.skip_partition,
        format_p17=args.format_p17,
        regenerate_identity=args.regenerate_identity,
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
