#!/usr/bin/env python3
"""5-second atomic p17 unixnu_esp kernel upgrader for OPPO Pad Mini (OPD2515) iPadOS 27.

Safety & integrity pipeline:
  1. Validates local 5-file (or 6-file with optional `.vroot`) upgrade directory + SHA256SUMS.txt:
       - kernel-<slot>.macho
       - kernel-<slot>.macho.adt
       - kernel-<slot>.macho.gpuaddon
       - kernel-<slot>.macho.trustcache
       - kernel-<slot>.macho.vroot (optional; automatically verified & rotated when present,
         required when upgrading across self-built kernels with a new RSA-3072 root anchor)
       - unixnu.toml
  2. Rejects unixnu.toml containing `fb-10bit=1` (unless --allow-10bit),
     macOS Boot Guard keys (`fallback`, `max_failures`, `boot_guard_platform`),
     or kernel boot-args >= 1020 bytes.
  3. Optional `--rotate-to-next`: copies current on-device `kernel-stable.*` (including `.vroot`
     when present) to `kernel-next.*` atomically BEFORE overwriting `stable`.
  4. Atomic `.tmp -> sync -> mv -> umount -> echo 3 > /proc/sys/vm/drop_caches
     -> mount -o ro -> cold-read SHA-256` verification of all staged files (5/5 or 6/6).
  5. Records `IDENTITY.BIN` SHA-256 before upgrade and verifies it is byte-for-byte
     untouched on cold readback!

Exit codes:
  0: Atomic upgrade & cold-read SHA-256 + IDENTITY.BIN check passed.
  1: Runtime / ADB failure.
  2: Invalid CLI arguments or missing local upgrade files.
  3: Safety-gate refusal (Boot Guard/10-bit rejected, wrong device, EF00 p17, local SHA fail).
  4: Cold-read SHA-256 mismatch or IDENTITY.BIN tamper/alteration detected.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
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

ALLOWED_MODEL = "OPD2515"
ALLOWED_DEVICE = "OP6548L1"
ALLOWED_P17_GUID = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
FORBIDDEN_EF00_GUID = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"

FORBIDDEN_BOOT_GUARD_KEYS = ("fallback", "max_failures", "boot_guard_platform")
MAX_BOOT_ARGS_BYTES = 1019

PAYLOAD_SUFFIXES = ("", ".adt", ".gpuaddon", ".trustcache")
OPTIONAL_PAYLOAD_SUFFIXES = (".vroot",)
REMOTE_STAGE_DIR = "/data/local/tmp/opd2515-upgrade"
REMOTE_MNT_DIR = "/data/local/tmp/opd2515-esp-mnt"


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
                            f"Forbidden macOS Boot Guard key '{path}{k}' in unixnu.toml "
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
                errors.append(f"Forbidden macOS Boot Guard key '{key}' in unixnu.toml.")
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
                f"Entry '{entry_id}' contains forbidden 'fb-10bit=1' (pass --allow-10bit only to override)."
            )
        arg_len = len(arg_str.encode("utf-8"))
        if arg_len > MAX_BOOT_ARGS_BYTES:
            errors.append(f"Entry '{entry_id}' args length {arg_len} B > {MAX_BOOT_ARGS_BYTES} B limit.")

    return len(errors) == 0, errors


def validate_upgrade_dir(
    upgrade_dir: Path,
    slot: str = "stable",
    allow_10bit: bool = False,
) -> tuple[int, str, dict[str, dict[str, Any]]]:
    """Validate the local 5-file (or 6-file with optional .vroot) upgrade dir + SHA256SUMS.txt + unixnu.toml."""
    if not upgrade_dir.is_dir():
        return EXIT_USAGE, f"Upgrade directory does not exist: {upgrade_dir}", {}

    sums_path = upgrade_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        return EXIT_SAFETY, f"REFUSED: Missing mandatory {sums_path} in upgrade directory.", {}

    manifest = parse_sha256sums(sums_path.read_text(encoding="utf-8", errors="replace"))
    files_meta: dict[str, dict[str, Any]] = {}

    # Resolve 4 required kernel files + optional .vroot + unixnu.toml
    for suf in PAYLOAD_SUFFIXES:
        target_name = f"kernel-{slot}.macho{suf}"
        src_name = target_name
        if not (upgrade_dir / src_name).is_file() and slot == "next" and (upgrade_dir / f"kernel-stable.macho{suf}").is_file():
            src_name = f"kernel-stable.macho{suf}"
        src_path = upgrade_dir / src_name
        if not src_path.is_file():
            return EXIT_USAGE, f"Missing required upgrade file: {src_path}", {}
        if src_name not in manifest:
            return EXIT_SAFETY, f"REFUSED: {src_name} not listed in {sums_path}.", {}
        actual_sha = sha256_file(src_path)
        if actual_sha != manifest[src_name]:
            return (
                EXIT_INTEGRITY,
                f"Local SHA-256 mismatch for {src_name}: got {actual_sha}, expected {manifest[src_name]}",
                {},
            )
        files_meta[target_name] = {
            "src_path": src_path,
            "src_name": src_name,
            "esp_rel": f"EFI/UniXNU/Payloads/{target_name}",
            "sha256": actual_sha,
            "bytes": src_path.stat().st_size,
        }

    for suf in OPTIONAL_PAYLOAD_SUFFIXES:
        target_name = f"kernel-{slot}.macho{suf}"
        stable_name = f"kernel-stable.macho{suf}"
        src_name = target_name
        if not (upgrade_dir / src_name).is_file() and slot == "next" and (upgrade_dir / stable_name).is_file():
            src_name = stable_name
        src_path = upgrade_dir / src_name
        if src_path.is_file():
            if src_name not in manifest:
                return EXIT_SAFETY, f"REFUSED: Optional upgrade file {src_name} present but not listed in {sums_path}.", {}
            actual_sha = sha256_file(src_path)
            if actual_sha != manifest[src_name]:
                return (
                    EXIT_INTEGRITY,
                    f"Local SHA-256 mismatch for {src_name}: got {actual_sha}, expected {manifest[src_name]}",
                    {},
                )
            files_meta[target_name] = {
                "src_path": src_path,
                "src_name": src_name,
                "esp_rel": f"EFI/UniXNU/Payloads/{target_name}",
                "sha256": actual_sha,
                "bytes": src_path.stat().st_size,
            }
        elif target_name in manifest or (slot == "next" and stable_name in manifest):
            listed = target_name if target_name in manifest else stable_name
            return EXIT_USAGE, f"Missing upgrade file listed in {sums_path}: {upgrade_dir / listed}", {}

    toml_path = upgrade_dir / "unixnu.toml"
    if not toml_path.is_file():
        return EXIT_USAGE, f"Missing required upgrade file: {toml_path}", {}
    if "unixnu.toml" not in manifest:
        return EXIT_SAFETY, f"REFUSED: unixnu.toml not listed in {sums_path}.", {}
    toml_sha = sha256_file(toml_path)
    if toml_sha != manifest["unixnu.toml"]:
        return (
            EXIT_INTEGRITY,
            f"Local SHA-256 mismatch for unixnu.toml: got {toml_sha}, expected {manifest['unixnu.toml']}",
            {},
        )
    toml_ok, toml_errs = validate_unixnu_toml(toml_path.read_text(encoding="utf-8"), allow_10bit=allow_10bit)
    if not toml_ok:
        return EXIT_SAFETY, "REFUSED: unixnu.toml failed safety validation: " + "; ".join(toml_errs), {}

    files_meta["unixnu.toml"] = {
        "src_path": toml_path,
        "src_name": "unixnu.toml",
        "esp_rel": "EFI/UniXNU/unixnu.toml",
        "sha256": toml_sha,
        "bytes": toml_path.stat().st_size,
    }
    n_files = len(files_meta)
    return EXIT_OK, f"Local {n_files}-file upgrade bundle & SHA256SUMS.txt verified {n_files}/{n_files}.", files_meta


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


def run_upgrade(
    upgrade_dir: Path,
    slot: str = "stable",
    rotate_to_next: bool = False,
    allow_10bit: bool = False,
    serial: str | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    if slot not in ("stable", "next"):
        return EXIT_USAGE, {"ok": False, "error": f"--slot must be 'stable' or 'next' (got {slot!r})"}
    if rotate_to_next and slot != "stable":
        return EXIT_USAGE, {"ok": False, "error": "--rotate-to-next is only valid when upgrading --slot stable."}

    report: dict[str, Any] = {
        "ok": False,
        "dry_run": dry_run,
        "slot": slot,
        "rotate_to_next": rotate_to_next,
        "serial": serial,
        "files": {},
    }

    # Gate 1: Local 5-file + SHA256SUMS.txt + unixnu.toml safety validation
    v_code, v_msg, files_meta = validate_upgrade_dir(upgrade_dir, slot=slot, allow_10bit=allow_10bit)
    if v_code != EXIT_OK:
        report["error"] = v_msg
        return v_code, report

    for k, meta in files_meta.items():
        report["files"][k] = {
            "esp_rel": meta["esp_rel"],
            "bytes": meta["bytes"],
            "expected_sha256": meta["sha256"],
        }

    n_files = len(files_meta)
    if dry_run:
        report["ok"] = True
        steps = [
            "Verify device == OPD2515 / OP6548L1, unlocked BL, root uid=0, and p17 GPT type == 0700 (not EF00).",
            f"Push verified {n_files} files to /data/local/tmp/opd2515-upgrade/ and confirm staged SHA-256.",
            "Mount /dev/block/by-name/unixnu_esp (-o rw) and snapshot pre-upgrade EFI/UniXNU/IDENTITY.BIN SHA-256.",
        ]
        if rotate_to_next:
            steps.append(
                "Rotate current on-device kernel-stable.{macho,.adt,.gpuaddon,.trustcache,.vroot} -> kernel-next.* (.tmp -> sync -> mv)."
            )
        steps.extend([
            f"Write all {n_files} files atomically (.tmp -> sync -> mv) onto p17.",
            "Run `sync`, unmount p17, drop page caches (`echo 3 > /proc/sys/vm/drop_caches`), and remount `-o ro`.",
            f"Verify cold-read SHA-256 of all {n_files} files ({n_files}/{n_files} match) AND verify EFI/UniXNU/IDENTITY.BIN is untouched.",
        ])
        report["planned_steps"] = steps
        return EXIT_OK, report

    # Live device gates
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

        # Confirm p17 exists and is 0700 (not EF00)
        p17_out = adb_su("sgdisk --info=17 /dev/block/sda 2>&1 || true", serial=serial, timeout=20).stdout
        guid_m = re.search(r"Partition GUID code:\s*([0-9A-Fa-f-]+)", p17_out)
        if not guid_m:
            report["error"] = f"REFUSED: p17 unixnu_esp not found on /dev/block/sda ({p17_out.strip()!r})."
            return EXIT_SAFETY, report
        p17_guid = guid_m.group(1).upper()
        if p17_guid == FORBIDDEN_EF00_GUID:
            report["error"] = f"HARD REFUSAL: p17 has FORBIDDEN GPT type EF00 ({FORBIDDEN_EF00_GUID})."
            return EXIT_SAFETY, report
        if p17_guid != ALLOWED_P17_GUID:
            report["error"] = f"REFUSED: p17 GPT type {p17_guid} != 0700 ({ALLOWED_P17_GUID})."
            return EXIT_SAFETY, report

        # Push 5 files to device staging dir
        adb_su(f"rm -rf {REMOTE_STAGE_DIR} && mkdir -p {REMOTE_STAGE_DIR} && chmod 0777 {REMOTE_STAGE_DIR}", serial=serial, timeout=20)
        for target_name, meta in files_meta.items():
            pr = run_adb(["push", str(meta["src_path"]), f"{REMOTE_STAGE_DIR}/{target_name}"], serial=serial, timeout=180)
            if pr.returncode != 0:
                report["error"] = f"adb push {target_name} failed: {pr.stderr.strip() or pr.stdout.strip()}"
                return EXIT_RUNTIME, report

        # Verify staging SHA-256 on device BEFORE touching p17
        stage_names = " ".join(shlex.quote(k) for k in files_meta)
        stg_sha_res = adb_su(f"cd {REMOTE_STAGE_DIR} && sha256sum {stage_names}", serial=serial, timeout=60)
        if stg_sha_res.returncode != 0:
            report["error"] = f"Failed to verify staged SHA-256: {stg_sha_res.stderr.strip()}"
            return EXIT_INTEGRITY, report
        staged_sums = parse_sha256sums(stg_sha_res.stdout)
        for target_name, meta in files_meta.items():
            if staged_sums.get(target_name) != meta["sha256"]:
                report["error"] = (
                    f"Staged SHA-256 mismatch on {target_name}: device={staged_sums.get(target_name)} "
                    f"!= local={meta['sha256']}"
                )
                return EXIT_INTEGRITY, report

        # Snapshot pre-upgrade IDENTITY.BIN, optional rotate-to-next, atomic write, drop_caches, RO cold readback
        ops: list[str] = [
            "set -e",
            "DEV=/dev/block/by-name/unixnu_esp; [ -e \"$DEV\" ] || DEV=/dev/block/sda17",
            f"mkdir -p {REMOTE_MNT_DIR}",
            f"mount -t vfat -o rw \"$DEV\" {REMOTE_MNT_DIR}",
            f"if [ -f {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN ]; then "
            f"echo \"IDENTITY_BEFORE=$(sha256sum {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN | awk '{{print $1}}')\"; "
            "else echo 'IDENTITY_BEFORE=MISSING'; fi",
        ]

        if rotate_to_next:
            for suf in PAYLOAD_SUFFIXES + OPTIONAL_PAYLOAD_SUFFIXES:
                src_p = f"{REMOTE_MNT_DIR}/EFI/UniXNU/Payloads/kernel-stable.macho{suf}"
                dst_p = f"{REMOTE_MNT_DIR}/EFI/UniXNU/Payloads/kernel-next.macho{suf}"
                ops.append(f"if [ -f {src_p} ]; then cp {src_p} {dst_p}.tmp && sync && mv -f {dst_p}.tmp {dst_p}; fi")

        for target_name, meta in files_meta.items():
            dst = f"{REMOTE_MNT_DIR}/{meta['esp_rel']}"
            ops.append(f"cp {REMOTE_STAGE_DIR}/{target_name} {dst}.tmp && sync && mv -f {dst}.tmp {dst}")

        ops.extend([
            "sync",
            f"umount {REMOTE_MNT_DIR}",
            "echo 3 > /proc/sys/vm/drop_caches",
            f"mount -t vfat -o ro \"$DEV\" {REMOTE_MNT_DIR}",
            f"if [ -f {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN ]; then "
            f"echo \"IDENTITY_AFTER=$(sha256sum {REMOTE_MNT_DIR}/EFI/UniXNU/IDENTITY.BIN | awk '{{print $1}}')\"; "
            "else echo 'IDENTITY_AFTER=MISSING'; fi",
        ])
        esp_rels = " ".join(shlex.quote(meta["esp_rel"]) for meta in files_meta.values())
        ops.append(f"(cd {REMOTE_MNT_DIR} && sha256sum {esp_rels})")
        ops.append(f"umount {REMOTE_MNT_DIR}")

        upg_res = adb_su("; ".join(ops), serial=serial, timeout=240)
        if upg_res.returncode != 0:
            report["error"] = f"Atomic p17 upgrade failed: {upg_res.stderr.strip() or upg_res.stdout.strip()}"
            return EXIT_INTEGRITY, report

        identity_before = ""
        identity_after = ""
        cold_sums: dict[str, str] = {}
        for raw in upg_res.stdout.splitlines():
            line = raw.strip()
            if line.startswith("IDENTITY_BEFORE="):
                identity_before = line.split("=", 1)[1].strip().lower()
                continue
            if line.startswith("IDENTITY_AFTER="):
                identity_after = line.split("=", 1)[1].strip().lower()
                continue
            parts = line.split(None, 1)
            if len(parts) == 2 and len(parts[0]) == 64:
                cold_sums[parts[1].strip().lstrip("./")] = parts[0].lower()

        # Verify all 5 cold-read SHA-256 digests
        mismatches: list[str] = []
        for target_name, meta in files_meta.items():
            cold_sha = cold_sums.get(meta["esp_rel"], "")
            report["files"][target_name]["cold_sha256"] = cold_sha
            report["files"][target_name]["cold_verified"] = cold_sha == meta["sha256"]
            if cold_sha != meta["sha256"]:
                mismatches.append(f"{target_name}: cold={cold_sha!r} != expected={meta['sha256']!r}")

        if mismatches:
            report["error"] = "COLD-READ SHA-256 MISMATCH (do NOT reboot into iPadOS!): " + "; ".join(mismatches)
            return EXIT_INTEGRITY, report

        # Verify IDENTITY.BIN untouched
        report["identity_check"] = {
            "before": identity_before,
            "after": identity_after,
            "untouched": bool(identity_before) and (identity_before == identity_after) and identity_before != "missing",
        }
        if not identity_before or identity_before == "missing" or identity_after != identity_before:
            report["error"] = (
                f"IDENTITY.BIN integrity check FAILED: before={identity_before!r}, after={identity_after!r}."
            )
            return EXIT_INTEGRITY, report

        report["ok"] = True
        return EXIT_OK, report
    except FileNotFoundError:
        report["error"] = "adb not found in PATH; install Android Platform-Tools."
        return EXIT_RUNTIME, report
    except subprocess.TimeoutExpired:
        report["error"] = "Timed out during atomic p17 upgrade."
        return EXIT_RUNTIME, report
    finally:
        if not dry_run:
            try:
                adb_su(f"umount {REMOTE_MNT_DIR} 2>/dev/null || true; rm -rf {REMOTE_STAGE_DIR}", serial=serial, timeout=15)
            except Exception:
                pass


def format_human(report: dict[str, Any]) -> str:
    if report.get("dry_run") and report.get("ok"):
        lines = [f"=== OPD2515 Atomic p17 Upgrade Dry-Run (slot={report['slot']}, rotate={report['rotate_to_next']}) ==="]
        for k, meta in report.get("files", {}).items():
            lines.append(f"  [VERIFIED] {k:30s} {meta['bytes']:10d} B  sha256={meta['expected_sha256'][:16]}...")
        lines.append("  Planned Steps:")
        for idx, step in enumerate(report.get("planned_steps", []), 1):
            lines.append(f"    {idx}. {step}")
        return "\n".join(lines)
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Upgrade failed')}"
    n_files = len(report["files"])
    lines = [f"OK: Atomic p17 upgrade (slot={report['slot']}) cold-verified {n_files}/{n_files}:"]
    for k, meta in report["files"].items():
        lines.append(f"  {k:30s} cold_sha256={meta['cold_sha256']}")
    lines.append(f"  IDENTITY.BIN                   untouched (sha256={report['identity_check']['after'][:16]}...)")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="5-second atomic p17 unixnu_esp kernel upgrader with cold-read SHA-256 verification."
    )
    p.add_argument("--upgrade-dir", required=True, type=Path, help="Local 5-file (or 6-file with .vroot) upgrade directory containing SHA256SUMS.txt.")
    p.add_argument("--slot", choices=("stable", "next"), default="stable", help="Target slot (default: stable).")
    p.add_argument(
        "--rotate-to-next",
        action="store_true",
        help="Copy current on-device kernel-stable.* -> kernel-next.* before overwriting stable.",
    )
    p.add_argument("--allow-10bit", action="store_true", help="Allow fb-10bit=1 in unixnu.toml (debug only).")
    p.add_argument("--serial", default=None, help="Target ADB device serial (-s SERIAL).")
    p.add_argument("--dry-run", action="store_true", help="Validate local 5-file bundle and unixnu.toml without touching device.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    code, report = run_upgrade(
        upgrade_dir=args.upgrade_dir,
        slot=args.slot,
        rotate_to_next=args.rotate_to_next,
        allow_10bit=args.allow_10bit,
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
