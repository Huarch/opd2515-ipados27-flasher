#!/usr/bin/env python3
"""Host-side DBRDISK1 SHNGDATA sparse seed inspector & resizer for OPD2515.

Pure Python 3 stdlib (zero third-party deps). Mirrors opd2515-ipados27/scripts/grow_data_seed.py
byte-for-byte for DBRDISK1 packing, SHNGSEED2 hashing, NXSB/APSB UUID validation,
and p16 unixnu capacity math for 256 GB (64/96/128 GiB) and 512 GB (306 GiB) models.

Modes:
  - inspect : Cross-platform read-only inspection of any DBRDISK1 .dbr (or .dbr.zst) seed.
  - grow    : Resizes a 2 GiB base seed (data-ram2g.dbr) strictly larger to --gib N
              (requires macOS `hdiutil` + `diskutil apfs resizeContainer`; --dry-run works on any OS).

Safety guarantee:
  100% host-side. Never touches any connected tablet or physical block device,
  refuses to overwrite existing output files, and refuses shrinking seeds.

Exit codes:
  0: Success (or dry-run passed).
  1: Runtime / OS tool error.
  2: Invalid CLI arguments or missing input seed.
  3: Safety-gate refusal (existing output, target <= base size, non-macOS live grow, /dev/ path).
  4: DBRDISK1 / APFS NXSB / APSB volume UUID verification failure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2
EXIT_SAFETY = 3
EXIT_INTEGRITY = 4

PAGE = 4096
GIB = 1024 ** 3
MIB = 1024 ** 2
MAX_INPUT = 256 * MIB
MAX_LOGICAL = 1024 ** 4
MAX_GIB = 1024
ZERO = bytes(MIB)
PLAIN_HASH_LIMIT = 2 * GIB
DEFAULT_VOLUME_UUID = ""
RECOMMENDED_SEEDS_256G = (64, 96, 128)
RECOMMENDED_SEEDS_512G = (306,)


def verify_grown_volume_uuids(
    base_uuids: list[str],
    grown_uuids: list[str],
    expected_uuid: str = "",
) -> str | None:
    """Validate APFS APSB volume UUIDs after growing.

    - When expected_uuid is empty (default auto-preserve mode): requires grown_uuids
      to be non-empty and to preserve every APSB volume UUID from the input base seed.
    - When expected_uuid is explicitly provided: strictly requires that UUID to appear
      in grown_uuids.
    """
    grown_set = {u.strip().upper() for u in grown_uuids if u.strip()}
    if expected_uuid.strip():
        want = expected_uuid.strip().upper()
        if want not in grown_set:
            return f"APFS Data volume UUID mismatch: expected {want}, found {sorted(grown_set)}"
        return None
    if not grown_set:
        return "APFS Data volume UUID check failed: no APSB volume UUIDs found in grown seed."
    base_set = {u.strip().upper() for u in base_uuids if u.strip()}
    if base_set and not base_set.issubset(grown_set):
        return (
            f"APFS Data volume UUID preservation failed: base seed UUIDs {sorted(base_set)} "
            f"not preserved in grown seed {sorted(grown_set)}"
        )
    return None


def min_unixnu_bytes(logical_bytes: int) -> int:
    """Exact p16 unixnu strict floor matching dualboot-architecture.md & preflight_check.py."""
    pages = logical_bytes // PAGE
    bitmap_blocks = (pages + 8 * PAGE - 1) // (8 * PAGE)
    return (20 << 30) + (1 + bitmap_blocks + pages) * PAGE + (1 << 30)


def dbr_regions(blob: bytes) -> tuple[int, list[tuple[int, memoryview]]]:
    """Parse and validate a DBRDISK1 sparse packed disk image."""
    if len(blob) < 32 or len(blob) > MAX_INPUT:
        raise ValueError("Packed DBRDISK1 input size out of bounds.")
    magic, version, page, logical, count = struct.unpack_from("<8sIIQQ", blob)
    if (
        magic != b"DBRDISK1"
        or version != 1
        or page != PAGE
        or not (0 < logical <= MAX_LOGICAL)
        or (logical % PAGE) != 0
        or count > 65536
        or count > (len(blob) - 32) // 16
    ):
        raise ValueError("Invalid DBRDISK1 packed RAM disk header.")
    cursor = 32 + 16 * count
    end = 0
    result: list[tuple[int, memoryview]] = []
    for _ in range(count):
        offset, length = struct.unpack_from("<QQ", blob, 32 + 16 * len(result))
        if (
            not length
            or ((offset | length) % PAGE) != 0
            or offset < end
            or offset > logical
            or length > logical - offset
            or length > len(blob) - cursor
        ):
            raise ValueError("Invalid DBRDISK1 extent table entry.")
        result.append((offset, memoryview(blob)[cursor:cursor + length]))
        end = offset + length
        cursor += length
    if cursor != len(blob):
        raise ValueError("Trailing bytes after DBRDISK1 extent payload.")
    return logical, result


def seed_identity(logical: int, extents: list[tuple[int, memoryview]]) -> str:
    """Compute canonical SHNGSEED2 SHA-256 identity hash over nonzero 4 KiB pages."""
    digest = hashlib.sha256()
    digest.update(b"SHNGSEED2" + struct.pack("<Q", logical))
    for offset, data in extents:
        for at in range(0, len(data), PAGE):
            page = bytes(data[at:at + PAGE])
            if any(page):
                digest.update(struct.pack("<Q", (offset + at) // PAGE) + page)
    return digest.hexdigest()


def extract_apfs_metadata(extents: list[tuple[int, memoryview]]) -> dict[str, Any]:
    """Extract APFS NXSB container UUID and APSB volume UUIDs from DBRDISK1 extents."""
    container_uuid: str | None = None
    volume_uuids: set[str] = set()
    for offset, data in extents:
        for at in range(0, len(data), PAGE):
            blk = bytes(data[at:at + PAGE])
            if offset + at == 0 and blk[32:36] == b"NXSB":
                container_uuid = str(uuid.UUID(bytes=blk[72:88])).upper()
            if blk[32:36] == b"APSB":
                volume_uuids.add(str(uuid.UUID(bytes=blk[240:256])).upper())
    return {
        "container_uuid": container_uuid,
        "volume_uuids": sorted(volume_uuids),
    }


def _read_dbr_blob(base_path: Path, scratch_dir: Path) -> bytes:
    head = base_path.read_bytes()[:4]
    if base_path.suffix == ".zst" or head == b"\x28\xb5\x2f\xfd":
        if not shutil.which("zstd"):
            raise RuntimeError("`zstd` is required to decompress .dbr.zst base seeds.")
        decompressed = scratch_dir / "base.dbr"
        res = subprocess.run(["zstd", "-d", "-f", "-q", str(base_path), "-o", str(decompressed)], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"zstd decompression failed: {res.stderr.strip()}")
        return decompressed.read_bytes()
    return base_path.read_bytes()


def data_ranges(stream: Any, logical: int):
    fd = stream.fileno()
    pos = 0
    while pos < logical:
        try:
            start = os.lseek(fd, pos, os.SEEK_DATA)
        except OSError:
            return
        end = min(os.lseek(fd, start, os.SEEK_HOLE), logical)
        yield start, end
        pos = end


def dbr_pack(source: Path, destination: Path) -> dict[str, Any]:
    """Pack a raw sparse APFS image into DBRDISK1 format."""
    logical = source.stat().st_size
    if not (0 < logical <= MAX_LOGICAL) or (logical % PAGE) != 0:
        raise ValueError("Raw input must be 4 KiB aligned and at most 1 TiB.")
    extents: list[tuple[int, bytearray]] = []
    total = 32
    large = logical > PLAIN_HASH_LIMIT
    with source.open("rb") as stream:
        def chunk_bases():
            for start, end in data_ranges(stream, logical):
                first = (start // len(ZERO)) * len(ZERO)
                for chunk_start in range(first, end, len(ZERO)):
                    yield chunk_start

        bases = chunk_bases() if large else range(0, logical, len(ZERO))
        last = -1
        for base in bases:
            if base <= last:
                continue
            last = base
            stream.seek(base)
            chunk = stream.read(min(len(ZERO), logical - base))
            if len(chunk) != min(len(ZERO), logical - base):
                raise ValueError("Raw input changed during packing.")
            for at in range(0, len(chunk), PAGE):
                page = chunk[at:at + PAGE]
                if not any(page):
                    continue
                offset = base + at
                if extents and extents[-1][0] + len(extents[-1][1]) == offset:
                    extents[-1][1].extend(page)
                else:
                    extents.append((offset, bytearray(page)))
                    total += 16
                total += PAGE
                if total > MAX_INPUT or len(extents) > 65536:
                    raise ValueError("Nonzero input exceeds DBRDISK1 packed format bound.")

    with destination.open("xb") as out:
        out.write(struct.pack("<8sIIQQ", b"DBRDISK1", 1, PAGE, logical, len(extents)))
        for offset, data in extents:
            out.write(struct.pack("<QQ", offset, len(data)))
        for _, data in extents:
            out.write(data)

    blob = destination.read_bytes()
    out_logical, out_extents = dbr_regions(blob)
    if out_logical != logical:
        raise ValueError("Packed logical size mismatch.")
    apfs = extract_apfs_metadata(out_extents)
    return {
        "bytes": out_logical,
        "sha256": seed_identity(out_logical, out_extents) if large else hashlib.sha256(blob).hexdigest(),
        "encoded_bytes": len(blob),
        "encoded_sha256": hashlib.sha256(blob).hexdigest(),
        "container_uuid": apfs["container_uuid"],
        "volume_uuids": apfs["volume_uuids"],
        "packed": True,
    }


def sku_recommendation(gib: int) -> str:
    if gib in RECOMMENDED_SEEDS_256G:
        return "256GB (also fits 512GB)"
    if gib in RECOMMENDED_SEEDS_512G:
        return "512GB"
    return "256GB" if gib <= 150 else "512GB"


def _run_tool(*args: str) -> str:
    res = subprocess.run(args, check=True, capture_output=True, text=True)
    return res.stdout


def _attached_devices(attached: dict[str, Any]) -> tuple[str, str | None]:
    container_hint = "EF57347C-0000-11AA-AA11-00306543ECAC"
    physical, containers = set(), set()
    for entry in attached.get("system-entities", []):
        dev = entry.get("dev-entry", "")
        if not re.fullmatch(r"/dev/disk\d+", dev):
            continue
        if entry.get("content-hint", "").upper() == container_hint:
            containers.add(dev[len("/dev/"):])
        else:
            physical.add(dev[len("/dev/"):])
    if len(physical) != 1 or len(containers) > 1:
        raise RuntimeError(f"Unexpected raw image attachment: physical={sorted(physical)}, containers={sorted(containers)}")
    return physical.pop(), next(iter(containers), None)


def _wait_for_container(store: str, expected_uuid: str, timeout: float = 30.0, reference: str | None = None) -> str:
    deadline = time.monotonic() + timeout
    while True:
        try:
            listing = plistlib.loads(
                subprocess.check_output(
                    ["diskutil", "apfs", "list", "-plist", reference or store],
                    timeout=min(10, max(0.1, deadline - time.monotonic())),
                )
            )
            containers = listing.get("Containers", [])
            matches = [
                e for e in containers
                if any(p.get("DeviceIdentifier") == store for p in e.get("PhysicalStores", []))
            ]
            if len(matches) > 1:
                raise RuntimeError(f"Multiple APFS containers claim physical store {store}")
            if matches:
                entry = matches[0]
                if entry.get("APFSContainerUUID", "").lower() != expected_uuid.lower():
                    raise ValueError(
                        f"APFS UUID mismatch on {store}: expected {expected_uuid}, found {entry.get('APFSContainerUUID')}"
                    )
                return str(entry["ContainerReference"])
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Timed out waiting for APFS container on {store} ({expected_uuid})")
        time.sleep(min(0.5, remaining))


def inspect_seed(base_path: Path, dry_run: bool = False) -> tuple[int, dict[str, Any]]:
    if not base_path.is_file():
        return EXIT_USAGE, {"ok": False, "error": f"Base seed not found: {base_path}"}
    try:
        with tempfile.TemporaryDirectory(prefix=".opd-seed-insp-") as td:
            blob = _read_dbr_blob(base_path, Path(td))
        logical, extents = dbr_regions(blob)
        apfs = extract_apfs_metadata(extents)
        min_b = min_unixnu_bytes(logical)
        logical_gib = logical // GIB
        large = logical > PLAIN_HASH_LIMIT
        return EXIT_OK, {
            "ok": True,
            "mode": "inspect",
            "dry_run": dry_run,
            "base": str(base_path),
            "logical_bytes": logical,
            "logical_gib": logical_gib,
            "extent_count": len(extents),
            "encoded_bytes": len(blob),
            "encoded_sha256": hashlib.sha256(blob).hexdigest(),
            "seed_sha256": seed_identity(logical, extents) if large else hashlib.sha256(blob).hexdigest(),
            "container_uuid": apfs["container_uuid"],
            "volume_uuids": apfs["volume_uuids"],
            "min_unixnu_bytes": min_b,
            "min_unixnu_gib": round(min_b / GIB, 4),
            "recommended_p16_gib": logical_gib + 22,
            "sku_fit": sku_recommendation(logical_gib),
        }
    except ValueError as exc:
        return EXIT_INTEGRITY, {"ok": False, "error": str(exc)}
    except (RuntimeError, OSError) as exc:
        return EXIT_RUNTIME, {"ok": False, "error": str(exc)}


def grow_seed(
    base_path: Path,
    output_path: Path,
    gib: int,
    expected_uuid: str = DEFAULT_VOLUME_UUID,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    if str(output_path).startswith("/dev/"):
        return EXIT_SAFETY, {"ok": False, "error": f"REFUSED: Output path must not target /dev/: {output_path}"}
    if not (3 <= gib <= MAX_GIB):
        return EXIT_USAGE, {"ok": False, "error": f"--gib {gib} outside allowed range 3..{MAX_GIB}"}
    if not base_path.is_file():
        return EXIT_USAGE, {"ok": False, "error": f"Base seed not found: {base_path}"}
    if output_path.exists():
        return EXIT_SAFETY, {"ok": False, "error": f"REFUSED: Output file already exists: {output_path}"}

    try:
        with tempfile.TemporaryDirectory(prefix=".opd-seed-pre-") as td:
            blob = _read_dbr_blob(base_path, Path(td))
        logical, extents = dbr_regions(blob)
        apfs = extract_apfs_metadata(extents)
    except ValueError as exc:
        return EXIT_INTEGRITY, {"ok": False, "error": str(exc)}
    except (RuntimeError, OSError) as exc:
        return EXIT_RUNTIME, {"ok": False, "error": str(exc)}

    target = gib * GIB
    if target <= logical:
        return EXIT_SAFETY, {
            "ok": False,
            "error": (
                f"REFUSED: Base seed is already {logical // GIB} GiB; target --gib {gib} must be strictly larger. "
                "Always start from a 2 GiB base seed (data-ram2g.dbr), never shrink a 306 GiB seed."
            ),
        }
    if not apfs["container_uuid"]:
        return EXIT_INTEGRITY, {"ok": False, "error": "Input seed does not start with a valid APFS container (NXSB)."}

    min_b = min_unixnu_bytes(target)
    if dry_run:
        return EXIT_OK, {
            "ok": True,
            "mode": "grow",
            "dry_run": True,
            "base": str(base_path),
            "output": str(output_path),
            "base_gib": logical // GIB,
            "target_gib": gib,
            "container_uuid": apfs["container_uuid"],
            "volume_uuids": apfs["volume_uuids"],
            "min_unixnu_bytes": min_b,
            "min_unixnu_gib": round(min_b / GIB, 4),
            "recommended_p16_gib": gib + 22,
            "sku_fit": sku_recommendation(gib),
            "host_platform": platform.system(),
            "live_grow_supported": platform.system() == "Darwin",
        }

    if platform.system() != "Darwin":
        return EXIT_SAFETY, {
            "ok": False,
            "error": (
                "REFUSED: Live APFS container growing requires macOS (`hdiutil` + `diskutil apfs resizeContainer`). "
                "Use `--mode inspect` or `--dry-run` on non-macOS hosts."
            ),
        }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="opd-seed-grow-", dir=str(output_path.parent)) as scratch:
            raw = Path(scratch) / "seed.raw"
            with raw.open("wb") as fh:
                fh.truncate(target)
                for offset, data in extents:
                    fh.seek(offset)
                    fh.write(data)

            attached = plistlib.loads(
                _run_tool(
                    "hdiutil", "attach",
                    "-imagekey", "diskimage-class=CRawDiskImage",
                    "-nomount", "-nobrowse", "-plist",
                    str(raw),
                ).encode()
            )
            store, reference = _attached_devices(attached)
            try:
                container = _wait_for_container(store, apfs["container_uuid"], reference=reference)
                _run_tool("diskutil", "apfs", "resizeContainer", container, "0")
            finally:
                subprocess.run(["hdiutil", "detach", store, "-force"], capture_output=True)

            with raw.open("rb") as fh:
                header = fh.read(PAGE)
            if header[32:36] != b"NXSB":
                return EXIT_INTEGRITY, {"ok": False, "error": "Grown image lost APFS container header (NXSB)."}
            grown_uuid = str(uuid.UUID(bytes=header[72:88])).upper()
            if grown_uuid != apfs["container_uuid"]:
                return EXIT_INTEGRITY, {"ok": False, "error": "Grown image APFS container UUID changed unexpectedly."}
            block_size = int.from_bytes(header[36:40], "little")
            blocks = int.from_bytes(header[40:48], "little")
            if block_size != PAGE or blocks * block_size > target or blocks * block_size < target - 64 * MIB:
                return EXIT_INTEGRITY, {
                    "ok": False,
                    "error": f"Grown container size {blocks * block_size} B outside expected ~{target} B.",
                }

            meta = dbr_pack(raw, output_path)
            uuid_err = verify_grown_volume_uuids(
                base_uuids=apfs["volume_uuids"],
                grown_uuids=meta["volume_uuids"],
                expected_uuid=expected_uuid,
            )
            if uuid_err is not None:
                output_path.unlink(missing_ok=True)
                return EXIT_INTEGRITY, {"ok": False, "error": uuid_err}

        return EXIT_OK, {
            "ok": True,
            "mode": "grow",
            "dry_run": False,
            "base": str(base_path),
            "output": str(output_path),
            "gib": gib,
            "container_bytes": blocks * block_size,
            "min_unixnu_bytes": min_b,
            "min_unixnu_gib": round(min_b / GIB, 4),
            "recommended_p16_gib": gib + 22,
            "sku_fit": sku_recommendation(gib),
            **meta,
        }
    except ValueError as exc:
        output_path.unlink(missing_ok=True)
        return EXIT_INTEGRITY, {"ok": False, "error": str(exc)}
    except (RuntimeError, subprocess.CalledProcessError, OSError) as exc:
        output_path.unlink(missing_ok=True)
        return EXIT_RUNTIME, {"ok": False, "error": str(exc)}


def format_human(report: dict[str, Any]) -> str:
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Seed operation failed')}"
    if report.get("mode") == "inspect":
        return (
            f"OK: DBRDISK1 seed {report['base']}\n"
            f"  Logical size       : {report['logical_gib']} GiB ({report['logical_bytes']:,} B, {report['extent_count']} extents)\n"
            f"  Encoded size       : {report['encoded_bytes']:,} B (sha256={report['encoded_sha256'][:16]}...)\n"
            f"  APFS container UUID: {report['container_uuid']}\n"
            f"  APFS volume UUIDs  : {', '.join(report['volume_uuids']) or '(none)'}\n"
            f"  Strict p16 floor   : {report['min_unixnu_gib']} GiB (recommended p16: {report['recommended_p16_gib']} GiB; SKU: {report['sku_fit']})"
        )
    if report.get("dry_run"):
        return (
            f"DRY-RUN: Grow {report['base']} ({report['base_gib']} GiB) -> {report['output']} ({report['target_gib']} GiB)\n"
            f"  Strict p16 floor   : {report['min_unixnu_gib']} GiB (recommended p16: {report['recommended_p16_gib']} GiB; SKU: {report['sku_fit']})"
        )
    return (
        f"OK: Grew DBRDISK1 seed -> {report['output']} ({report['gib']} GiB, encoded={report['encoded_bytes']:,} B, "
        f"min p16={report['min_unixnu_gib']} GiB, recommended p16={report['recommended_p16_gib']} GiB)."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Inspect or grow a DBRDISK1 blank SHNGDATA sparse seed (64/96/128 GiB for 256GB; 306 GiB for 512GB)."
    )
    p.add_argument("--mode", choices=("inspect", "grow"), default="inspect", help="inspect (cross-platform) or grow (macOS APFS resize).")
    p.add_argument("--base", required=True, type=Path, help="Input .dbr or .dbr.zst seed path.")
    p.add_argument("--out", type=Path, default=None, help="Output .dbr path (required for --mode grow).")
    p.add_argument("--gib", type=int, default=None, help="Target GiB size for --mode grow (e.g. 64, 96, 128, 306).")
    p.add_argument(
        "--expected-uuid",
        default=DEFAULT_VOLUME_UUID,
        help="Optional explicit APFS Data volume UUID to enforce (default: '' auto-preserves base seed APSB UUIDs).",
    )
    p.add_argument("--dry-run", action="store_true", help="Validate seed & capacity plan without writing or resizing.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.mode == "inspect":
        code, report = inspect_seed(args.base, dry_run=args.dry_run)
    else:
        if args.out is None or args.gib is None:
            err = {"ok": False, "error": "--out and --gib are required for --mode grow."}
            print(json.dumps(err, indent=2) if args.as_json else f"ERROR: {err['error']}", file=sys.stderr)
            return EXIT_USAGE
        code, report = grow_seed(
            base_path=args.base,
            output_path=args.out,
            gib=args.gib,
            expected_uuid=args.expected_uuid,
            dry_run=args.dry_run,
        )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
