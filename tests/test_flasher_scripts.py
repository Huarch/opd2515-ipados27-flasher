#!/usr/bin/env python3
"""Offline unit tests for opd2515-ipados27-flasher skill scripts (mocked ADB, zero hardware touched)."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / "skills" / "opd2515-ipados27-flasher"
SCRIPTS_DIR = SKILL_DIR / "scripts"
TEMPLATE_TOML = SKILL_DIR / "resources" / "unixnu.toml.template"

GIB = 1024 ** 3
MIB = 1024 ** 2
SECTOR = 4096


def load_module(script_name: str):
    path = SCRIPTS_DIR / script_name
    spec = importlib.util.spec_from_file_location(script_name.replace(".py", ""), path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


preflight = load_module("preflight_check.py")
backup = load_module("backup_device.py")
setup_p17 = load_module("setup_dualboot_p17.py")
upgrade_p17 = load_module("atomic_upgrade_p17.py")
rollback = load_module("rollback_factory.py")


def cp(stdout: str = "", stderr: str = "", rc: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=rc, stdout=stdout, stderr=stderr)


DEFAULT_512G_BYTES = 509272391680
DEFAULT_512G_LBA = DEFAULT_512G_BYTES // SECTOR  # 124,334,080
DEFAULT_256G_LBA = (int(235.9 * GIB) // SECTOR)
DEFAULT_256G_BYTES = DEFAULT_256G_LBA * SECTOR


def _build_gpt_header_sector(
    my_lba: int,
    alt_lba: int,
    first_usable: int,
    last_usable: int,
    disk_guid: bytes,
    part_entry_lba: int,
    num_entries: int = 128,
    entry_size: int = 128,
    part_array_crc: int = 0,
) -> bytes:
    sec = bytearray(SECTOR)
    struct.pack_into(
        "<8sIIIIQQQQ16sQIII",
        sec,
        0,
        b"EFI PART",
        0x00010000,
        92,
        0,
        0,
        my_lba,
        alt_lba,
        first_usable,
        last_usable,
        disk_guid,
        part_entry_lba,
        num_entries,
        entry_size,
        part_array_crc,
    )
    crc = zlib.crc32(sec[:92]) & 0xFFFFFFFF
    struct.pack_into("<I", sec, 16, crc)
    return bytes(sec)


def make_fake_gpt_primary(total_lba: int = DEFAULT_512G_LBA, disk_guid: bytes | None = None) -> bytes:
    guid = disk_guid or bytes.fromhex("00112233445566778899aabbccddeeff")
    buf = bytearray(6 * SECTOR)
    buf[510:512] = b"\x55\xaa"
    buf[446 + 4] = 0xEE
    hdr = _build_gpt_header_sector(
        my_lba=1,
        alt_lba=total_lba - 1,
        first_usable=6,
        last_usable=total_lba - 6,
        disk_guid=guid,
        part_entry_lba=2,
    )
    buf[SECTOR:2 * SECTOR] = hdr
    return bytes(buf)


def make_fake_gpt_backup(total_lba: int = DEFAULT_512G_LBA, disk_guid: bytes | None = None) -> bytes:
    guid = disk_guid or bytes.fromhex("00112233445566778899aabbccddeeff")
    buf = bytearray(5 * SECTOR)
    hdr = _build_gpt_header_sector(
        my_lba=total_lba - 1,
        alt_lba=1,
        first_usable=6,
        last_usable=total_lba - 6,
        disk_guid=guid,
        part_entry_lba=total_lba - 5,
    )
    buf[4 * SECTOR:5 * SECTOR] = hdr
    return bytes(buf)


def sha256_b(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def create_verified_backup_dir(
    base: Path,
    total_lba: int = DEFAULT_512G_LBA,
    disk_guid: bytes | None = None,
) -> tuple[Path, dict[str, bytes], dict[str, str]]:
    bdir = base / "backup"
    bdir.mkdir(parents=True, exist_ok=True)
    blobs = {
        "sda-gpt-primary.bin": make_fake_gpt_primary(total_lba=total_lba, disk_guid=disk_guid),
        "sda-gpt-backup.bin": make_fake_gpt_backup(total_lba=total_lba, disk_guid=disk_guid),
        "efisp-sde88.bin": b"SDE88_FACTORY_EFISP_IMAGE" * 256,
        "BOOTENTRIES.orig": b"Normal Boot:ABL_normal.efi\n%Android Tools:tools\\ENTRIES\n",
    }
    sums: dict[str, str] = {}
    lines: list[str] = []
    for name, data in blobs.items():
        (bdir / name).write_bytes(data)
        d = sha256_b(data)
        sums[name] = d
        lines.append(f"{d}  {name}")
    (bdir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return bdir, blobs, sums


def create_payload_kit(base: Path, toml_text: str | None = None) -> tuple[Path, dict[str, str]]:
    kdir = base / "kit"
    kdir.mkdir(parents=True, exist_ok=True)
    toml_body = toml_text if toml_text is not None else TEMPLATE_TOML.read_text(encoding="utf-8")
    files = {
        "UniXNU.efi": b"MZ_UNIXNU_EFI_TEST" * 16,
        "DarwinBoot.efi": b"MZ_DARWINBOOT_EFI_TEST" * 16,
        "unixnu.toml": toml_body.encode("utf-8"),
        "scratch-data.img": b"DBRDISK1_SCRATCH_TEST" * 16,
        "kernel-stable.macho": b"FEEDFACF_KERNEL_TEST" * 32,
        "kernel-stable.macho.adt": b"ADT_TEST" * 16,
        "kernel-stable.macho.gpuaddon": b"GPUADDON_TEST" * 32,
        "kernel-stable.macho.trustcache": b"TRUSTCACHE_TEST" * 16,
    }
    sums: dict[str, str] = {}
    for name, data in files.items():
        (kdir / name).write_bytes(data)
        sums[name] = sha256_b(data)
    return kdir, sums


def create_upgrade_dir(base: Path, toml_text: str | None = None) -> tuple[Path, dict[str, str]]:
    udir = base / "upgrade"
    udir.mkdir(parents=True, exist_ok=True)
    toml_body = toml_text if toml_text is not None else TEMPLATE_TOML.read_text(encoding="utf-8")
    files = {
        "kernel-stable.macho": b"NEW_KERNEL_B46" * 32,
        "kernel-stable.macho.adt": b"NEW_ADT_B46" * 16,
        "kernel-stable.macho.gpuaddon": b"NEW_GPU_B46" * 32,
        "kernel-stable.macho.trustcache": b"NEW_TC_B46" * 16,
        "unixnu.toml": toml_body.encode("utf-8"),
    }
    sums: dict[str, str] = {}
    lines: list[str] = []
    for name, data in files.items():
        (udir / name).write_bytes(data)
        d = sha256_b(data)
        sums[name] = d
        lines.append(f"{d}  {name}")
    (udir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return udir, sums


def make_sgdisk_info(
    part_num: int,
    name: str,
    type_guid: str,
    first_lba: int,
    last_lba: int,
    unique_guid: str = "11111111-2222-3333-4444-555555555555",
) -> str:
    return (
        f"Partition GUID code: {type_guid} (Mock Type)\n"
        f"Partition unique GUID: {unique_guid}\n"
        f"First sector: {first_lba} (at 10.0 GiB)\n"
        f"Last sector: {last_lba} (at 200.0 GiB)\n"
        f"Partition size: {last_lba - first_lba + 1} sectors\n"
        f"Partition name: '{name}'\n"
    )


class TestPreflightCheck(unittest.TestCase):
    def _mock_adb_for_device(
        self,
        model: str = "OPD2515",
        device: str = "OP6548L1",
        locked: str = "0",
        vboot: str = "orange",
        uid_out: str = "uid=0(root) gid=0(root)",
        lun0_bytes: int = 509272391680,
        p16_gib: int = 328,
        p17_guid: str | None = None,
        has_bootentries: bool = True,
    ):
        p16_sectors = (p16_gib * GIB) // SECTOR
        p16_first = 38350592
        p16_last = p16_first + p16_sectors - 1
        p16_text = make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p16_last)
        if p17_guid:
            p17_text = make_sgdisk_info(17, "unixnu_esp", p17_guid, p16_last + 1, p16_last + (512 * MIB) // SECTOR)
        else:
            p17_text = "Partition #17 does not exist.\n"

        def fake_run(cmd, **kwargs):
            if "get-state" in cmd:
                return cp("device\n")
            if "getprop" in cmd:
                prop = cmd[-1]
                mapping = {
                    "ro.product.model": model,
                    "ro.product.device": device,
                    "ro.build.display.id": "OPD2515_16.0.8.310(CN01)",
                    "ro.boot.slot_suffix": "_a",
                    "ro.boot.flash.locked": locked,
                    "ro.boot.verifiedbootstate": vboot,
                }
                return cp(mapping.get(prop, "") + "\n")
            shell_str = cmd[-1]
            if "su -c id" in shell_str:
                return cp(uid_out + "\n")
            if "blockdev --getsize64 /dev/block/sda" in shell_str:
                return cp(f"{lun0_bytes}\n4096\n")
            if "BOOTENTRIES" in shell_str:
                if has_bootentries:
                    return cp("HAS_BOOTENTRIES\nHAS_ABL_NORMAL\nNormal Boot:ABL_normal.efi\n")
                return cp("")
            if "sgdisk -i 16" in shell_str:
                return cp(p16_text)
            if "sgdisk -i 17" in shell_str:
                return cp(p17_text)
            if "dd if=/dev/block/by-name/unixnu" in shell_str:
                return cp("SHNGROOT\nSHNGDATA\n")
            return cp("")

        return fake_run

    def test_detects_512gb_sku_and_passes(self):
        fake = self._mock_adb_for_device(lun0_bytes=509272391680, p16_gib=328)
        with mock.patch.object(subprocess, "run", side_effect=fake):
            code, rep = preflight.run_preflight(serial="TESTSER512")
        self.assertEqual(code, preflight.EXIT_OK)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["storage"]["sku"], "512GB")
        self.assertEqual(rep["partitions"]["headroom"]["target_data_gib"], 306)

    def test_detects_256gb_sku_and_passes(self):
        lun0_256 = int(235.9 * GIB)
        fake = self._mock_adb_for_device(lun0_bytes=lun0_256, p16_gib=150)
        with mock.patch.object(subprocess, "run", side_effect=fake):
            code, rep = preflight.run_preflight()
        self.assertEqual(code, preflight.EXIT_OK)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["storage"]["sku"], "256GB")
        self.assertEqual(rep["partitions"]["headroom"]["target_data_gib"], 128)

    def test_detects_256gb_sku_balanced_118g_p16(self):
        lun0_256 = int(235.9 * GIB)
        fake = self._mock_adb_for_device(lun0_bytes=lun0_256, p16_gib=118)
        with mock.patch.object(subprocess, "run", side_effect=fake):
            code, rep = preflight.run_preflight()
        self.assertEqual(code, preflight.EXIT_OK)
        self.assertEqual(rep["storage"]["sku"], "256GB")
        self.assertEqual(rep["partitions"]["headroom"]["target_data_gib"], 96)

    def test_rejects_non_opd2515_device(self):
        fake = self._mock_adb_for_device(model="Pixel 9 Pro", device="caiman")
        with mock.patch.object(subprocess, "run", side_effect=fake):
            code, rep = preflight.run_preflight()
        self.assertEqual(code, preflight.EXIT_SAFETY)
        self.assertFalse(rep["ok"])

    def test_rejects_opd2516_variant(self):
        fake = self._mock_adb_for_device(model="OPD2516", device="OP6548L2")
        with mock.patch.object(subprocess, "run", side_effect=fake):
            code, rep = preflight.run_preflight()
        self.assertEqual(code, preflight.EXIT_SAFETY)
        self.assertIn("OPD2516", rep["checks"][-1]["message"])

    def test_rejects_locked_bootloader(self):
        fake = self._mock_adb_for_device(locked="1", vboot="green")
        with mock.patch.object(subprocess, "run", side_effect=fake):
            code, rep = preflight.run_preflight()
        self.assertEqual(code, preflight.EXIT_SAFETY)

    def test_rejects_existing_p17_with_ef00(self):
        fake = self._mock_adb_for_device(p17_guid=preflight.FORBIDDEN_EF00_GUID)
        with mock.patch.object(subprocess, "run", side_effect=fake):
            code, rep = preflight.run_preflight()
        self.assertEqual(code, preflight.EXIT_SAFETY)
        self.assertTrue(any("EF00" in c["message"] and not c["passed"] for c in rep["checks"]))

    def test_dry_run_json_executes_zero_adb_calls(self):
        buf = io.StringIO()
        with mock.patch.object(subprocess, "run") as m_run, redirect_stdout(buf):
            rc = preflight.main(["--dry-run", "--json", "--serial", "SER01"])
        self.assertEqual(rc, 0)
        m_run.assert_not_called()
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["serial"], "SER01")


class TestBackupDevice(unittest.TestCase):
    def test_refuses_overwrite_existing_verified_backup_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            with mock.patch.object(subprocess, "run") as m_run:
                code, rep = backup.run_backup(out_dir=bdir, force=False)
            self.assertEqual(code, backup.EXIT_SAFETY)
            self.assertIn("--force", rep["error"])
            m_run.assert_not_called()

    def test_successful_backup_and_cold_verify(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "fresh_backup"
            blobs = {
                "sda-gpt-primary.bin": make_fake_gpt_primary(),
                "sda-gpt-backup.bin": make_fake_gpt_backup(),
                "efisp-sde88.bin": b"EFISP_DATA" * 128,
                "BOOTENTRIES.orig": b"Normal Boot:ABL_normal.efi\n",
            }
            sums = {k: sha256_b(v) for k, v in blobs.items()}
            sha_out = "\n".join(f"{sums[k]}  {k}" for k in backup.BACKUP_FILES) + "\n"

            def fake_run(cmd, **kwargs):
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    return cp(("OPD2515" if cmd[-1] == "ro.product.model" else "OP6548L1") + "\n")
                if "pull" in cmd:
                    remote = cmd[cmd.index("pull") + 1]
                    local = Path(cmd[cmd.index("pull") + 2])
                    fname = Path(remote).name
                    local.write_bytes(blobs[fname])
                    return cp("1 file pulled.\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp("509272391680\n4096\n")
                if "sha256sum" in s:
                    return cp(sha_out)
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                code, rep = backup.run_backup(out_dir=out_dir, serial="ABC123")
            self.assertEqual(code, backup.EXIT_OK, rep)
            self.assertTrue(rep["ok"])
            self.assertTrue((out_dir / "SHA256SUMS.txt").is_file())
            self.assertEqual(len(rep["files"]), 4)


class TestSetupDualbootP17(unittest.TestCase):
    def test_refuses_missing_backup_before_adb(self):
        with tempfile.TemporaryDirectory() as td:
            kdir, _ = create_payload_kit(Path(td))
            missing_bk = Path(td) / "no_such_backup"
            with mock.patch.object(subprocess, "run") as m_run:
                code, rep = setup_p17.run_setup(backup_dir=missing_bk, payload_dir=kdir)
            self.assertEqual(code, setup_p17.EXIT_SAFETY)
            self.assertIn("Backup directory does not exist", rep["error"])
            m_run.assert_not_called()

    def test_refuses_corrupt_backup_sha_before_adb(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            kdir, _ = create_payload_kit(Path(td))
            (bdir / "BOOTENTRIES.orig").write_bytes(b"TAMPERED\n")
            with mock.patch.object(subprocess, "run") as m_run:
                code, rep = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir)
            self.assertEqual(code, setup_p17.EXIT_SAFETY)
            self.assertIn("SHA-256 mismatch", rep["error"])
            m_run.assert_not_called()

    def test_hard_refuses_ef00_code_and_guid(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            kdir, _ = create_payload_kit(Path(td))
            for bad_type in ("EF00", "ef00", "C12A7328-F81F-11D2-BA4B-00A0C93EC93B", "8300"):
                with mock.patch.object(subprocess, "run") as m_run:
                    code, rep = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir, gpt_type=bad_type, dry_run=True)
                self.assertEqual(code, setup_p17.EXIT_SAFETY, f"Failed to reject {bad_type}")
                m_run.assert_not_called()

    def test_rejects_boot_guard_keys_in_unixnu_toml(self):
        base_toml = TEMPLATE_TOML.read_text(encoding="utf-8")
        for bad_line in (
            'fallback = "ipados-stable"',
            "max_failures = 2",
            'boot_guard_platform = "opd2515"',
        ):
            mutated = base_toml.replace('default = "ipados-stable"', f'default = "ipados-stable"\n{bad_line}')
            ok, errs = setup_p17.validate_unixnu_toml(mutated)
            self.assertFalse(ok, f"Should reject Boot Guard key: {bad_line}")
            self.assertTrue(any("Boot Guard" in e for e in errs))

    def test_rejects_fb_10bit_unless_allowed(self):
        base_toml = TEMPLATE_TOML.read_text(encoding="utf-8")
        mutated = base_toml.replace("fb-bgra=1", "fb-bgra=1 fb-10bit=1")
        ok_default, errs = setup_p17.validate_unixnu_toml(mutated, allow_10bit=False)
        self.assertFalse(ok_default)
        self.assertTrue(any("fb-10bit=1" in e for e in errs))
        ok_override, _ = setup_p17.validate_unixnu_toml(mutated, allow_10bit=True)
        self.assertTrue(ok_override)

    def test_rejects_oversized_boot_args(self):
        base_toml = TEMPLATE_TOML.read_text(encoding="utf-8")
        long_arg = "x=1 " * 260  # > 1020 bytes
        mutated = base_toml.replace("lite=1", f"lite=1 {long_arg}")
        ok, errs = setup_p17.validate_unixnu_toml(mutated)
        self.assertFalse(ok)
        self.assertTrue(any("1019" in e for e in errs))

    def test_template_toml_validates_cleanly(self):
        text = TEMPLATE_TOML.read_text(encoding="utf-8")
        ok1, errs1 = setup_p17.validate_unixnu_toml(text)
        ok2, errs2 = upgrade_p17.validate_unixnu_toml(text)
        self.assertTrue(ok1, errs1)
        self.assertTrue(ok2, errs2)

    def test_drid_v2_format_crc_and_uniqueness_across_calls(self):
        rec1 = setup_p17.generate_unique_drid_v2()
        rec2 = setup_p17.generate_unique_drid_v2()
        self.assertEqual(len(rec1), 64)
        self.assertEqual(len(rec2), 64)
        self.assertNotEqual(rec1, rec2, "Two generated DRID v2 records must be unique")

        m1 = setup_p17.validate_drid_v2(rec1)
        m2 = setup_p17.validate_drid_v2(rec2)
        self.assertNotEqual(m1["ecid"], m2["ecid"])
        self.assertNotEqual(m1["mac"], m2["mac"])
        self.assertNotEqual(m1["serial"], m2["serial"])
        self.assertNotEqual(m1["mlb"], m2["mlb"])

        # Exact byte-level checks matching DarwinIdentity.h
        self.assertEqual(rec1[0:4], b"DRID")
        self.assertEqual(struct.unpack_from("<H", rec1, 4)[0], 2)
        self.assertEqual(rec1[6:8], b"\x00\x00")
        self.assertEqual(rec1[16] & 0x03, 0x02)  # locally administered unicast MAC
        self.assertEqual(rec1[22:28], b"\x00" * 6)
        self.assertEqual(rec1[55:60], b"\x00" * 5)
        self.assertEqual(struct.unpack_from("<I", rec1, 60)[0], zlib.crc32(rec1[:60]) & 0xFFFFFFFF)

        # Corrupting 1 bit must fail CRC validation
        bad = bytearray(rec1)
        bad[10] ^= 0x01
        with self.assertRaises(ValueError):
            setup_p17.validate_drid_v2(bytes(bad))

    def test_live_setup_creates_0700_and_never_touches_protected_partitions(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            kdir, ksums = create_payload_kit(Path(td))
            executed_cmds: list[str] = []
            created_p17 = {"done": False}
            pushed_id_sha = {"sha": ""}

            p16_sectors = (328 * GIB) // SECTOR
            p16_first = 38350592
            p16_last = p16_first + p16_sectors - 1
            p16_new_last, p17_start, p17_end = setup_p17.compute_p16_p17_lba(p16_first, p16_last)

            def fake_run(cmd, **kwargs):
                executed_cmds.append(" ".join(cmd))
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                if "push" in cmd:
                    src = Path(cmd[cmd.index("push") + 1])
                    dst = cmd[cmd.index("push") + 2]
                    if dst.endswith("/IDENTITY.BIN"):
                        pushed_id_sha["sha"] = sha256_b(src.read_bytes())
                    return cp("pushed\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp("509272391680\n4096\n")
                if "sgdisk -i 16" in s:
                    return cp(make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p16_last))
                if "sgdisk -i 17" in s:
                    if created_p17["done"]:
                        return cp(make_sgdisk_info(17, "unixnu_esp", setup_p17.ALLOWED_P17_TYPE_GUID, p17_start, p17_end))
                    return cp("Partition #17 does not exist.\n")
                if "--typecode=17:0700" in s:
                    created_p17["done"] = True
                    return cp("No problems found. 0 free sectors.\n")
                if "NOT_EXPOSED" in s:
                    return cp("/dev/block/by-name/unixnu_esp\n")
                if "drop_caches" in s:
                    lines = [
                        "IDENTITY_BEFORE=MISSING",
                        f"{ksums['UniXNU.efi']}  EFI/BOOT/BOOTAA64.EFI",
                        f"{ksums['UniXNU.efi']}  EFI/UniXNU/UniXNU.efi",
                        f"{ksums['DarwinBoot.efi']}  EFI/UniXNU/Drivers/DarwinBoot.efi",
                        f"{ksums['unixnu.toml']}  EFI/UniXNU/unixnu.toml",
                        f"{pushed_id_sha['sha']}  EFI/UniXNU/IDENTITY.BIN",
                        f"{ksums['scratch-data.img']}  EFI/UniXNU/Payloads/scratch-data.img",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-stable.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-stable.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-stable.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-stable.macho.trustcache",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-next.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-next.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-next.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-next.macho.trustcache",
                    ]
                    return cp("\n".join(lines) + "\n")
                if "BOOTENTRIES" in s:
                    return cp(f"{ksums['UniXNU.efi']}  /mnt/vendor/persist/efisp/UniXNU.efi\n")
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                code, rep = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir)

            self.assertEqual(code, setup_p17.EXIT_OK, rep)
            self.assertTrue(rep["ok"])
            joined = "\n".join(executed_cmds)
            self.assertIn("--typecode=17:0700", joined)
            self.assertIn("sgdisk --verify /dev/block/sda", joined)
            self.assertIn("-F 32 -S 4096", joined)
            self.assertIn("iPadOS 27:UniXNU.efi", joined)
            # Ironclad redline: NEVER touch sde88, boot_a, abl_, xbl_, userdata, or EF00
            for forbidden in ("/dev/block/sde88", "boot_a", "abl_a", "abl_b", "xbl_", "userdata", "EF00"):
                self.assertNotIn(forbidden, joined)

    def test_fresh_setup_corrupted_identity_bin_cold_read_fails_exit_4(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            kdir, ksums = create_payload_kit(Path(td))
            created_p17 = {"done": False}
            p16_first = 38350592
            p16_last = p16_first + (328 * GIB) // SECTOR - 1
            _, p17_start, p17_end = setup_p17.compute_p16_p17_lba(p16_first, p16_last)

            def fake_run(cmd, **kwargs):
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                if "push" in cmd:
                    return cp("pushed\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp(f"{DEFAULT_512G_BYTES}\n4096\n")
                if "sgdisk -i 16" in s:
                    return cp(make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p16_last))
                if "sgdisk -i 17" in s:
                    if created_p17["done"]:
                        return cp(make_sgdisk_info(17, "unixnu_esp", setup_p17.ALLOWED_P17_TYPE_GUID, p17_start, p17_end))
                    return cp("Partition #17 does not exist.\n")
                if "--typecode=17:0700" in s:
                    created_p17["done"] = True
                    return cp("No problems found.\n")
                if "NOT_EXPOSED" in s:
                    return cp("/dev/block/sda17\n")
                if "drop_caches" in s:
                    lines = [
                        "IDENTITY_BEFORE=MISSING",
                        f"{ksums['UniXNU.efi']}  EFI/BOOT/BOOTAA64.EFI",
                        f"{ksums['UniXNU.efi']}  EFI/UniXNU/UniXNU.efi",
                        f"{ksums['DarwinBoot.efi']}  EFI/UniXNU/Drivers/DarwinBoot.efi",
                        f"{ksums['unixnu.toml']}  EFI/UniXNU/unixnu.toml",
                        f"{'f' * 64}  EFI/UniXNU/IDENTITY.BIN",  # Corrupted cold read!
                        f"{ksums['scratch-data.img']}  EFI/UniXNU/Payloads/scratch-data.img",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-stable.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-stable.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-stable.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-stable.macho.trustcache",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-next.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-next.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-next.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-next.macho.trustcache",
                    ]
                    return cp("\n".join(lines) + "\n")
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                code, rep = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir)
            self.assertEqual(code, setup_p17.EXIT_INTEGRITY, rep)
            self.assertIn("IDENTITY.BIN", rep["error"])

    def test_two_phase_reboot_when_sda17_not_exposed_then_resume_format_p17(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            kdir, ksums = create_payload_kit(Path(td))
            p16_first = 38350592
            p16_last = p16_first + (328 * GIB) // SECTOR - 1
            _, p17_start, p17_end = setup_p17.compute_p16_p17_lba(p16_first, p16_last)

            # Phase 1: sgdisk succeeds, but Android kernel has not exposed sda17 yet (BLKRRPART EBUSY)
            phase1_cmds: list[str] = []
            created_p17 = {"done": False}

            def fake_phase1(cmd, **kwargs):
                phase1_cmds.append(" ".join(cmd))
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp(f"{DEFAULT_512G_BYTES}\n4096\n")
                if "sgdisk -i 16" in s:
                    return cp(make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p16_last))
                if "sgdisk -i 17" in s:
                    if created_p17["done"]:
                        return cp(make_sgdisk_info(17, "unixnu_esp", setup_p17.ALLOWED_P17_TYPE_GUID, p17_start, p17_end))
                    return cp("Partition #17 does not exist.\n")
                if "--typecode=17:0700" in s:
                    created_p17["done"] = True
                    return cp("No problems found.\n")
                if "NOT_EXPOSED" in s:
                    return cp("NOT_EXPOSED\n")
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_phase1):
                c1, r1 = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir)
            self.assertEqual(c1, setup_p17.EXIT_OK, r1)
            self.assertTrue(r1["reboot_required"])
            self.assertFalse(r1["completed"])
            self.assertIn("--skip-partition --format-p17", r1["resume_command"])
            self.assertNotIn("mkfs.vfat", "\n".join(phase1_cmds))

            # Phase 2: After adb reboot, sda17 is exposed -> resume with --skip-partition --format-p17
            phase2_cmds: list[str] = []
            pushed_id_sha = {"sha": ""}

            def fake_phase2(cmd, **kwargs):
                phase2_cmds.append(" ".join(cmd))
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                if "push" in cmd:
                    src = Path(cmd[cmd.index("push") + 1])
                    dst = cmd[cmd.index("push") + 2]
                    if dst.endswith("/IDENTITY.BIN"):
                        pushed_id_sha["sha"] = sha256_b(src.read_bytes())
                    return cp("pushed\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp(f"{DEFAULT_512G_BYTES}\n4096\n")
                if "sgdisk -i 16" in s:
                    return cp(make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p17_start - 1))
                if "sgdisk -i 17" in s:
                    return cp(make_sgdisk_info(17, "unixnu_esp", setup_p17.ALLOWED_P17_TYPE_GUID, p17_start, p17_end))
                if "NOT_EXPOSED" in s:
                    return cp("/dev/block/by-name/unixnu_esp\n")
                if "drop_caches" in s:
                    lines = [
                        "IDENTITY_BEFORE=MISSING",
                        f"{ksums['UniXNU.efi']}  EFI/BOOT/BOOTAA64.EFI",
                        f"{ksums['UniXNU.efi']}  EFI/UniXNU/UniXNU.efi",
                        f"{ksums['DarwinBoot.efi']}  EFI/UniXNU/Drivers/DarwinBoot.efi",
                        f"{ksums['unixnu.toml']}  EFI/UniXNU/unixnu.toml",
                        f"{pushed_id_sha['sha']}  EFI/UniXNU/IDENTITY.BIN",
                        f"{ksums['scratch-data.img']}  EFI/UniXNU/Payloads/scratch-data.img",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-stable.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-stable.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-stable.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-stable.macho.trustcache",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-next.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-next.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-next.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-next.macho.trustcache",
                    ]
                    return cp("\n".join(lines) + "\n")
                if "BOOTENTRIES" in s:
                    return cp(f"{ksums['UniXNU.efi']}  /mnt/vendor/persist/efisp/UniXNU.efi\n")
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_phase2):
                c2, r2 = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir, skip_partition=True, format_p17=True)
            self.assertEqual(c2, setup_p17.EXIT_OK, r2)
            self.assertTrue(r2["completed"])
            self.assertFalse(r2["reboot_required"])
            self.assertIn("mkfs.vfat -F 32 -S 4096", "\n".join(phase2_cmds))
            self.assertNotIn("sgdisk --delete=16", "\n".join(phase2_cmds))

    def test_256gb_118g_p16_passes_headroom_without_explicit_data_gib(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td), total_lba=DEFAULT_256G_LBA)
            kdir, _ = create_payload_kit(Path(td))
            p16_first = 20000000
            p16_last = p16_first + (118 * GIB) // SECTOR - 1
            _, p17_start, p17_end = setup_p17.compute_p16_p17_lba(p16_first, p16_last)
            created_p17 = {"done": False}

            def fake_run(cmd, **kwargs):
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp(f"{DEFAULT_256G_BYTES}\n4096\n")
                if "sgdisk -i 16" in s:
                    return cp(make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p16_last))
                if "sgdisk -i 17" in s:
                    if created_p17["done"]:
                        return cp(make_sgdisk_info(17, "unixnu_esp", setup_p17.ALLOWED_P17_TYPE_GUID, p17_start, p17_end))
                    return cp("Partition #17 does not exist.\n")
                if "--typecode=17:0700" in s:
                    created_p17["done"] = True
                    return cp("No problems found.\n")
                if "NOT_EXPOSED" in s:
                    return cp("NOT_EXPOSED\n")
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                code, rep = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir, data_gib=None)
            self.assertEqual(code, setup_p17.EXIT_OK, rep)
            self.assertEqual(rep["target_data_gib"], 96)

    def test_skip_partition_format_p17_refuses_wrong_name_or_ef00(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            kdir, _ = create_payload_kit(Path(td))
            p16_first = 38350592
            p16_last = p16_first + (327 * GIB) // SECTOR - 1
            for bad_name, bad_guid in (
                ("other_part", setup_p17.ALLOWED_P17_TYPE_GUID),
                ("unixnu_esp", setup_p17.FORBIDDEN_EF00_GUID),
            ):
                cmds: list[str] = []

                def fake_run(cmd, **kwargs):
                    cmds.append(" ".join(cmd))
                    if "get-state" in cmd:
                        return cp("device\n")
                    if "getprop" in cmd:
                        m = {
                            "ro.product.model": "OPD2515",
                            "ro.product.device": "OP6548L1",
                            "ro.boot.flash.locked": "0",
                            "ro.boot.verifiedbootstate": "orange",
                        }
                        return cp(m.get(cmd[-1], "") + "\n")
                    s = cmd[-1]
                    if "su -c id" in s:
                        return cp("uid=0(root)\n")
                    if "blockdev --getsize64" in s:
                        return cp(f"{DEFAULT_512G_BYTES}\n4096\n")
                    if "sgdisk -i 16" in s:
                        return cp(make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p16_last))
                    if "sgdisk -i 17" in s:
                        return cp(make_sgdisk_info(17, bad_name, bad_guid, p16_last + 1, p16_last + 131072))
                    return cp("")

                with mock.patch.object(subprocess, "run", side_effect=fake_run):
                    code, _ = setup_p17.run_setup(
                        backup_dir=bdir, payload_dir=kdir, skip_partition=True, format_p17=True
                    )
                self.assertEqual(code, setup_p17.EXIT_SAFETY)
                self.assertNotIn("mkfs", "\n".join(cmds))

    def test_skip_partition_detects_altered_preserved_identity_bin(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            kdir, ksums = create_payload_kit(Path(td))
            p16_first = 38350592
            p16_last = p16_first + (327 * GIB) // SECTOR - 1

            def fake_run(cmd, **kwargs):
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                if "push" in cmd:
                    return cp("pushed\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp(f"{DEFAULT_512G_BYTES}\n4096\n")
                if "sgdisk -i 16" in s:
                    return cp(make_sgdisk_info(16, "unixnu", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", p16_first, p16_last))
                if "sgdisk -i 17" in s:
                    return cp(make_sgdisk_info(17, "unixnu_esp", setup_p17.ALLOWED_P17_TYPE_GUID, p16_last + 1, p16_last + 131072))
                if "NOT_EXPOSED" in s:
                    return cp("/dev/block/by-name/unixnu_esp\n")
                if "drop_caches" in s:
                    lines = [
                        f"IDENTITY_BEFORE={'a' * 64}",
                        f"{ksums['UniXNU.efi']}  EFI/BOOT/BOOTAA64.EFI",
                        f"{ksums['UniXNU.efi']}  EFI/UniXNU/UniXNU.efi",
                        f"{ksums['DarwinBoot.efi']}  EFI/UniXNU/Drivers/DarwinBoot.efi",
                        f"{ksums['unixnu.toml']}  EFI/UniXNU/unixnu.toml",
                        f"{'b' * 64}  EFI/UniXNU/IDENTITY.BIN",  # Altered vs IDENTITY_BEFORE!
                        f"{ksums['scratch-data.img']}  EFI/UniXNU/Payloads/scratch-data.img",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-stable.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-stable.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-stable.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-stable.macho.trustcache",
                        f"{ksums['kernel-stable.macho']}  EFI/UniXNU/Payloads/kernel-next.macho",
                        f"{ksums['kernel-stable.macho.adt']}  EFI/UniXNU/Payloads/kernel-next.macho.adt",
                        f"{ksums['kernel-stable.macho.gpuaddon']}  EFI/UniXNU/Payloads/kernel-next.macho.gpuaddon",
                        f"{ksums['kernel-stable.macho.trustcache']}  EFI/UniXNU/Payloads/kernel-next.macho.trustcache",
                    ]
                    return cp("\n".join(lines) + "\n")
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                code, rep = setup_p17.run_setup(backup_dir=bdir, payload_dir=kdir, skip_partition=True)
            self.assertEqual(code, setup_p17.EXIT_INTEGRITY, rep)
            self.assertIn("alteration", rep["error"])


class TestAtomicUpgradeP17(unittest.TestCase):
    def _mock_upgrade_adb(
        self,
        expected_sums: dict[str, str],
        corrupt_cold_key: str | None = None,
        identity_before: str = "a" * 64,
        identity_after: str | None = None,
    ):
        id_after = identity_before if identity_after is None else identity_after
        recorded: list[str] = []

        def fake_run(cmd, **kwargs):
            recorded.append(" ".join(cmd))
            if "get-state" in cmd:
                return cp("device\n")
            if "getprop" in cmd:
                m = {
                    "ro.product.model": "OPD2515",
                    "ro.product.device": "OP6548L1",
                    "ro.boot.flash.locked": "0",
                    "ro.boot.verifiedbootstate": "orange",
                }
                return cp(m.get(cmd[-1], "") + "\n")
            if "push" in cmd:
                return cp("pushed\n")
            s = cmd[-1]
            if "su -c id" in s:
                return cp("uid=0(root)\n")
            if "sgdisk -i 17" in s:
                return cp(make_sgdisk_info(17, "unixnu_esp", upgrade_p17.ALLOWED_P17_GUID, 1000, 132071))
            if "cd /data/local/tmp/opd2515-upgrade && sha256sum" in s:
                return cp("\n".join(f"{v}  {k}" for k, v in expected_sums.items()) + "\n")
            if "drop_caches" in s:
                lines = [f"IDENTITY_BEFORE={identity_before}", f"IDENTITY_AFTER={id_after}"]
                for name, digest in expected_sums.items():
                    rel = "EFI/UniXNU/unixnu.toml" if name == "unixnu.toml" else f"EFI/UniXNU/Payloads/{name}"
                    out_d = ("0" * 64) if name == corrupt_cold_key else digest
                    lines.append(f"{out_d}  {rel}")
                return cp("\n".join(lines) + "\n")
            return cp("")

        return fake_run, recorded

    def test_rejects_boot_guard_and_10bit_before_adb(self):
        with tempfile.TemporaryDirectory() as td:
            bad_bg = TEMPLATE_TOML.read_text(encoding="utf-8") + '\n[boot_extra]\nboot_guard_platform = "opd2515"\n'
            udir, _ = create_upgrade_dir(Path(td), toml_text=bad_bg)
            with mock.patch.object(subprocess, "run") as m_run:
                code, rep = upgrade_p17.run_upgrade(upgrade_dir=udir)
            self.assertEqual(code, upgrade_p17.EXIT_SAFETY)
            self.assertIn("Boot Guard", rep["error"])
            m_run.assert_not_called()

        with tempfile.TemporaryDirectory() as td:
            bad_10 = TEMPLATE_TOML.read_text(encoding="utf-8").replace("fb-bgra=1", "fb-bgra=1 fb-10bit=1")
            udir, _ = create_upgrade_dir(Path(td), toml_text=bad_10)
            with mock.patch.object(subprocess, "run") as m_run:
                code, _ = upgrade_p17.run_upgrade(upgrade_dir=udir, allow_10bit=False)
            self.assertEqual(code, upgrade_p17.EXIT_SAFETY)
            m_run.assert_not_called()

    def test_atomic_upgrade_rotate_and_cold_verify_passes(self):
        with tempfile.TemporaryDirectory() as td:
            udir, sums = create_upgrade_dir(Path(td))
            fake, cmds = self._mock_upgrade_adb(sums)
            with mock.patch.object(subprocess, "run", side_effect=fake):
                code, rep = upgrade_p17.run_upgrade(upgrade_dir=udir, rotate_to_next=True)
            self.assertEqual(code, upgrade_p17.EXIT_OK, rep)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["identity_check"]["untouched"])
            joined = "\n".join(cmds)
            self.assertIn("kernel-next.macho.tmp", joined)
            self.assertIn("echo 3 > /proc/sys/vm/drop_caches", joined)
            self.assertIn("mount -t vfat -o ro", joined)

    def test_cold_read_sha_mismatch_fails_with_exit_4(self):
        with tempfile.TemporaryDirectory() as td:
            udir, sums = create_upgrade_dir(Path(td))
            fake, _ = self._mock_upgrade_adb(sums, corrupt_cold_key="kernel-stable.macho")
            with mock.patch.object(subprocess, "run", side_effect=fake):
                code, rep = upgrade_p17.run_upgrade(upgrade_dir=udir)
            self.assertEqual(code, upgrade_p17.EXIT_INTEGRITY)
            self.assertIn("COLD-READ SHA-256 MISMATCH", rep["error"])

    def test_identity_bin_tamper_fails_with_exit_4(self):
        with tempfile.TemporaryDirectory() as td:
            udir, sums = create_upgrade_dir(Path(td))
            fake, _ = self._mock_upgrade_adb(sums, identity_before="a" * 64, identity_after="b" * 64)
            with mock.patch.object(subprocess, "run", side_effect=fake):
                code, rep = upgrade_p17.run_upgrade(upgrade_dir=udir)
            self.assertEqual(code, upgrade_p17.EXIT_INTEGRITY)
            self.assertIn("IDENTITY.BIN", rep["error"])


class TestRollbackFactory(unittest.TestCase):
    def test_refuses_corrupt_backup_sha_before_adb(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            (bdir / "efisp-sde88.bin").write_bytes(b"CORRUPTED_SDE88")
            with mock.patch.object(subprocess, "run") as m_run:
                code, rep = rollback.run_rollback(backup_dir=bdir)
            self.assertEqual(code, rollback.EXIT_INTEGRITY)
            self.assertIn("SHA-256 mismatch", rep["error"])
            m_run.assert_not_called()

    def test_refuses_missing_backup_file_before_adb(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, _ = create_verified_backup_dir(Path(td))
            (bdir / "sda-gpt-backup.bin").unlink()
            with mock.patch.object(subprocess, "run") as m_run:
                code, _ = rollback.run_rollback(backup_dir=bdir)
            self.assertEqual(code, rollback.EXIT_SAFETY)
            m_run.assert_not_called()

    def test_live_rollback_verifies_readback_and_never_touches_sde88_or_userdata(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, _, sums = create_verified_backup_dir(Path(td))
            cmds: list[str] = []

            def fake_run(cmd, **kwargs):
                cmds.append(" ".join(cmd))
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                if "push" in cmd:
                    return cp("pushed\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    return cp("509272391680\n4096\n")
                if "sha256sum sda-gpt-primary.bin" in s:
                    return cp(
                        f"{sums['sda-gpt-primary.bin']}  sda-gpt-primary.bin\n"
                        f"{sums['sda-gpt-backup.bin']}  sda-gpt-backup.bin\n"
                        f"{sums['BOOTENTRIES.orig']}  BOOTENTRIES.orig\n"
                    )
                if "rm -f /mnt/vendor/persist/efisp/UniXNU.efi" in s:
                    return cp(
                        f"{sums['sda-gpt-primary.bin']}  sda-gpt-primary.bin\n"
                        f"{sums['sda-gpt-backup.bin']}  sda-gpt-backup.bin\n"
                        f"{sums['BOOTENTRIES.orig']}  BOOTENTRIES.orig\n"
                        "UNIXNU_REMOVED=1\n"
                    )
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                code, rep = rollback.run_rollback(backup_dir=bdir)

            self.assertEqual(code, rollback.EXIT_OK, rep)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["unixnu_efi_removed"])
            joined = "\n".join(cmds)
            self.assertIn("seek=124334075", joined)
            self.assertIn("seek=0", joined)
            self.assertIn("rm -f /mnt/vendor/persist/efisp/UniXNU.efi", joined)
            for forbidden in ("sde88", "userdata", "SHNGDATA", "boot_a", "abl_"):
                self.assertNotIn(forbidden, joined)

    def test_refuses_cross_sku_256g_backup_on_512g_device_zero_writes(self):
        with tempfile.TemporaryDirectory() as td:
            # Valid 256 GB backup with valid UEFI GPT CRC headers
            bdir, _, _ = create_verified_backup_dir(Path(td), total_lba=DEFAULT_256G_LBA)
            cmds: list[str] = []

            def fake_run(cmd, **kwargs):
                cmds.append(" ".join(cmd))
                if "get-state" in cmd:
                    return cp("device\n")
                if "getprop" in cmd:
                    m = {
                        "ro.product.model": "OPD2515",
                        "ro.product.device": "OP6548L1",
                        "ro.boot.flash.locked": "0",
                        "ro.boot.verifiedbootstate": "orange",
                    }
                    return cp(m.get(cmd[-1], "") + "\n")
                s = cmd[-1]
                if "su -c id" in s:
                    return cp("uid=0(root)\n")
                if "blockdev --getsize64" in s:
                    # Connected device is a 512 GB OPD2515!
                    return cp(f"{DEFAULT_512G_BYTES}\n4096\n")
                return cp("")

            with mock.patch.object(subprocess, "run", side_effect=fake_run):
                code, rep = rollback.run_rollback(backup_dir=bdir)

            self.assertEqual(code, rollback.EXIT_SAFETY, rep)
            self.assertIn("Cross-SKU", rep["error"])
            joined = "\n".join(cmds)
            self.assertNotIn("dd if=", joined)
            self.assertNotIn(" push ", joined)

    def test_refuses_corrupt_gpt_header_crc_before_adb(self):
        with tempfile.TemporaryDirectory() as td:
            bdir, blobs, _ = create_verified_backup_dir(Path(td))
            bad_primary = bytearray(blobs["sda-gpt-primary.bin"])
            bad_primary[SECTOR + 24] ^= 0xFF  # Corrupt header field without recomputing GPT CRC
            (bdir / "sda-gpt-primary.bin").write_bytes(bytes(bad_primary))
            # Recompute SHA256SUMS.txt so file SHA passes, isolating the GPT header CRC gate
            blobs["sda-gpt-primary.bin"] = bytes(bad_primary)
            (bdir / "SHA256SUMS.txt").write_text(
                "\n".join(f"{sha256_b(v)}  {k}" for k, v in blobs.items()) + "\n", encoding="utf-8"
            )
            with mock.patch.object(subprocess, "run") as m_run:
                code, rep = rollback.run_rollback(backup_dir=bdir)
            self.assertEqual(code, rollback.EXIT_INTEGRITY, rep)
            self.assertIn("CRC-32 mismatch", rep["error"])
            m_run.assert_not_called()


class TestSkillPackageHygiene(unittest.TestCase):
    def test_all_scripts_executable_and_no_forbidden_leaks(self):
        expected_scripts = [
            "preflight_check.py",
            "backup_device.py",
            "setup_dualboot_p17.py",
            "atomic_upgrade_p17.py",
            "rollback_factory.py",
        ]
        for name in expected_scripts:
            sp = SCRIPTS_DIR / name
            self.assertTrue(sp.is_file(), f"Missing script {name}")
            self.assertTrue(os.access(sp, os.X_OK), f"Script not executable: {sp}")

        # Hygiene check across entire repo (no private LAN IPs, local user home paths, or token files)
        forbidden_patterns = [
            re.compile(r"\b192\.168\.\d+\.\d+\b"),
            re.compile(r"\b10\.\d+\.\d+\.\d+\b"),
            re.compile(r"/Users/[A-Za-z0-9_.-]+"),
            re.compile(r"/home/[A-Za-z0-9_.-]+"),
        ]
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts or ".git" in path.parts:
                continue
            if path.resolve() == Path(__file__).resolve():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for pat in forbidden_patterns:
                self.assertIsNone(pat.search(text), f"Forbidden leak {pat.pattern!r} in {path}")


if __name__ == "__main__":
    unittest.main()
