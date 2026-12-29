#!/usr/bin/env python3
"""Pure Python 3 stdlib Android Boot v0 + FAT32 ESP kit unpacker for OPD2515 iPadOS 27.

Unpacks a user's locally built Android Boot Image v0 (`ANDROID!` magic, 2K/4K pages)
without requiring `mtools` or macOS `hdiutil`:
  - Extracts `UniXNU.efi` (kernel section) and raw FAT32 payload (ramdisk section).
  - Parses FAT32 in pure Python (supports 512 B & 4096 B sectors, MBR wrapper or
    superfloppy, VFAT Long File Names, multi-cluster files & directories).
  - Stages either:
      * `--mode full-kit`  -> complete directory ready for `setup_dualboot_p17.py --payload-dir`
      * `--mode upgrade-5` -> 5-file bundle (or 6-file with `--include-vroot` for cross-anchor
        self-built kernel upgrades) ready for `atomic_upgrade_p17.py --upgrade-dir`
  - Generates a clean validated `unixnu.toml` (from ../resources/unixnu.toml.template by
    default, rejecting macOS Boot Guard keys, `fb-10bit=1` unless --allow-10bit, and
    kernel `args >= 1020 B`) and `SHA256SUMS.txt`.

Safety guarantee:
  100% host-side read-only on input boot.img. Never touches any connected device.

Exit codes:
  0: Extraction & SHA256SUMS.txt staging succeeded.
  1: Runtime / malformed FAT32 or boot.img parse error.
  2: Invalid CLI arguments or missing required files in boot.img.
  3: Safety-gate refusal (Boot Guard keys / fb-10bit=1 / oversized args / /dev/ target).
  4: Integrity verification failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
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

DEFAULT_TEMPLATE_TOML = Path(__file__).resolve().parent.parent / "resources" / "unixnu.toml.template"
FORBIDDEN_BOOT_GUARD_KEYS = ("fallback", "max_failures", "boot_guard_platform")
MAX_BOOT_ARGS_BYTES = 1019

REQUIRED_KERNEL_SUFFIXES = ("", ".adt", ".gpuaddon", ".trustcache")
OPTIONAL_KERNEL_SUFFIXES = (".vroot",)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def align_up(val: int, page: int) -> int:
    return ((val + page - 1) // page) * page


def unpack_android_boot_v0(data: bytes) -> tuple[bytes, bytes, dict[str, int]]:
    """Unpack Android Boot Image Header v0 into (kernel_bytes, ramdisk_bytes, meta)."""
    if len(data) < 4096 or data[:8] != b"ANDROID!":
        raise ValueError("Not a valid Android boot image (missing ANDROID! magic).")
    kernel_size, _, ramdisk_size, _, _, _, _, page_size, hdr_ver = struct.unpack_from("<9I", data, 8)
    if hdr_ver != 0 or page_size not in (2048, 4096):
        raise ValueError(f"Unsupported Android boot header version={hdr_ver}, page_size={page_size}.")
    k_off = page_size
    r_off = k_off + align_up(kernel_size, page_size)
    if kernel_size == 0 or ramdisk_size == 0 or r_off + ramdisk_size > len(data):
        raise ValueError(
            f"Android boot image truncated or empty section (kernel={kernel_size}, ramdisk={ramdisk_size}, total={len(data)})."
        )
    kernel = data[k_off:k_off + kernel_size]
    ramdisk = data[r_off:r_off + ramdisk_size]
    return kernel, ramdisk, {
        "page_size": page_size,
        "kernel_size": kernel_size,
        "ramdisk_size": ramdisk_size,
    }


def _short_name_checksum(short11: bytes) -> int:
    s = 0
    for b in short11:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def _decode_lfn_fragment(entry: bytes) -> str:
    raw = entry[1:11] + entry[14:26] + entry[28:32]
    chars: list[str] = []
    for i in range(0, 26, 2):
        code = struct.unpack_from("<H", raw, i)[0]
        if code in (0x0000, 0xFFFF):
            break
        chars.append(chr(code))
    return "".join(chars)


class PureFat32Reader:
    """Zero-dependency read-only FAT32 filesystem reader supporting 512B/4096B sectors & VFAT LFNs."""

    def __init__(self, image: bytes) -> None:
        self._buf = memoryview(image)
        self._base = self._detect_fat32_offset()
        bpb = self._buf[self._base:self._base + 512]
        if len(bpb) < 90:
            raise ValueError("FAT32 image too small (<90 bytes).")
        self.bytes_per_sector = struct.unpack_from("<H", bpb, 11)[0]
        self.sectors_per_cluster = bpb[13]
        self.reserved_sectors = struct.unpack_from("<H", bpb, 14)[0]
        self.num_fats = bpb[16]
        self.fat_size_16 = struct.unpack_from("<H", bpb, 22)[0]
        self.fat_size_32 = struct.unpack_from("<I", bpb, 36)[0]
        self.root_cluster = struct.unpack_from("<I", bpb, 44)[0]

        if self.bytes_per_sector not in (512, 1024, 2048, 4096):
            raise ValueError(f"Unsupported FAT32 sector size: {self.bytes_per_sector}")
        if self.sectors_per_cluster == 0 or (self.sectors_per_cluster & (self.sectors_per_cluster - 1)) != 0:
            raise ValueError(f"Invalid FAT32 sectors_per_cluster: {self.sectors_per_cluster}")
        if self.fat_size_16 != 0 or self.fat_size_32 == 0 or self.num_fats == 0:
            raise ValueError("Image does not contain a valid FAT32 BPB.")

        self.cluster_size = self.bytes_per_sector * self.sectors_per_cluster
        self.fat_offset = self._base + self.reserved_sectors * self.bytes_per_sector
        self.fat_bytes = self.fat_size_32 * self.bytes_per_sector
        self.data_offset = self.fat_offset + self.num_fats * self.fat_bytes
        if self.data_offset > len(self._buf):
            raise ValueError("FAT32 data region begins past end of image.")

    def _is_fat32_bpb(self, offset: int) -> bool:
        if offset + 512 > len(self._buf):
            return False
        sec = self._buf[offset:offset + 512]
        if bytes(sec[510:512]) != b"\x55\xaa":
            return False
        bps = struct.unpack_from("<H", sec, 11)[0]
        f16 = struct.unpack_from("<H", sec, 22)[0]
        f32 = struct.unpack_from("<I", sec, 36)[0]
        fs_type = bytes(sec[82:90])
        return bps in (512, 1024, 2048, 4096) and f16 == 0 and f32 > 0 and (fs_type == b"FAT32   " or sec[16] in (1, 2))

    def _detect_fat32_offset(self) -> int:
        if self._is_fat32_bpb(0):
            return 0
        # Fallback: inspect MBR partition table entries (512 B or 4096 B LBA)
        if len(self._buf) >= 512 and bytes(self._buf[510:512]) == b"\x55\xaa":
            for idx in range(4):
                ent = self._buf[446 + idx * 16:446 + (idx + 1) * 16]
                ptype = ent[4]
                lba = struct.unpack_from("<I", ent, 8)[0]
                if ptype in (0x0B, 0x0C, 0x07, 0xEF) and lba > 0:
                    for sec_sz in (512, 4096):
                        off = lba * sec_sz
                        if self._is_fat32_bpb(off):
                            return off
        raise ValueError("Could not locate a valid FAT32 volume inside ramdisk payload.")

    def _next_cluster(self, cluster: int) -> int:
        off = self.fat_offset + cluster * 4
        if off + 4 > self.fat_offset + self.fat_bytes or off + 4 > len(self._buf):
            return 0x0FFFFFFF
        return struct.unpack_from("<I", self._buf, off)[0] & 0x0FFFFFFF

    def _read_chain(self, start_cluster: int, max_bytes: int | None = None) -> bytes:
        if start_cluster < 2:
            return b""
        out = bytearray()
        cur = start_cluster
        visited: set[int] = set()
        while 2 <= cur < 0x0FFFFFF8:
            if cur in visited:
                raise ValueError(f"FAT32 cluster loop detected at cluster {cur}")
            visited.add(cur)
            off = self.data_offset + (cur - 2) * self.cluster_size
            end = off + self.cluster_size
            if off < self.data_offset or end > len(self._buf):
                raise ValueError(f"FAT32 cluster {cur} out of image bounds")
            out.extend(self._buf[off:end])
            if max_bytes is not None and len(out) >= max_bytes:
                return bytes(out[:max_bytes])
            cur = self._next_cluster(cur)
        return bytes(out[:max_bytes] if max_bytes is not None else out)

    def list_dir(self, start_cluster: int) -> dict[str, dict[str, Any]]:
        raw = self._read_chain(start_cluster)
        entries: dict[str, dict[str, Any]] = {}
        lfn_parts: list[tuple[int, int, str]] = []

        for off in range(0, len(raw) - 31, 32):
            ent = raw[off:off + 32]
            first = ent[0]
            if first == 0x00:
                break
            if first == 0xE5:
                lfn_parts.clear()
                continue
            attr = ent[11]
            if attr == 0x0F:
                seq = first & 0x1F
                chk = ent[13]
                if first & 0x40:
                    lfn_parts = [(seq, chk, _decode_lfn_fragment(ent))]
                else:
                    lfn_parts.append((seq, chk, _decode_lfn_fragment(ent)))
                continue
            if attr & 0x08:  # Volume label
                lfn_parts.clear()
                continue

            short11 = ent[0:11]
            base = short11[0:8].rstrip(b" ").decode("ascii", errors="replace")
            ext = short11[8:11].rstrip(b" ").decode("ascii", errors="replace")
            short_name = f"{base}.{ext}" if ext else base

            name = short_name
            if lfn_parts:
                expected_chk = _short_name_checksum(short11)
                if all(chk == expected_chk for _, chk, _ in lfn_parts):
                    name = "".join(frag for _, _, frag in sorted(lfn_parts, key=lambda x: x[0]))
                lfn_parts.clear()

            if name in (".", ".."):
                continue
            hi = struct.unpack_from("<H", ent, 20)[0]
            lo = struct.unpack_from("<H", ent, 26)[0]
            cluster = (hi << 16) | lo
            size = struct.unpack_from("<I", ent, 28)[0]
            is_dir = bool(attr & 0x10)
            entries[name.lower()] = {
                "name": name,
                "cluster": cluster,
                "size": size,
                "is_dir": is_dir,
            }
        return entries

    def read_file(self, rel_path: str) -> bytes | None:
        parts = [p for p in rel_path.replace("\\", "/").strip("/").split("/") if p]
        if not parts:
            return None
        cur_cluster = self.root_cluster
        for idx, part in enumerate(parts):
            listing = self.list_dir(cur_cluster)
            item = listing.get(part.lower())
            if item is None:
                return None
            is_last = idx == len(parts) - 1
            if is_last:
                if item["is_dir"]:
                    return None
                return self._read_chain(item["cluster"], max_bytes=item["size"])
            if not item["is_dir"]:
                return None
            cur_cluster = item["cluster"]
        return None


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
                        errors.append(f"Forbidden macOS Boot Guard key '{path}{k}' in unixnu.toml.")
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
            errors.append(f"Entry '{entry_id}' contains forbidden 'fb-10bit=1' (pass --allow-10bit to override).")
        if len(arg_str.encode("utf-8")) > MAX_BOOT_ARGS_BYTES:
            errors.append(f"Entry '{entry_id}' args exceed {MAX_BOOT_ARGS_BYTES} bytes.")

    return len(errors) == 0, errors


def _extract_embedded_boot_args(fat: PureFat32Reader) -> str | None:
    """Extract the first entry's `args` string from EFI/UniXNU/unixnu.toml inside boot.img."""
    raw = fat.read_file("EFI/UniXNU/unixnu.toml")
    if raw is None:
        return None
    text = raw.decode("utf-8", errors="replace")
    if tomllib is not None:
        try:
            parsed = tomllib.loads(text)
            entries = parsed.get("entry")
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and isinstance(entry.get("args"), str) and entry["args"].strip():
                        return entry["args"].strip()
        except Exception:
            pass
    for line in text.splitlines():
        m = re.match(r'^\s*args\s*=\s*"([^"]*)"\s*(?:#.*)?$', line)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _replace_entry_args(toml_text: str, new_args: str) -> str:
    """Replace `args = "..."` on all [[entry]] lines while keeping the dual-slot template structure."""
    if "\n" in new_args or "\r" in new_args:
        raise ValueError("Preserved boot args must be a single line without embedded newlines.")
    escaped = new_args.replace("\\", "\\\\").replace('"', '\\"')
    out, count = re.subn(r'^(\s*args\s*=\s*)"[^"]*"', lambda m: f'{m.group(1)}"{escaped}"', toml_text, flags=re.M)
    if count == 0:
        raise ValueError("Template unixnu.toml contains no replaceable `args = \"...\"` lines.")
    return out


def run_extract_esp_kit(
    boot_img: Path,
    out_dir: Path,
    mode: str = "full-kit",
    unixnu_toml_override: Path | None = None,
    preserve_boot_args: bool = False,
    include_vroot: bool = False,
    allow_10bit: bool = False,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    if mode not in ("full-kit", "upgrade-5"):
        return EXIT_USAGE, {"ok": False, "error": f"--mode must be 'full-kit' or 'upgrade-5' (got {mode!r})"}
    if preserve_boot_args and unixnu_toml_override is not None:
        return EXIT_USAGE, {
            "ok": False,
            "error": "Cannot combine --preserve-boot-args with --unixnu-toml; choose one.",
        }
    if str(out_dir).startswith("/dev/"):
        return EXIT_SAFETY, {"ok": False, "error": f"REFUSED: Output directory must not target /dev/: {out_dir}"}
    if not boot_img.is_file():
        return EXIT_USAGE, {"ok": False, "error": f"Boot image not found: {boot_img}"}

    toml_src = unixnu_toml_override or DEFAULT_TEMPLATE_TOML
    if not toml_src.is_file():
        return EXIT_USAGE, {"ok": False, "error": f"unixnu.toml template/override not found: {toml_src}"}

    toml_text = toml_src.read_text(encoding="utf-8")
    toml_ok, toml_errs = validate_unixnu_toml(toml_text, allow_10bit=allow_10bit)
    if not toml_ok:
        return EXIT_SAFETY, {
            "ok": False,
            "error": "REFUSED: unixnu.toml failed safety validation: " + "; ".join(toml_errs),
            "toml_errors": toml_errs,
        }

    report: dict[str, Any] = {
        "ok": False,
        "dry_run": dry_run,
        "mode": mode,
        "boot_img": str(boot_img),
        "out_dir": str(out_dir),
        "toml_source": str(toml_src),
        "files": {},
    }

    try:
        raw = boot_img.read_bytes()
        unixnu_efi, ramdisk_bytes, boot_meta = unpack_android_boot_v0(raw)
        fat = PureFat32Reader(ramdisk_bytes)
        report["boot_header"] = boot_meta
        report["fat32"] = {
            "bytes_per_sector": fat.bytes_per_sector,
            "sectors_per_cluster": fat.sectors_per_cluster,
            "root_cluster": fat.root_cluster,
        }

        staged: dict[str, bytes] = {}
        missing: list[str] = []

        # Kernel 4 core files (+ optional .vroot in full-kit)
        for suf in REQUIRED_KERNEL_SUFFIXES:
            blob = fat.read_file(f"EFI/UniXNU/Payloads/kernel-stable.macho{suf}")
            if blob is None:
                blob = fat.read_file(f"EFI/UniXNU/Payloads/kernel.macho{suf}")
            if blob is None:
                missing.append(f"EFI/UniXNU/Payloads/kernel.macho{suf}")
            else:
                staged[f"kernel-stable.macho{suf}"] = blob

        if preserve_boot_args and unixnu_toml_override is None:
            embedded_args = _extract_embedded_boot_args(fat)
            if embedded_args is None:
                report["error"] = (
                    "REFUSED: --preserve-boot-args requested, but no valid `args` found in "
                    "EFI/UniXNU/unixnu.toml inside boot.img."
                )
                return EXIT_USAGE, report
            if "\n" in embedded_args or "\r" in embedded_args:
                report["error"] = (
                    "REFUSED: Preserved boot.img unixnu.toml args contain embedded newlines."
                )
                return EXIT_SAFETY, report
            toml_text = _replace_entry_args(toml_text, embedded_args)
            emb_ok, emb_errs = validate_unixnu_toml(toml_text, allow_10bit=allow_10bit)
            if not emb_ok:
                report["error"] = (
                    "REFUSED: Preserved boot.img unixnu.toml args failed safety validation: "
                    + "; ".join(emb_errs)
                )
                report["toml_errors"] = emb_errs
                return EXIT_SAFETY, report
            report["preserved_boot_args"] = True
            report["preserved_boot_args_bytes"] = len(embedded_args.encode("utf-8"))

        staged["unixnu.toml"] = toml_text.encode("utf-8")

        if mode == "full-kit":
            staged["UniXNU.efi"] = unixnu_efi
            darwin_boot = fat.read_file("EFI/UniXNU/Drivers/DarwinBoot.efi")
            if darwin_boot is None:
                missing.append("EFI/UniXNU/Drivers/DarwinBoot.efi")
            else:
                staged["DarwinBoot.efi"] = darwin_boot

            scratch = fat.read_file("EFI/UniXNU/Payloads/scratch-data.img")
            if scratch is None:
                missing.append("EFI/UniXNU/Payloads/scratch-data.img")
            else:
                staged["scratch-data.img"] = scratch

        if mode == "full-kit" or include_vroot:
            for suf in OPTIONAL_KERNEL_SUFFIXES:
                vblob = fat.read_file(f"EFI/UniXNU/Payloads/kernel-stable.macho{suf}")
                if vblob is None:
                    vblob = fat.read_file(f"EFI/UniXNU/Payloads/kernel.macho{suf}")
                if vblob is not None:
                    staged[f"kernel-stable.macho{suf}"] = vblob
                elif include_vroot:
                    missing.append(f"EFI/UniXNU/Payloads/kernel.macho{suf}")

        if missing:
            report["error"] = f"Missing required files inside boot.img FAT32 payload: {', '.join(missing)}"
            return EXIT_USAGE, report

        if dry_run:
            for fname, blob in sorted(staged.items()):
                report["files"][fname] = {"bytes": len(blob), "sha256": sha256_bytes(blob)}
            report["ok"] = True
            return EXIT_OK, report

        out_dir.mkdir(parents=True, exist_ok=True)
        sums_lines: list[str] = []
        for fname in sorted(staged):
            blob = staged[fname]
            dest = out_dir / fname
            dest.write_bytes(blob)
            expected_sha = sha256_bytes(blob)
            if sha256_file(dest) != expected_sha:
                report["error"] = f"Post-write SHA-256 mismatch on {dest}."
                return EXIT_INTEGRITY, report
            report["files"][fname] = {"bytes": len(blob), "sha256": expected_sha}
            sums_lines.append(f"{expected_sha}  {fname}")

        (out_dir / "SHA256SUMS.txt").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
        report["ok"] = True
        return EXIT_OK, report
    except ValueError as exc:
        report["error"] = str(exc)
        return EXIT_RUNTIME, report
    except OSError as exc:
        report["error"] = f"I/O error: {exc}"
        return EXIT_RUNTIME, report


def format_human(report: dict[str, Any]) -> str:
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Extraction failed')}"
    tag = "DRY-RUN" if report.get("dry_run") else "OK"
    lines = [f"{tag}: Unpacked {report['mode']} ({len(report['files'])} files) from {report['boot_img']} -> {report['out_dir']}:"]
    for fname, meta in sorted(report["files"].items()):
        lines.append(f"  {fname:30s} {meta['bytes']:10d} B  sha256={meta['sha256'][:16]}...")
    if not report.get("dry_run"):
        lines.append("  SHA256SUMS.txt written & verified.")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Pure Python stdlib Android Boot v0 + FAT32 unpacker for OPD2515 iPadOS 27 (no mtools/hdiutil required)."
    )
    p.add_argument("--boot-img", required=True, type=Path, help="Locally built uncompressed Android Boot v0 image.")
    p.add_argument("--out", required=True, type=Path, help="Output staging directory.")
    p.add_argument(
        "--mode",
        choices=("full-kit", "upgrade-5"),
        default="full-kit",
        help="full-kit: for setup_dualboot_p17.py --payload-dir; upgrade-5: exact 5-file bundle for atomic_upgrade_p17.py.",
    )
    p.add_argument("--unixnu-toml", type=Path, default=None, help="Optional custom unixnu.toml (default: resources/unixnu.toml.template).")
    p.add_argument(
        "--preserve-boot-args",
        action="store_true",
        help="Copy the kernel `args` string from EFI/UniXNU/unixnu.toml inside --boot-img into the generated dual-slot template (still validated against safety rules).",
    )
    p.add_argument(
        "--include-vroot",
        action="store_true",
        help="Include kernel-stable.macho.vroot in upgrade-5 mode (and require it in full-kit mode) for cross-anchor self-built kernel upgrades.",
    )
    p.add_argument("--allow-10bit", action="store_true", help="Allow fb-10bit=1 in unixnu.toml (debug only).")
    p.add_argument("--dry-run", action="store_true", help="Parse and validate boot.img + FAT32 + unixnu.toml without writing files.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    code, report = run_extract_esp_kit(
        boot_img=args.boot_img,
        out_dir=args.out,
        mode=args.mode,
        unixnu_toml_override=args.unixnu_toml,
        preserve_boot_args=args.preserve_boot_args,
        include_vroot=args.include_vroot,
        allow_10bit=args.allow_10bit,
        dry_run=args.dry_run,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
