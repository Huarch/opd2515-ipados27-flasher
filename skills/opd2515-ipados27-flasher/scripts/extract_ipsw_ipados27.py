#!/usr/bin/env python3
r"""Host-side Apple iPadOS 27 IPSW inspector & deterministic cross-platform SHNGROOT v2 builder.

Zero Apple assets are bundled. Users supply their own locally downloaded official
Apple IPSW (or stream directly from Apple's official CDN via HTTP Range requests).

Modes:
  1. inspect-ipsw   : Parses BuildManifest.plist inside a local .ipsw ZIP, validates
                      ProductBuildVersion (default 24A446, overridable), lists/extracts
                      kernelcache, DeviceTree, TrustCache, and rootfs .dmg/.aea members,
                      and emits clear .aea decryption guidance when encrypted.
  2. build-shngroot : Mirrors build_shngroot_ipados27.py byte-for-byte — verifies
                      VROOT01 manifest headers (OS + SystemOS), validates raw APFS image
                      and 4 KiB block .vroot table SHA-256 digests, and assembles a
                      deterministic SHNGROOT v2 image for p16 unixnu.
  3. auto-shngroot  : Cross-platform (Windows / Linux / macOS) 1-command builder for the
                      14.672 GiB (15,753,805,824 B) iPadOS 27.0.1 (24A446) SHNGROOT v2
                      image. Streams ONLY the 2 required IPSW members (OS + Cryptex1,SystemOS)
                      from a local .ipsw or Apple's official HTTPS CDN via stdlib HTTP Range
                      requests, decrypts .aea via `/usr/bin/aea` (macOS) or `blacktop/ipsw`
                      (`ipsw fw aea` on Windows/Linux/macOS), verifies every pinned 24A446
                      image & 4 KiB .vroot hash-table SHA-256 (plus optional VROOT01/VROOTB01
                      headers), and writes `shngroot-opd2515-24A446.img` + `.json`.

Safety guarantee:
  100% host-side file I/O. HARD-REFUSES writing directly to /dev/* or Windows \\.\*
  physical block devices.

Exit codes:
  0: Success (or dry-run / check-only passed).
  1: Runtime / I/O / network / external tool failure.
  2: Invalid CLI arguments or missing local input files.
  3: Safety-gate refusal (build mismatch, unsafe path, device-node output target).
  4: Cryptographic integrity mismatch (SHA-256 / VROOT01 / VROOTB01 mismatch).
"""
from __future__ import annotations

import argparse
import bz2
import concurrent.futures
import contextlib
import hashlib
import http.client
import io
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
import threading
import time
import urllib.error
import urllib.request
import zipfile
import zlib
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
VROOT_BUNDLE_MAGIC = b"VROOTB01"
SHNGROOT_MAGIC = b"SHNGROOT"
SHNGROOT_VERSION = 2

DEFAULT_24A446_IPSW_URL = (
    "https://updates.cdn-apple.com/2026FallFCS/"
    "6074e110-d48d-40c2-b0e8-b611520941a3/"
    "iPad17,1,iPad17,2,iPad17,3,iPad17,4_27.0.1_24A446_Restore.ipsw"
)

TARGET_24A446_PROFILE: dict[str, Any] = {
    "product": "iPad17,3",
    "version": "27.0.1",
    "build": "24A446",
    "device_class": "j820ap",
    "chip_id": 0x8142,
    "board_id": 12,
}

# Exact deterministic iPadOS 27.0.1 (24A446 / J820AP) SHNGROOT v2 pins verified
# against official Apple IPSW + VerifiedRoot C verifier.
PINNED_24A446_WINDOWS: list[dict[str, Any]] = [
    {
        "name": "OS",
        "component": "OS",
        "volume_uuid": "2F8E6EED-68D5-4261-B8A3-12571BAA2DD4",
        "image_bytes": 9613344768,
        "blocks": 2347008,
        "image_sha256": "8a12cdad43f8f0d33dadcf01a800a560222baf40c05f71374c460ba57ba3a739",
        "table_sha256": "bceb017ee61bccb1367a19e8fd0cb378c77aa7db93c7aa56450b99a6de1e776f",
    },
    {
        "name": "SystemOS",
        "component": "Cryptex1,SystemOS",
        "volume_uuid": "F914C62A-AD00-47C6-8281-5746291C339A",
        "image_bytes": 6016729088,
        "blocks": 1468928,
        "image_sha256": "d5b4873d35c85f96eaafaa31c59602b485afe33b5067eff1af67ba31204cdb4a",
        "table_sha256": "eccdb04b06e2eac64ce279d0326356c068b41c6f700b59df27ed70baa3183156",
    },
]
PINNED_24A446_TOTAL_BYTES = 15753805824
PINNED_24A446_MANIFEST_SHA256 = "ebf57107c50274b8e05ce0c39a15901329e54e76d9ea351a4d637c3bd1639b07"

IPSW_INSTALL_HINT = (
    "Install `ipsw` (https://github.com/blacktop/ipsw/releases): "
    "Windows: `winget install blacktop.ipsw` or `scoop install ipsw` (or download Windows x86_64/arm64 zip from GitHub Releases); "
    "Linux: download tarball/deb/rpm from GitHub Releases; "
    "macOS: `brew install blacktop/tap/ipsw`"
)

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

_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class ShngrootBuildError(RuntimeError):
    def __init__(self, message: str, exit_code: int = EXIT_RUNTIME) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def align_up(v: int, a: int) -> int:
    return ((v + a - 1) // a) * a


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_forbidden_device_path(target: Path | str) -> bool:
    raw = str(target).strip()
    norm = raw.replace("\\", "/")
    if norm == "/dev" or norm.startswith("/dev/"):
        return True
    if raw.startswith(("\\\\.\\", "\\\\?\\", "//./", "//?/")):
        return True
    if "physicaldrive" in norm.lower() or "harddiskvolume" in norm.lower():
        if norm.startswith("//") or raw.startswith("\\\\"):
            return True
    leaf = Path(norm).name.split(".", 1)[0].upper()
    if leaf in _WIN_RESERVED_NAMES:
        return True
    return False


def _log_progress(msg: str, quiet: bool = False) -> None:
    if not quiet:
        print(f"[shngroot] {msg}", file=sys.stderr, flush=True)


def parse_vr_header_bytes(hdr: bytes, label: str = "<memory>") -> dict[str, Any]:
    """Parse and validate a raw VROOT01 manifest header buffer."""
    if len(hdr) < 160 or hdr[:8] != VROOT_MAGIC:
        raise ValueError(f"Invalid VROOT01 header: {label}")
    ver, hdr_bytes, blk_size, _flags, img_bytes, blk_count = struct.unpack_from("<IIIIQQ", hdr, 8)
    if ver != 1 or blk_size != BLOCK_4K or blk_count * BLOCK_4K != img_bytes:
        raise ValueError(
            f"Unsupported VROOT01 geometry in {label}: ver={ver}, blk_size={blk_size}, "
            f"blk_count={blk_count}, img_bytes={img_bytes}"
        )
    return {
        "header_bytes": hdr_bytes,
        "image_bytes": img_bytes,
        "blocks": blk_count,
        "image_sha256": hdr[56:88].hex(),
        "table_sha256": hdr[88:120].hex(),
    }


def parse_vr_header(hdr_path: Path) -> dict[str, Any]:
    """Parse and validate a VROOT01 manifest header (exact mirror of build_shngroot_ipados27.py)."""
    return parse_vr_header_bytes(hdr_path.read_bytes(), str(hdr_path))


def parse_vroot_bundle(bundle_path: Path) -> list[dict[str, Any]]:
    """Parse a VROOTB01 policy bundle (`kernel-stable.macho.vroot`) into VROOT01 header dicts."""
    blob = bundle_path.read_bytes()
    if len(blob) < 32 or blob[:8] != VROOT_BUNDLE_MAGIC:
        raise ValueError(f"Invalid VROOTB01 bundle magic: {bundle_path}")
    ver, count, total_bytes = struct.unpack_from("<QQQ", blob, 8)
    if ver != 1 or not (1 <= count <= 16) or total_bytes != len(blob) or len(blob) < 32 + 16 * count:
        raise ValueError(f"Invalid VROOTB01 bundle header in {bundle_path}: ver={ver}, count={count}, len={len(blob)}")
    headers: list[dict[str, Any]] = []
    for idx in range(count):
        off, length = struct.unpack_from("<QQ", blob, 32 + 16 * idx)
        if length < 160 or off + length > len(blob):
            raise ValueError(f"Truncated VROOT01 entry #{idx} in {bundle_path}")
        headers.append(parse_vr_header_bytes(blob[off:off + length], f"{bundle_path}[{idx}]"))
    return headers


def _safe_zip_member(name: str) -> Path:
    if name.startswith("/") or name.startswith("\\"):
        raise PermissionError(f"Unsafe absolute ZIP member path: {name!r}")
    if re.match(r"^[A-Za-z]:", name):
        raise PermissionError(f"Unsafe Windows drive path in ZIP member: {name!r}")
    rel = Path(name.replace("\\", "/"))
    if ".." in rel.parts:
        raise PermissionError(f"ZIP path traversal blocked: {name!r}")
    return rel


class RangeFile(io.RawIOBase):
    """Read-only seekable view of a remote IPSW using stdlib HTTP Range requests."""

    def __init__(self, url: str, block: int = CHUNK, retries: int = 5, quiet: bool = False):
        self.url = url
        self.block = block
        self.retries = retries
        self.quiet = quiet
        self.position = 0
        self.cache: dict[int, bytes] = {}
        self._prefetch: tuple[dict[int, concurrent.futures.Future[Any]], Any] | None = None
        self.size = self._request()
        self._request(0, 0)

    def _request(
        self,
        start: int | None = None,
        end: int | None = None,
        stop: threading.Event | None = None,
    ) -> Any:
        headers = {"Accept-Encoding": "identity", "User-Agent": "OPD2515-iPadOS27-SHNGROOT-Builder/1.0"}
        if start is not None and end is not None:
            headers["Range"] = f"bytes={start}-{end}"
        label = "HEAD" if start is None else f"bytes={start}-{end}"
        for attempt in range(self.retries):
            if stop is not None and stop.is_set():
                raise concurrent.futures.CancelledError()
            try:
                req = urllib.request.Request(
                    self.url,
                    headers=headers,
                    method="HEAD" if start is None else "GET",
                )
                with urllib.request.urlopen(req, timeout=120) as resp:
                    if start is None:
                        cl = int(resp.headers.get("Content-Length", "0"))
                        if resp.status != 200 or cl <= 0:
                            raise OSError(f"Unexpected HEAD status={resp.status} Content-Length={cl}")
                        return cl
                    assert end is not None
                    expected = end - start + 1
                    if resp.status != 206:
                        raise OSError(f"Expected HTTP 206 Partial Content, got {resp.status}")
                    buf = bytearray()
                    deadline = time.monotonic() + 180
                    while len(buf) < expected:
                        if stop is not None and stop.is_set():
                            raise concurrent.futures.CancelledError()
                        if time.monotonic() >= deadline:
                            raise TimeoutError("HTTP Range read timed out (>180s)")
                        part = resp.read(min(131072, expected - len(buf)))
                        if not part:
                            break
                        buf.extend(part)
                    if len(buf) != expected:
                        raise OSError(f"Short HTTP Range read: got {len(buf)} of {expected}")
                    return bytes(buf)
            except (OSError, http.client.HTTPException) as err:
                if isinstance(err, urllib.error.HTTPError):
                    code = err.code
                    err.close()
                    if code not in (408, 425, 429, 500, 502, 503, 504):
                        raise ShngrootBuildError(f"IPSW {label} failed: HTTP {code}", EXIT_RUNTIME) from err
                if attempt + 1 == self.retries:
                    raise ShngrootBuildError(
                        f"IPSW {label} failed after {self.retries} attempts: {err}",
                        EXIT_RUNTIME,
                    ) from err
                delay = min(16, 2 ** attempt)
                _log_progress(f"range retry {attempt + 2}/{self.retries} ({label}): {err} (sleep {delay}s)", self.quiet)
                if stop is None:
                    time.sleep(delay)
                elif stop.wait(delay):
                    raise concurrent.futures.CancelledError()
        raise ShngrootBuildError(f"IPSW {label} exhausted retries", EXIT_RUNTIME)

    @contextlib.contextmanager
    def prefetch(self, start: int, length: int, workers: int = 16):
        first = start // self.block
        end = (start + length + self.block - 1) // self.block
        workers = max(1, min(workers, end - first if length else 1))
        if workers <= 1:
            yield 1
            return
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ipsw")
        stop = threading.Event()
        pending: dict[int, concurrent.futures.Future[Any]] = {}
        next_idx = first

        def submit_up_to() -> None:
            nonlocal next_idx
            while next_idx < end and len(pending) < workers * 2:
                idx = next_idx
                next_idx += 1
                s = idx * self.block
                e = min(self.size, s + self.block) - 1
                pending[idx] = pool.submit(self._request, s, e, stop)

        submit_up_to()
        self._prefetch = (pending, submit_up_to)
        try:
            yield workers
        finally:
            stop.set()
            self._prefetch = None
            for fut in pending.values():
                fut.cancel()
            pool.shutdown(wait=True)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self.position + offset
        elif whence == io.SEEK_END:
            target = self.size + offset
        else:
            raise ValueError(f"invalid whence: {whence}")
        if target < 0:
            raise ValueError("negative seek")
        self.position = target
        return self.position

    def _get_block(self, idx: int) -> bytes:
        if idx in self.cache:
            return self.cache[idx]
        if self._prefetch is not None:
            pending, submit_up_to = self._prefetch
            if idx in pending:
                data = pending.pop(idx).result()
                submit_up_to()
                return data
        s = idx * self.block
        e = min(self.size, s + self.block) - 1
        data = self._request(s, e)
        if len(self.cache) >= 8:
            self.cache.pop(next(iter(self.cache)))
        self.cache[idx] = data
        return data

    def readinto(self, b: Any) -> int:
        if self.position >= self.size:
            return 0
        view = memoryview(b).cast("B")
        want = min(len(view), self.size - self.position)
        done = 0
        while done < want:
            idx = self.position // self.block
            off = self.position % self.block
            blk = self._get_block(idx)
            take = min(want - done, len(blk) - off)
            view[done:done + take] = blk[off:off + take]
            self.position += take
            done += take
        return done


class UdifImage:
    """Pure-Python Apple UDIF (.dmg) / raw APFS disk image reader across Windows, Linux, and macOS."""

    SECTOR = 512
    TRAILER = 512
    ZERO_FILL, RAW, IGNORE = 0x00000000, 0x00000001, 0x00000002
    COMMENT, TERMINATOR = 0x7FFFFFFE, 0xFFFFFFFF
    ZLIB, BZIP2, LZFSE = 0x80000005, 0x80000006, 0x80000007

    def __init__(self, path: Path):
        self.path = path
        self.chunks: list[tuple[int, int, int, int, int]] | None = None
        with path.open("rb") as f:
            f.seek(0, io.SEEK_END)
            length = f.tell()
            koly = b""
            if length >= self.TRAILER:
                f.seek(length - self.TRAILER)
                koly = f.read(self.TRAILER)
            if koly[:4] != b"koly":
                self.size = length
                return
            data_fork, = struct.unpack_from(">Q", koly, 0x18)
            plist_off, plist_len = struct.unpack_from(">QQ", koly, 0xD8)
            sectors, = struct.unpack_from(">Q", koly, 0x1EC)
            f.seek(plist_off)
            plist = plistlib.loads(f.read(plist_len))
        self.size = sectors * self.SECTOR
        chunks: list[tuple[int, int, int, int, int]] = []
        for table in plist.get("resource-fork", {}).get("blkx", []):
            mish = table["Data"]
            if mish[:4] != b"mish":
                raise ShngrootBuildError(f"{path}: invalid UDIF mish block table", EXIT_INTEGRITY)
            first, = struct.unpack_from(">Q", mish, 8)
            base, = struct.unpack_from(">Q", mish, 0x18)
            count, = struct.unpack_from(">I", mish, 0xC8)
            for i in range(count):
                kind, _, sec, sec_len, off, stored = struct.unpack_from(">IIQQQQ", mish, 0xCC + 40 * i)
                if kind not in (self.COMMENT, self.TERMINATOR):
                    chunks.append(((first + sec) * self.SECTOR, sec_len * self.SECTOR, kind, data_fork + base + off, stored))
        chunks.sort()
        pos = 0
        for start, length, kind, _, _ in chunks:
            if start != pos:
                raise ShngrootBuildError(f"{path}: gap in UDIF chunks at {pos}..{start}", EXIT_INTEGRITY)
            if kind not in (self.ZERO_FILL, self.RAW, self.IGNORE, self.ZLIB, self.BZIP2, self.LZFSE):
                raise ShngrootBuildError(f"{path}: unsupported UDIF chunk type {kind:#x}", EXIT_RUNTIME)
            pos += length
        if pos != self.size:
            raise ShngrootBuildError(f"{path}: UDIF chunk coverage {pos} != trailer {self.size}", EXIT_INTEGRITY)
        self.chunks = chunks

    def blocks(self):
        lzfse_bin: str | None = None
        with self.path.open("rb") as f:
            if self.chunks is None:
                while True:
                    chunk = f.read(CHUNK)
                    if not chunk:
                        break
                    yield chunk
                return
            for start, length, kind, off, stored in self.chunks:
                if kind in (self.ZERO_FILL, self.IGNORE):
                    rem = length
                    zero = bytes(min(CHUNK, length))
                    while rem > 0:
                        take = min(len(zero), rem)
                        yield zero[:take] if take != len(zero) else zero
                        rem -= take
                else:
                    f.seek(off)
                    raw = f.read(stored)
                    if kind == self.ZLIB:
                        data = zlib.decompress(raw)
                    elif kind == self.BZIP2:
                        data = bz2.decompress(raw)
                    elif kind == self.LZFSE:
                        if lzfse_bin is None:
                            lzfse_bin = shutil.which("lzfse") or shutil.which("compression_tool")
                            if not lzfse_bin:
                                raise ShngrootBuildError(
                                    "LZFSE UDIF chunk requires 'lzfse' or macOS 'compression_tool'",
                                    EXIT_RUNTIME,
                                )
                        cmd = (
                            [lzfse_bin, "-decode", "-a", "lzfse"]
                            if Path(lzfse_bin).stem == "compression_tool"
                            else [lzfse_bin, "-decode"]
                        )
                        data = subprocess.run(cmd, input=raw, capture_output=True, check=True).stdout
                    else:
                        data = raw
                    if len(data) != length:
                        raise ShngrootBuildError(
                            f"{self.path}: UDIF chunk at {start} decoded to {len(data)} B, expected {length}",
                            EXIT_INTEGRITY,
                        )
                    yield data


def resolve_aea_backend(requested: str = "auto") -> str:
    if requested not in ("auto", "aea", "ipsw"):
        raise ShngrootBuildError(f"Unsupported AEA backend: {requested!r}", EXIT_USAGE)
    if requested == "aea":
        if platform.system() != "Darwin" or not Path("/usr/bin/aea").is_file():
            raise ShngrootBuildError(
                "AEA backend 'aea' requires macOS /usr/bin/aea (use --aea-backend ipsw on Windows/Linux).",
                EXIT_USAGE,
            )
        return "aea"
    if requested == "ipsw":
        return "ipsw"
    if platform.system() == "Darwin" and Path("/usr/bin/aea").is_file():
        return "aea"
    return "ipsw"


def _require_ipsw_cli() -> str:
    found = shutil.which("ipsw")
    if not found:
        raise ShngrootBuildError(f"Missing required `ipsw` CLI for Apple .aea decryption. {IPSW_INSTALL_HINT}", EXIT_RUNTIME)
    return found


def decrypt_aea_if_needed(
    path: Path,
    backend: str = "auto",
    delete_aea: bool = False,
    quiet: bool = False,
) -> Path:
    if path.suffix.lower() != ".aea":
        return path
    plain = path.with_suffix("")
    rec = plain.with_name(plain.name + ".json")
    if plain.is_file() and rec.is_file():
        try:
            meta = json.loads(rec.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        if meta.get("size") == plain.stat().st_size and plain.stat().st_size > 0:
            _log_progress(f"reusing cached decrypted {plain.name} ({plain.stat().st_size:,} B)", quiet)
            if delete_aea and path.is_file():
                path.unlink()
            return plain

    chosen = resolve_aea_backend(backend)
    ipsw_cli = _require_ipsw_cli()
    _log_progress(f"fetching AEA decryption key for {path.name} via `ipsw fw aea --key`...", quiet)
    res = subprocess.run([ipsw_cli, "fw", "aea", "--key", str(path)], capture_output=True, text=True)
    keys = [ln.strip() for ln in res.stdout.splitlines() if ln.strip().startswith("base64:")]
    if res.returncode != 0 or len(keys) != 1:
        detail = (res.stderr or res.stdout).strip()[-300:]
        raise ShngrootBuildError(f"Failed to fetch AEA key for {path.name}: {detail}", EXIT_RUNTIME)
    key_prefixed = keys[0]
    key_b64 = key_prefixed[len("base64:"):] if key_prefixed.startswith("base64:") else key_prefixed

    plain.parent.mkdir(parents=True, exist_ok=True)
    if chosen == "aea":
        partial = plain.with_name(plain.name + ".partial")
        _log_progress(f"decrypting {path.name} -> {plain.name} (macOS /usr/bin/aea)...", quiet)
        res = subprocess.run(
            ["/usr/bin/aea", "decrypt", "-i", str(path), "-o", str(partial), "-key-value", key_prefixed],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            partial.unlink(missing_ok=True)
            detail = (res.stderr or res.stdout).strip()[-300:]
            raise ShngrootBuildError(f"/usr/bin/aea decrypt failed for {path.name}: {detail}", EXIT_RUNTIME)
        os.replace(partial, plain)
    else:
        _log_progress(f"decrypting {path.name} -> {plain.name} (cross-platform `ipsw fw aea`)...", quiet)
        tmp_dir = Path(tempfile.mkdtemp(prefix="opd-aea-", dir=str(plain.parent)))
        try:
            res = subprocess.run(
                [ipsw_cli, "fw", "aea", "--key-val", key_b64, "--output", str(tmp_dir), str(path)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                detail = (res.stderr or res.stdout).strip()[-300:]
                raise ShngrootBuildError(f"`ipsw fw aea` decrypt failed for {path.name}: {detail}", EXIT_RUNTIME)
            candidate = tmp_dir / plain.name
            if not candidate.is_file():
                extracted = [p for p in tmp_dir.rglob("*") if p.is_file()]
                if len(extracted) == 1:
                    candidate = extracted[0]
                else:
                    raise ShngrootBuildError(
                        f"`ipsw fw aea` did not produce expected {plain.name} in {tmp_dir} "
                        f"(found: {[p.name for p in extracted]})",
                        EXIT_RUNTIME,
                    )
            os.replace(candidate, plain)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    rec.write_text(
        json.dumps({"source": path.name, "size": plain.stat().st_size, "backend": chosen}, indent=2) + "\n",
        encoding="utf-8",
    )
    if delete_aea and path.is_file():
        _log_progress(f"deleting decrypted archive {path.name} (--delete-aea)", quiet)
        path.unlink()
    return plain


def _open_ipsw_source(spec: str, quiet: bool = False) -> tuple[Any, zipfile.ZipFile, bool]:
    if spec.startswith(("http://", "https://")):
        _log_progress(f"opening remote Apple IPSW via HTTP Range requests: {spec}", quiet)
        stream = RangeFile(spec, quiet=quiet)
        return stream, zipfile.ZipFile(stream), True
    p = Path(spec).expanduser()
    if not p.is_file():
        raise ShngrootBuildError(f"Local IPSW file not found: {p}", EXIT_USAGE)
    _log_progress(f"opening local IPSW: {p}", quiet)
    stream = p.open("rb")
    return stream, zipfile.ZipFile(stream), False


def _find_24a446_identity(zf: zipfile.ZipFile, expected_build: str = DEFAULT_BUILD) -> tuple[dict[str, Any], dict[str, Any]]:
    if "BuildManifest.plist" not in set(zf.namelist()):
        raise ShngrootBuildError("Invalid IPSW archive: missing BuildManifest.plist.", EXIT_INTEGRITY)
    manifest = plistlib.loads(zf.read("BuildManifest.plist"))
    ver = str(manifest.get("ProductVersion", ""))
    bld = str(manifest.get("ProductBuildVersion", ""))
    supported = list(manifest.get("SupportedProductTypes", []))

    if expected_build and bld != expected_build:
        raise ShngrootBuildError(
            f"REFUSED: IPSW ProductBuildVersion={bld!r} != expected {expected_build!r}.",
            EXIT_SAFETY,
        )
    if TARGET_24A446_PROFILE["product"] not in supported:
        raise ShngrootBuildError(
            f"REFUSED: IPSW SupportedProductTypes={supported!r} does not include {TARGET_24A446_PROFILE['product']!r}.",
            EXIT_SAFETY,
        )

    for item in manifest.get("BuildIdentities", []):
        info = item.get("Info", {}) if isinstance(item, dict) else {}
        dev_cls = str(info.get("DeviceClass", "")).lower()
        behavior = str(info.get("RestoreBehavior", ""))
        try:
            chip_id = int(str(item.get("ApChipID", "0")), 16)
            board_id = int(str(item.get("ApBoardID", "0")), 16)
        except ValueError:
            continue
        if (
            dev_cls == TARGET_24A446_PROFILE["device_class"]
            and behavior == "Erase"
            and chip_id == TARGET_24A446_PROFILE["chip_id"]
            and board_id == TARGET_24A446_PROFILE["board_id"]
        ):
            return manifest, item
    raise ShngrootBuildError(
        f"No Erase BuildIdentity found for {TARGET_24A446_PROFILE['device_class']} "
        f"(chip_id={TARGET_24A446_PROFILE['chip_id']:#x}, board_id={TARGET_24A446_PROFILE['board_id']}).",
        EXIT_SAFETY,
    )


def _extract_ipsw_zip_member(
    zf: zipfile.ZipFile,
    stream: Any,
    is_remote: bool,
    member_path: str,
    cache_dir: Path,
    jobs: int,
    quiet: bool = False,
) -> Path:
    rel = _safe_zip_member(member_path)
    info = zf.getinfo(member_path)
    dst = cache_dir / rel.name
    if dst.is_file() and dst.stat().st_size == info.file_size:
        _log_progress(f"cache hit: {dst.name} ({info.file_size / MIB:.1f} MiB)", quiet)
        return dst
    cache_dir.mkdir(parents=True, exist_ok=True)
    partial = dst.with_name(dst.name + ".partial")
    _log_progress(f"streaming {member_path} ({info.file_size / MIB:.1f} MiB) -> {dst}...", quiet)
    t0 = t_rep = time.monotonic()
    done = 0
    try:
        with zf.open(member_path) as src, partial.open("wb") as out:
            ctx = (
                stream.prefetch(stream.tell(), info.compress_size, workers=jobs)
                if is_remote and hasattr(stream, "prefetch")
                else contextlib.nullcontext(1)
            )
            with ctx:
                while True:
                    chunk = src.read(CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if now - t_rep >= 10 or done == info.file_size:
                        elapsed = max(now - t0, 0.001)
                        speed = done / elapsed
                        eta = int((info.file_size - done) / speed) if speed > 0 else 0
                        _log_progress(
                            f"  {dst.name}: {100.0 * done / max(info.file_size, 1):.1f}% "
                            f"({done / MIB:.1f}/{info.file_size / MIB:.1f} MiB, {speed / MIB:.1f} MiB/s, ETA {eta}s)",
                            quiet,
                        )
                        t_rep = now
        if partial.stat().st_size != info.file_size:
            raise ShngrootBuildError(
                f"Incomplete extraction of {member_path}: got {partial.stat().st_size} B, expected {info.file_size} B",
                EXIT_INTEGRITY,
            )
        os.replace(partial, dst)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    return dst


def _verify_optional_vroot_cross_checks(
    pins_by_name: dict[str, dict[str, Any]],
    os_vroot_header: Path | None = None,
    systemos_vroot_header: Path | None = None,
    vroot_bundle: Path | None = None,
) -> dict[str, Any]:
    checked: dict[str, Any] = {}
    for win_name, hdr_path in (("OS", os_vroot_header), ("SystemOS", systemos_vroot_header)):
        if hdr_path is None:
            continue
        if not hdr_path.is_file():
            raise ShngrootBuildError(f"VROOT01 header file not found: {hdr_path}", EXIT_USAGE)
        try:
            parsed = parse_vr_header(hdr_path)
        except ValueError as exc:
            raise ShngrootBuildError(str(exc), EXIT_INTEGRITY) from exc
        pin = pins_by_name[win_name]
        if (
            parsed["image_bytes"] != pin["image_bytes"]
            or parsed["blocks"] != pin["blocks"]
            or parsed["image_sha256"] != pin["image_sha256"]
            or parsed["table_sha256"] != pin["table_sha256"]
        ):
            raise ShngrootBuildError(
                f"{win_name} VROOT01 header ({hdr_path}) does not match pinned 24A446 SHNGROOT digests!",
                EXIT_INTEGRITY,
            )
        checked[f"{win_name}_vroot01"] = str(hdr_path)

    if vroot_bundle is not None:
        if not vroot_bundle.is_file():
            raise ShngrootBuildError(f"VROOTB01 bundle file not found: {vroot_bundle}", EXIT_USAGE)
        try:
            bundle_headers = parse_vroot_bundle(vroot_bundle)
        except ValueError as exc:
            raise ShngrootBuildError(str(exc), EXIT_INTEGRITY) from exc
        if len(bundle_headers) < 2:
            raise ShngrootBuildError(
                f"VROOTB01 bundle {vroot_bundle} contains {len(bundle_headers)} entries, expected >= 2 (OS + SystemOS).",
                EXIT_INTEGRITY,
            )
        for idx, win_name in enumerate(("OS", "SystemOS")):
            parsed = bundle_headers[idx]
            pin = pins_by_name[win_name]
            if (
                parsed["image_bytes"] != pin["image_bytes"]
                or parsed["blocks"] != pin["blocks"]
                or parsed["image_sha256"] != pin["image_sha256"]
                or parsed["table_sha256"] != pin["table_sha256"]
            ):
                raise ShngrootBuildError(
                    f"VROOTB01 entry #{idx} ({win_name}) in {vroot_bundle} does not match pinned 24A446 digests!",
                    EXIT_INTEGRITY,
                )
        checked["vroot_bundle"] = str(vroot_bundle)
    return checked


def auto_build_shngroot(
    ipsw_spec: str | None = None,
    out_img: Path | None = None,
    cache_dir: Path | None = None,
    jobs: int = 16,
    aea_backend: str = "auto",
    delete_aea: bool = False,
    check_only: bool = False,
    dry_run: bool = False,
    expected_build: str = DEFAULT_BUILD,
    os_vroot_header: Path | None = None,
    systemos_vroot_header: Path | None = None,
    vroot_bundle: Path | None = None,
    quiet: bool = False,
    _pinned_windows: list[dict[str, Any]] | None = None,
    _expected_manifest_sha256: str | None = PINNED_24A446_MANIFEST_SHA256,
) -> tuple[int, dict[str, Any]]:
    """Cross-platform 1-command 24A446 SHNGROOT v2 builder (Windows / Linux / macOS)."""
    resolved_ipsw = ipsw_spec or DEFAULT_24A446_IPSW_URL
    resolved_out = out_img if out_img is not None else Path("shngroot-opd2515-24A446.img")
    resolved_cache = cache_dir if cache_dir is not None else Path(".shngroot-cache") / (expected_build or DEFAULT_BUILD)
    jobs = max(1, min(int(jobs), 32))

    if _is_forbidden_device_path(resolved_out) or _is_forbidden_device_path(resolved_cache):
        return EXIT_SAFETY, {
            "ok": False,
            "mode": "auto-shngroot",
            "error": f"REFUSED: Output/cache path targets a raw device node ({resolved_out}). Write to a normal file path.",
        }

    pins = [dict(w) for w in (_pinned_windows if _pinned_windows is not None else PINNED_24A446_WINDOWS)]
    pins_by_name = {w["name"]: w for w in pins}

    report: dict[str, Any] = {
        "ok": False,
        "mode": "auto-shngroot",
        "dry_run": dry_run,
        "check_only": check_only,
        "ipsw": resolved_ipsw,
        "build": expected_build or DEFAULT_BUILD,
        "out_img": str(resolved_out),
        "cache_dir": str(resolved_cache),
        "aea_backend": aea_backend,
        "delete_aea": delete_aea,
    }

    try:
        chosen_backend = resolve_aea_backend(aea_backend)
        report["resolved_aea_backend"] = chosen_backend
        vroot_checks = _verify_optional_vroot_cross_checks(
            pins_by_name,
            os_vroot_header=os_vroot_header,
            systemos_vroot_header=systemos_vroot_header,
            vroot_bundle=vroot_bundle,
        )
        if vroot_checks:
            report["vroot_cross_checks"] = vroot_checks

        # Compute deterministic SHNGROOT v2 layout up front
        pos = MIB
        planned_windows: list[dict[str, Any]] = []
        for w in pins:
            off = align_up(pos, MIB)
            planned_windows.append({
                "name": w["name"],
                "component": w["component"],
                "offset": off,
                "size": w["image_bytes"],
                "blocks": w["blocks"],
                "volume_uuid": w["volume_uuid"],
                "expected_image_sha256": w["image_sha256"],
                "expected_table_sha256": w["table_sha256"],
            })
            pos = off + w["image_bytes"]
        for w in pins:
            off = align_up(pos, MIB)
            pos = off + w["blocks"] * 32
        planned_total = align_up(pos, MIB)

        if dry_run:
            report["ok"] = True
            report["planned_total_bytes"] = planned_total
            report["planned_manifest_sha256"] = _expected_manifest_sha256
            report["planned_windows"] = planned_windows
            return EXIT_OK, report

        stream, zf, is_remote = _open_ipsw_source(resolved_ipsw, quiet=quiet)
        try:
            manifest, identity = _find_24a446_identity(zf, expected_build=expected_build)
            report["product_version"] = str(manifest.get("ProductVersion", ""))
            report["product_build_version"] = str(manifest.get("ProductBuildVersion", ""))

            id_manifest = identity.get("Manifest", {})
            member_plan: list[dict[str, Any]] = []
            needs_aea = False
            for w in pins:
                comp_entry = id_manifest.get(w["component"], {})
                comp_info = comp_entry.get("Info", {}) if isinstance(comp_entry, dict) else {}
                member_rel = comp_info.get("Path") if isinstance(comp_info, dict) else None
                if not member_rel:
                    raise ShngrootBuildError(
                        f"BuildIdentity missing Manifest[{w['component']!r}].Info.Path",
                        EXIT_INTEGRITY,
                    )
                _safe_zip_member(member_rel)
                zi = zf.getinfo(member_rel)
                is_aea = member_rel.lower().endswith(".aea")
                if is_aea:
                    needs_aea = True
                member_plan.append({
                    "window": w["name"],
                    "component": w["component"],
                    "zip_path": member_rel,
                    "archive_bytes": zi.file_size,
                    "compress_bytes": zi.compress_size,
                    "encrypted_aea": is_aea,
                })

            report["members"] = member_plan
            if needs_aea:
                _require_ipsw_cli()

            if check_only:
                report["ok"] = True
                report["planned_total_bytes"] = planned_total
                report["planned_manifest_sha256"] = _expected_manifest_sha256
                report["planned_windows"] = planned_windows
                return EXIT_OK, report

            decrypted_images: dict[str, UdifImage] = {}
            for w, mplan in zip(pins, member_plan):
                plain_guess = resolved_cache / Path(mplan["zip_path"]).name
                if plain_guess.suffix.lower() == ".aea":
                    plain_candidate = plain_guess.with_suffix("")
                    rec_candidate = plain_candidate.with_name(plain_candidate.name + ".json")
                    if (
                        plain_candidate.is_file()
                        and rec_candidate.is_file()
                        and plain_candidate.stat().st_size == w["image_bytes"]
                    ):
                        _log_progress(f"cache hit (already decrypted): {plain_candidate.name}", quiet)
                        plain_dmg = plain_candidate
                    else:
                        extracted = _extract_ipsw_zip_member(
                            zf, stream, is_remote, mplan["zip_path"], resolved_cache, jobs, quiet=quiet
                        )
                        plain_dmg = decrypt_aea_if_needed(
                            extracted, backend=chosen_backend, delete_aea=delete_aea, quiet=quiet
                        )
                else:
                    plain_dmg = _extract_ipsw_zip_member(
                        zf, stream, is_remote, mplan["zip_path"], resolved_cache, jobs, quiet=quiet
                    )

                img_reader = UdifImage(plain_dmg)
                if img_reader.size != w["image_bytes"]:
                    raise ShngrootBuildError(
                        f"Window {w['name']} ({plain_dmg.name}) raw size mismatch: "
                        f"got {img_reader.size} B, expected {w['image_bytes']} B",
                        EXIT_INTEGRITY,
                    )
                decrypted_images[w["name"]] = img_reader
        finally:
            with contextlib.suppress(Exception):
                zf.close()
            with contextlib.suppress(Exception):
                stream.close()

        # Stream raw APFS blocks directly into SHNGROOT v2 while computing whole-image + 4 KiB .vroot SHA-256
        resolved_out.parent.mkdir(parents=True, exist_ok=True)
        partial = resolved_out.with_name(resolved_out.name + ".part")
        win_entries: list[tuple[str, int, int, bytes]] = []
        vroot_tables: list[tuple[str, bytes, bytes]] = []

        try:
            with partial.open("wb") as out:
                out.write(bytes(MIB))
                pos = MIB
                for w in pins:
                    name = w["name"]
                    off = align_up(pos, MIB)
                    if off > pos:
                        out.write(bytes(off - pos))
                        pos = off

                    img_h = hashlib.sha256()
                    tbl_buf = bytearray(w["blocks"] * 32)
                    tbl_pos = 0
                    pending = bytearray()
                    written = 0
                    t0 = t_rep = time.monotonic()
                    _log_progress(
                        f"assembling window {name} ({w['image_bytes'] / (1 << 30):.3f} GiB @ 0x{off:x}) + 4 KiB .vroot...",
                        quiet,
                    )

                    for chunk in decrypted_images[name].blocks():
                        out.write(chunk)
                        img_h.update(chunk)
                        written += len(chunk)

                        if pending:
                            need = BLOCK_4K - len(pending)
                            take = min(need, len(chunk))
                            pending.extend(chunk[:take])
                            mv = memoryview(chunk)[take:]
                            if len(pending) == BLOCK_4K:
                                tbl_buf[tbl_pos:tbl_pos + 32] = hashlib.sha256(pending).digest()
                                tbl_pos += 32
                                pending.clear()
                        else:
                            mv = memoryview(chunk)

                        full_end = (len(mv) // BLOCK_4K) * BLOCK_4K
                        for boff in range(0, full_end, BLOCK_4K):
                            tbl_buf[tbl_pos:tbl_pos + 32] = hashlib.sha256(mv[boff:boff + BLOCK_4K]).digest()
                            tbl_pos += 32
                        if full_end < len(mv):
                            pending.extend(mv[full_end:])

                        now = time.monotonic()
                        if now - t_rep >= 15 or written == w["image_bytes"]:
                            elapsed = max(now - t0, 0.001)
                            _log_progress(
                                f"  {name}: {100.0 * written / w['image_bytes']:.1f}% "
                                f"({written / MIB:.1f}/{w['image_bytes'] / MIB:.1f} MiB, "
                                f"{written / elapsed / MIB:.1f} MiB/s)",
                                quiet,
                            )
                            t_rep = now

                    if written != w["image_bytes"] or pending or tbl_pos != len(tbl_buf):
                        raise ShngrootBuildError(
                            f"Window {name}: byte/block alignment mismatch (written={written}, expected={w['image_bytes']})",
                            EXIT_INTEGRITY,
                        )

                    got_img = img_h.hexdigest()
                    if got_img != w["image_sha256"]:
                        raise ShngrootBuildError(
                            f"Window {name} image SHA-256 mismatch: got {got_img}, expected {w['image_sha256']}",
                            EXIT_INTEGRITY,
                        )

                    tbl_bytes = bytes(tbl_buf)
                    tbl_digest = hashlib.sha256(tbl_bytes).digest()
                    got_tbl = tbl_digest.hex()
                    if got_tbl != w["table_sha256"]:
                        raise ShngrootBuildError(
                            f"Window {name}.vroot table SHA-256 mismatch: got {got_tbl}, expected {w['table_sha256']}",
                            EXIT_INTEGRITY,
                        )

                    win_entries.append((name, off, written, img_h.digest()))
                    vroot_tables.append((f"{name}.vroot", tbl_bytes, tbl_digest))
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
                manifest_sha = hashlib.sha256(bytes(header)).hexdigest()
                if _expected_manifest_sha256 and manifest_sha != _expected_manifest_sha256:
                    raise ShngrootBuildError(
                        f"SHNGROOT v2 manifest SHA-256 mismatch: got {manifest_sha}, expected {_expected_manifest_sha256}",
                        EXIT_INTEGRITY,
                    )
                out.seek(0)
                out.write(header)

            os.replace(partial, resolved_out)
        finally:
            partial.unlink(missing_ok=True)

        meta_json = {
            "format": "SHNGROOT",
            "version": SHNGROOT_VERSION,
            "build": expected_build or DEFAULT_BUILD,
            "target": TARGET_24A446_PROFILE,
            "image_bytes": total_bytes,
            "manifest_sha256": manifest_sha,
            "windows": [{"name": n, "offset": o, "size": s, "sha256": d.hex()} for n, o, s, d in win_entries],
            "objects": [{"name": n, "offset": o, "size": s, "sha256": d.hex()} for n, o, s, d in obj_entries],
        }
        json_path = resolved_out.with_suffix(".json")
        json_path.write_text(json.dumps(meta_json, indent=2) + "\n", encoding="utf-8")

        report["ok"] = True
        report["json_manifest"] = str(json_path)
        report.update(meta_json)
        return EXIT_OK, report

    except PermissionError as exc:
        report["error"] = f"REFUSED: {exc}"
        return EXIT_SAFETY, report
    except ShngrootBuildError as exc:
        report["error"] = str(exc)
        return exc.exit_code, report
    except (zipfile.BadZipFile, plistlib.InvalidFileException, OSError) as exc:
        report["error"] = f"SHNGROOT auto-build failed: {exc}"
        return EXIT_RUNTIME, report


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
    if out_dir is not None and _is_forbidden_device_path(out_dir):
        return EXIT_SAFETY, {"ok": False, "error": f"REFUSED: Output path must not target a device node: {out_dir}"}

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
                    "1-command cross-platform build (Windows/Linux/macOS): extract_ipsw_ipados27.py --mode auto-shngroot --delete-aea",
                    "macOS manual decrypt: `/usr/bin/aea` (or `ipsw fw aea` / UniXNU IPSW tool).",
                    "Linux/Windows manual decrypt: `blacktop/ipsw` (`ipsw fw aea <file>.dmg.aea`).",
                    "Manual assembly: extract_ipsw_ipados27.py --mode build-shngroot --decrypted-dir <dir> --vroot-dir <dir> --out shngroot-24A446.img",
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
    if _is_forbidden_device_path(out_img):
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
    if report.get("dry_run") or report.get("check_only"):
        tag = "Check-Only" if report.get("check_only") else "Dry-Run"
        lines = [f"=== SHNGROOT v2 Build {tag} (build={report['build']}) ==="]
        for w in report.get("planned_windows", []):
            src_label = w.get("source") or w.get("component") or "?"
            lines.append(f"  {w['name']:8s} @ 0x{w['offset']:09x} ({w['size']:,} B, {w['blocks']:,} blks) <- {src_label}")
        for m in report.get("members", []):
            aea_tag = " [AEA]" if m.get("encrypted_aea") else ""
            lines.append(f"  IPSW member {m['component']:18s}: {m['zip_path']} ({m['archive_bytes']:,} B){aea_tag}")
        lines.append(f"  Planned total image size: {report['planned_total_bytes']:,} B")
        return "\n".join(lines)
    return (
        f"OK: Built deterministic SHNGROOT v2 -> {report['out_img']} "
        f"({report['image_bytes']:,} B, manifest_sha256={report['manifest_sha256']})"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Host-side iPadOS 27 IPSW inspector and deterministic cross-platform SHNGROOT v2 builder (zero Apple assets bundled)."
    )
    p.add_argument(
        "--mode",
        required=True,
        choices=("inspect-ipsw", "build-shngroot", "auto-shngroot"),
        help="Operation mode (auto-shngroot = 1-command Windows/Linux/macOS 24A446 SHNGROOT v2 builder).",
    )
    p.add_argument(
        "--ipsw",
        type=str,
        default=None,
        help="Local .ipsw path (inspect-ipsw / auto-shngroot) or HTTPS URL (auto-shngroot; defaults to official Apple 24A446 CDN).",
    )
    p.add_argument("--extract", action="store_true", help="Extract manifest components from IPSW into --out (inspect-ipsw).")
    p.add_argument("--decrypted-dir", type=Path, default=None, help="Dir with decrypted raw APFS OS/SystemOS .dmg images (for build-shngroot).")
    p.add_argument("--vroot-dir", type=Path, default=None, help="Dir containing OS/manifest.header.bin and SystemOS/manifest.header.bin (for build-shngroot).")
    p.add_argument("--os-dmg", type=Path, default=None, help="Optional explicit path to decrypted OS .dmg (build-shngroot).")
    p.add_argument("--systemos-dmg", type=Path, default=None, help="Optional explicit path to decrypted SystemOS .dmg (build-shngroot).")
    p.add_argument("--cache-dir", type=Path, default=None, help="Cache directory for streamed/decrypted IPSW DMGs in auto-shngroot (default: .shngroot-cache/24A446).")
    p.add_argument("--jobs", type=int, default=16, help="Parallel HTTP Range workers for remote IPSW streaming in auto-shngroot (1..32, default: 16).")
    p.add_argument("--aea-backend", choices=("auto", "aea", "ipsw"), default="auto", help="AEA decryption backend for auto-shngroot (default: auto).")
    p.add_argument("--delete-aea", action="store_true", help="Delete each .dmg.aea archive immediately after decryption to save ~10.6 GiB disk space (auto-shngroot).")
    p.add_argument("--check-only", action="store_true", help="Verify IPSW BuildManifest (via HTTP Range or local ZIP) & host decryption tool without downloading/building (auto-shngroot).")
    p.add_argument("--os-vroot-header", type=Path, default=None, help="Optional VROOT01 OS/manifest.header.bin to cross-check against 24A446 pins (auto-shngroot).")
    p.add_argument("--systemos-vroot-header", type=Path, default=None, help="Optional VROOT01 SystemOS/manifest.header.bin to cross-check against 24A446 pins (auto-shngroot).")
    p.add_argument("--vroot-bundle", type=Path, default=None, help="Optional VROOTB01 kernel-stable.macho.vroot bundle (from full-kit/esp-update) to cross-check (auto-shngroot).")
    p.add_argument("--out", type=Path, default=None, help="Output directory (inspect-ipsw --extract) or output .img path (build-shngroot / auto-shngroot).")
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
            ipsw_path=Path(args.ipsw),
            expected_build=args.expected_build,
            out_dir=args.out,
            extract=args.extract,
            dry_run=args.dry_run,
        )
    elif args.mode == "auto-shngroot":
        code, report = auto_build_shngroot(
            ipsw_spec=args.ipsw,
            out_img=args.out,
            cache_dir=args.cache_dir,
            jobs=args.jobs,
            aea_backend=args.aea_backend,
            delete_aea=args.delete_aea,
            check_only=args.check_only,
            dry_run=args.dry_run,
            expected_build=args.expected_build or DEFAULT_BUILD,
            os_vroot_header=args.os_vroot_header,
            systemos_vroot_header=args.systemos_vroot_header,
            vroot_bundle=args.vroot_bundle,
            quiet=args.as_json,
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
