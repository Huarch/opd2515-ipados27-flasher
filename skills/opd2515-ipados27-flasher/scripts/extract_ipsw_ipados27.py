#!/usr/bin/env python3
"""Host-side Apple iPadOS 27 IPSW inspector & deterministic SHNGROOT v2 builder.

Zero Apple assets are bundled. Users supply their own locally downloaded official
Apple IPSW and locally decrypted raw APFS images + VROOT01 manifest headers.

Modes:
  1. inspect-ipsw   : Parses BuildManifest.plist inside a local .ipsw ZIP, validates
                      ProductBuildVersion (default 24A446, overridable), lists/extracts
                      kernelcache, DeviceTree, TrustCache, and rootfs .dmg/.aea members,
                      and emits clear .aea decryption guidance when encrypted.
  2. build-shngroot : Mirrors build_shngroot_ipados27.py byte-for-byte — verifies
                      VROOT01 manifest headers (OS + SystemOS), validates raw APFS image
                      and 4 KiB block .vroot table SHA-256 digests, and assembles a
                      deterministic SHNGROOT v2 image for p16 unixnu.

Safety guarantee:
  100% host-side file I/O. HARD-REFUSES writing directly to /dev/* block devices.

Exit codes:
  0: Success (or dry-run passed).
  1: Runtime / I/O failure.
  2: Invalid CLI arguments or missing local input files.
  3: Safety-gate refusal (build mismatch, unsafe path, /dev/ output target).
  4: Cryptographic integrity mismatch (VROOT01 image/table SHA-256 mismatch).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import struct
import sys
import zipfile
from pathlib import Path
from typing import Any

EXIT_OK = 0
EXIT_RUNTIME = 1
EXIT_USAGE = 2
EXIT_SAFETY = 3
EXIT_INTEGRITY = 4

MIB = 1 << 20
BLOCK_4K = 4096
CHUNK = 8 * MIB
DEFAULT_BUILD = "24A446"

VROOT_MAGIC = b"VROOT01\x00"
SHNGROOT_MAGIC = b"SHNGROOT"
SHNGROOT_VERSION = 2

MANIFEST_COMPONENT_MAP = {
    "KernelCache": "kernelcache",
    "DeviceTree": "devicetree",
    "StaticTrustCache": "trustcache",
    "LoadableTrustCache": "trustcache",
    "OS": "os_rootfs",
    "Cryptex1,SystemOS": "systemos_cryptex",
    "SystemOS": "systemos_cryptex",
    "Cryptex1,AppOS": "appos_cryptex",
}


def align_up(v: int, a: int) -> int:
    return ((v + a - 1) // a) * a


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_vr_header(hdr_path: Path) -> dict[str, Any]:
    """Parse and validate a VROOT01 manifest header (exact mirror of build_shngroot_ipados27.py)."""
    hdr = hdr_path.read_bytes()
    if len(hdr) < 160 or hdr[:8] != VROOT_MAGIC:
        raise ValueError(f"Invalid VROOT01 header: {hdr_path}")
    ver, hdr_bytes, blk_size, _flags, img_bytes, blk_count = struct.unpack_from("<IIIIQQ", hdr, 8)
    if ver != 1 or blk_size != BLOCK_4K or blk_count * BLOCK_4K != img_bytes:
        raise ValueError(
            f"Unsupported VROOT01 geometry in {hdr_path}: ver={ver}, blk_size={blk_size}, "
            f"blk_count={blk_count}, img_bytes={img_bytes}"
        )
    return {
        "header_bytes": hdr_bytes,
        "image_bytes": img_bytes,
        "blocks": blk_count,
        "image_sha256": hdr[56:88].hex(),
        "table_sha256": hdr[88:120].hex(),
    }


def _safe_zip_member(name: str) -> Path:
    if name.startswith("/") or name.startswith("\\"):
        raise PermissionError(f"Unsafe absolute ZIP member path: {name!r}")
    rel = Path(name)
    if ".." in rel.parts:
        raise PermissionError(f"ZIP path traversal blocked: {name!r}")
    return rel


def inspect_ipsw(
    ipsw_path: Path,
    expected_build: str | None = DEFAULT_BUILD,
    out_dir: Path | None = None,
    extract: bool = False,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    if not ipsw_path.is_file():
        return EXIT_USAGE, {"ok": False, "error": f"IPSW file not found: {ipsw_path}"}
    if extract and out_dir is None:
        return EXIT_USAGE, {"ok": False, "error": "--out <dir> is required when --extract is set."}
    if out_dir is not None and str(out_dir).startswith("/dev/"):
        return EXIT_SAFETY, {"ok": False, "error": f"REFUSED: Output path must not target /dev/: {out_dir}"}

    report: dict[str, Any] = {
        "ok": False,
        "mode": "inspect-ipsw",
        "dry_run": dry_run,
        "ipsw": str(ipsw_path),
        "components": {},
        "needs_aea_decryption": [],
        "decryption_hints": [],
        "extracted": {},
    }

    try:
        with zipfile.ZipFile(ipsw_path, "r") as zf:
            names = set(zf.namelist())
            if "BuildManifest.plist" not in names:
                report["error"] = "Invalid IPSW archive: missing BuildManifest.plist."
                return EXIT_INTEGRITY, report
            manifest = plistlib.loads(zf.read("BuildManifest.plist"))
            product_version = str(manifest.get("ProductVersion", ""))
            build_version = str(manifest.get("ProductBuildVersion", ""))
            product_types = list(manifest.get("SupportedProductTypes", []))

            report["product_version"] = product_version
            report["product_build_version"] = build_version
            report["supported_product_types"] = product_types

            if expected_build and build_version != expected_build:
                report["error"] = (
                    f"REFUSED: IPSW ProductBuildVersion={build_version!r} != expected {expected_build!r}. "
                    "Pass --expected-build <BUILD> (or '' to allow any) if targeting a different build."
                )
                return EXIT_SAFETY, report

            seen_members: dict[str, str] = {}
            for identity in manifest.get("BuildIdentities", []):
                m = identity.get("Manifest", {})
                if not isinstance(m, dict):
                    continue
                for comp_key, bucket in MANIFEST_COMPONENT_MAP.items():
                    comp = m.get(comp_key)
                    if not isinstance(comp, dict):
                        continue
                    info = comp.get("Info", {})
                    path_str = info.get("Path") if isinstance(info, dict) else None
                    if not path_str or path_str not in names:
                        continue
                    _safe_zip_member(path_str)
                    if path_str in seen_members:
                        continue
                    seen_members[path_str] = bucket
                    zi = zf.getinfo(path_str)
                    is_aea = path_str.lower().endswith(".aea")
                    report["components"].setdefault(bucket, []).append({
                        "component": comp_key,
                        "zip_path": path_str,
                        "bytes": zi.file_size,
                        "encrypted_aea": is_aea,
                    })
                    if is_aea:
                        report["needs_aea_decryption"].append(path_str)

            if report["needs_aea_decryption"]:
                report["decryption_hints"] = [
                    "Encrypted Apple Archive (.aea) rootfs/Cryptex files detected.",
                    "macOS: decrypt locally using Apple's `/usr/bin/aea` (or `ipsw fw aea` / UniXNU IPSW tool).",
                    "Linux/Windows: decrypt locally using `blacktop/ipsw` (`ipsw fw aea <file>.dmg.aea`).",
                    "Then run: extract_ipsw_ipados27.py --mode build-shngroot --decrypted-dir <dir> --vroot-dir <dir> --out shngroot-24A446.img",
                ]

            if extract and out_dir is not None and not dry_run:
                out_dir.mkdir(parents=True, exist_ok=True)
                to_extract = ["BuildManifest.plist", *sorted(seen_members.keys())]
                sums_lines: list[str] = []
                for member_name in to_extract:
                    rel = _safe_zip_member(member_name)
                    dest = (out_dir / rel).resolve()
                    if out_dir.resolve() not in dest.parents and dest != out_dir.resolve():
                        raise PermissionError(f"ZIP member escapes out_dir: {member_name!r}")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member_name, "r") as src, dest.open("wb") as dst:
                        h = hashlib.sha256()
                        while True:
                            chunk = src.read(CHUNK)
                            if not chunk:
                                break
                            dst.write(chunk)
                            h.update(chunk)
                    digest = h.hexdigest()
                    rel_posix = rel.as_posix()
                    report["extracted"][rel_posix] = {"bytes": dest.stat().st_size, "sha256": digest}
                    sums_lines.append(f"{digest}  {rel_posix}")
                (out_dir / "SHA256SUMS.txt").write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
            elif extract and dry_run:
                report["planned_extract_members"] = ["BuildManifest.plist", *sorted(seen_members.keys())]

        report["ok"] = True
        return EXIT_OK, report
    except PermissionError as exc:
        report["error"] = f"REFUSED: {exc}"
        return EXIT_SAFETY, report
    except (zipfile.BadZipFile, plistlib.InvalidFileException, OSError) as exc:
        report["error"] = f"Failed reading IPSW: {exc}"
        return EXIT_RUNTIME, report


def _resolve_dmg_for_window(
    name: str,
    pin: dict[str, Any],
    decrypted_dir: Path,
    explicit: Path | None,
) -> Path | None:
    if explicit is not None:
        return explicit if explicit.is_file() else None
    preferred_names = [f"{name}.dmg"]
    if name == "OS":
        preferred_names.append("043-68950-668.dmg")
    elif name == "SystemOS":
        preferred_names.append("043-69086-713.dmg")
    for fn in preferred_names:
        cand = decrypted_dir / fn
        if cand.is_file() and cand.stat().st_size == pin["image_bytes"]:
            return cand
    # Fallback: match any .dmg in decrypted_dir by exact byte size
    size_matches = [p for p in sorted(decrypted_dir.glob("*.dmg")) if p.is_file() and p.stat().st_size == pin["image_bytes"]]
    if len(size_matches) == 1:
        return size_matches[0]
    for cand in size_matches:
        if sha256_file(cand) == pin["image_sha256"]:
            return cand
    return None


def build_shngroot(
    decrypted_dir: Path,
    vroot_dir: Path,
    out_img: Path,
    expected_build: str = DEFAULT_BUILD,
    os_dmg: Path | None = None,
    systemos_dmg: Path | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    if str(out_img).startswith("/dev/"):
        return EXIT_SAFETY, {
            "ok": False,
            "error": f"REFUSED: Output path targets a device node ({out_img}). Write to a host file first.",
        }
    if not decrypted_dir.is_dir():
        return EXIT_USAGE, {"ok": False, "error": f"Decrypted DMG directory not found: {decrypted_dir}"}
    if not vroot_dir.is_dir():
        return EXIT_USAGE, {"ok": False, "error": f"VerifiedRoot header directory not found: {vroot_dir}"}

    report: dict[str, Any] = {
        "ok": False,
        "mode": "build-shngroot",
        "dry_run": dry_run,
        "build": expected_build,
        "out_img": str(out_img),
    }

    specs: list[tuple[str, Path, dict[str, Any]]] = []
    for name, explicit in (("OS", os_dmg), ("SystemOS", systemos_dmg)):
        hdr_path = vroot_dir / name / "manifest.header.bin"
        if not hdr_path.is_file():
            report["error"] = f"Missing VROOT01 manifest header: {hdr_path}"
            return EXIT_USAGE, report
        try:
            pin = parse_vr_header(hdr_path)
        except ValueError as exc:
            report["error"] = str(exc)
            return EXIT_INTEGRITY, report

        dmg_path = _resolve_dmg_for_window(name, pin, decrypted_dir, explicit)
        if dmg_path is None:
            report["error"] = (
                f"Could not find decrypted {name} raw APFS image ({pin['image_bytes']} B) in {decrypted_dir}."
            )
            return EXIT_USAGE, report
        actual_size = dmg_path.stat().st_size
        if actual_size != pin["image_bytes"]:
            report["error"] = f"{name} size mismatch: {actual_size} B != VROOT01 header {pin['image_bytes']} B."
            return EXIT_INTEGRITY, report
        specs.append((name, dmg_path, pin))

    if dry_run:
        pos = MIB
        planned_windows = []
        for name, dmg_path, pin in specs:
            off = align_up(pos, MIB)
            planned_windows.append({
                "name": name,
                "source": str(dmg_path),
                "offset": off,
                "size": pin["image_bytes"],
                "blocks": pin["blocks"],
                "expected_image_sha256": pin["image_sha256"],
                "expected_table_sha256": pin["table_sha256"],
            })
            pos = off + pin["image_bytes"]
        for name, _, pin in specs:
            off = align_up(pos, MIB)
            pos = off + pin["blocks"] * 32
        report["ok"] = True
        report["planned_total_bytes"] = align_up(pos, MIB)
        report["planned_windows"] = planned_windows
        return EXIT_OK, report

    out_img.parent.mkdir(parents=True, exist_ok=True)
    partial = out_img.with_name(out_img.name + ".part")
    win_entries: list[tuple[str, int, int, bytes]] = []
    vroot_tables: list[tuple[str, bytes, bytes]] = []

    try:
        with partial.open("wb") as out:
            out.write(bytes(MIB))  # 1 MiB header reservation
            pos = MIB

            for name, dmg_path, pin in specs:
                off = align_up(pos, MIB)
                if off > pos:
                    out.write(bytes(off - pos))
                    pos = off
                img_h = hashlib.sha256()
                tbl_buf = bytearray(pin["blocks"] * 32)
                tbl_mv = memoryview(tbl_buf)
                blk_idx = 0
                written = 0
                with dmg_path.open("rb") as src:
                    while True:
                        chunk = src.read(CHUNK)
                        if not chunk:
                            break
                        if (len(chunk) % BLOCK_4K) != 0:
                            raise ValueError(f"{name} image is not 4 KiB block aligned.")
                        out.write(chunk)
                        img_h.update(chunk)
                        cmv = memoryview(chunk)
                        for i in range(0, len(chunk), BLOCK_4K):
                            tbl_mv[blk_idx * 32:(blk_idx + 1) * 32] = hashlib.sha256(cmv[i:i + BLOCK_4K]).digest()
                            blk_idx += 1
                        written += len(chunk)

                got_img = img_h.hexdigest()
                if written != pin["image_bytes"] or blk_idx != pin["blocks"] or got_img != pin["image_sha256"]:
                    report["error"] = (
                        f"{name} image SHA-256 mismatch: got {got_img}, expected {pin['image_sha256']}"
                    )
                    return EXIT_INTEGRITY, report

                tbl_bytes = bytes(tbl_buf)
                got_tbl = hashlib.sha256(tbl_bytes).hexdigest()
                if got_tbl != pin["table_sha256"]:
                    report["error"] = (
                        f"{name}.vroot table SHA-256 mismatch: got {got_tbl}, expected {pin['table_sha256']}"
                    )
                    return EXIT_INTEGRITY, report

                win_entries.append((name, off, written, img_h.digest()))
                vroot_tables.append((f"{name}.vroot", tbl_bytes, hashlib.sha256(tbl_bytes).digest()))
                pos += written

            obj_entries: list[tuple[str, int, int, bytes]] = []
            for tname, tbytes, tdig in vroot_tables:
                off = align_up(pos, MIB)
                if off > pos:
                    out.write(bytes(off - pos))
                    pos = off
                out.write(tbytes)
                obj_entries.append((tname, off, len(tbytes), tdig))
                pos += len(tbytes)

            total_bytes = align_up(pos, MIB)
            if total_bytes > pos:
                out.write(bytes(total_bytes - pos))

            header = bytearray(BLOCK_4K)
            header[0:8] = SHNGROOT_MAGIC
            rows = [(e, 512, 1) for e in win_entries] + [(e, 4096, 3) for e in obj_entries]
            struct.pack_into("<IIQ", header, 8, SHNGROOT_VERSION, len(rows), total_bytes)
            for idx, ((name, off, sz, dig), blk_sz, flags) in enumerate(rows):
                struct.pack_into(
                    "<32sQQII32s40s",
                    header,
                    24 + 128 * idx,
                    name.encode("ascii"),
                    off,
                    sz,
                    blk_sz,
                    flags,
                    dig,
                    bytes(40),
                )
            header[4064:4096] = hashlib.sha256(bytes(header[:4064])).digest()
            out.seek(0)
            out.write(header)

        os.replace(partial, out_img)
    except Exception as exc:
        partial.unlink(missing_ok=True)
        if isinstance(exc, ValueError):
            report["error"] = str(exc)
            return EXIT_INTEGRITY, report
        report["error"] = f"SHNGROOT build failed: {exc}"
        return EXIT_RUNTIME, report
    finally:
        partial.unlink(missing_ok=True)

    manifest_sha = hashlib.sha256(bytes(header)).hexdigest()
    meta_json = {
        "format": "SHNGROOT",
        "version": SHNGROOT_VERSION,
        "build": expected_build,
        "image_bytes": total_bytes,
        "manifest_sha256": manifest_sha,
        "windows": [{"name": n, "offset": o, "size": s, "sha256": d.hex()} for n, o, s, d in win_entries],
        "objects": [{"name": n, "offset": o, "size": s, "sha256": d.hex()} for n, o, s, d in obj_entries],
    }
    json_path = out_img.with_suffix(".json")
    json_path.write_text(json.dumps(meta_json, indent=2) + "\n", encoding="utf-8")

    report["ok"] = True
    report["json_manifest"] = str(json_path)
    report.update(meta_json)
    return EXIT_OK, report


def format_human(report: dict[str, Any]) -> str:
    if not report.get("ok"):
        return f"ERROR: {report.get('error', 'Operation failed')}"
    mode = report.get("mode")
    if mode == "inspect-ipsw":
        lines = [
            f"OK: IPSW {report['ipsw']} (iPadOS {report.get('product_version')} / Build {report.get('product_build_version')})"
        ]
        for bucket, items in sorted(report.get("components", {}).items()):
            for it in items:
                aea_tag = " [AEA ENCRYPTED]" if it["encrypted_aea"] else ""
                lines.append(f"  [{bucket:16s}] {it['zip_path']} ({it['bytes']:,} B){aea_tag}")
        for hint in report.get("decryption_hints", []):
            lines.append(f"  NOTE: {hint}")
        if report.get("extracted"):
            lines.append(f"  Extracted {len(report['extracted'])} files + SHA256SUMS.txt.")
        return "\n".join(lines)
    if report.get("dry_run"):
        lines = [f"=== SHNGROOT v2 Build Dry-Run (build={report['build']}) ==="]
        for w in report.get("planned_windows", []):
            lines.append(f"  {w['name']:8s} @ 0x{w['offset']:09x} ({w['size']:,} B, {w['blocks']:,} blks) <- {w['source']}")
        lines.append(f"  Planned total image size: {report['planned_total_bytes']:,} B")
        return "\n".join(lines)
    return (
        f"OK: Built deterministic SHNGROOT v2 -> {report['out_img']} "
        f"({report['image_bytes']:,} B, manifest_sha256={report['manifest_sha256']})"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Host-side iPadOS 27 IPSW inspector and deterministic SHNGROOT v2 builder (zero Apple assets bundled)."
    )
    p.add_argument("--mode", required=True, choices=("inspect-ipsw", "build-shngroot"), help="Operation mode.")
    p.add_argument("--ipsw", type=Path, default=None, help="Path to user-supplied local .ipsw (for inspect-ipsw).")
    p.add_argument("--extract", action="store_true", help="Extract manifest components from IPSW into --out.")
    p.add_argument("--decrypted-dir", type=Path, default=None, help="Dir with decrypted raw APFS OS/SystemOS .dmg images (for build-shngroot).")
    p.add_argument("--vroot-dir", type=Path, default=None, help="Dir containing OS/manifest.header.bin and SystemOS/manifest.header.bin.")
    p.add_argument("--os-dmg", type=Path, default=None, help="Optional explicit path to decrypted OS .dmg.")
    p.add_argument("--systemos-dmg", type=Path, default=None, help="Optional explicit path to decrypted SystemOS .dmg.")
    p.add_argument("--out", type=Path, default=None, help="Output directory (inspect-ipsw --extract) or output .img path (build-shngroot).")
    p.add_argument("--expected-build", default=DEFAULT_BUILD, help=f"Expected ProductBuildVersion (default: {DEFAULT_BUILD}; '' to allow any).")
    p.add_argument("--dry-run", action="store_true", help="Validate inputs and plan output without writing image/extracted files.")
    p.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.mode == "inspect-ipsw":
        if args.ipsw is None:
            err = {"ok": False, "error": "--ipsw <path.ipsw> is required for --mode inspect-ipsw."}
            print(json.dumps(err, indent=2) if args.as_json else f"ERROR: {err['error']}", file=sys.stderr)
            return EXIT_USAGE
        code, report = inspect_ipsw(
            ipsw_path=args.ipsw,
            expected_build=args.expected_build,
            out_dir=args.out,
            extract=args.extract,
            dry_run=args.dry_run,
        )
    else:
        if args.decrypted_dir is None or args.vroot_dir is None or args.out is None:
            err = {
                "ok": False,
                "error": "--decrypted-dir, --vroot-dir, and --out are required for --mode build-shngroot.",
            }
            print(json.dumps(err, indent=2) if args.as_json else f"ERROR: {err['error']}", file=sys.stderr)
            return EXIT_USAGE
        code, report = build_shngroot(
            decrypted_dir=args.decrypted_dir,
            vroot_dir=args.vroot_dir,
            out_img=args.out,
            expected_build=args.expected_build or DEFAULT_BUILD,
            os_dmg=args.os_dmg,
            systemos_dmg=args.systemos_dmg,
            dry_run=args.dry_run,
        )

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_human(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
