"""Shared zero-dependency image format and dimension inspection helpers."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, BinaryIO

_JPEG_SOF_MARKERS = frozenset(
    (
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    )
)
_SHA256_CHUNK_SIZE = 256 * 1024


def sha256_file(path: Path, chunk_size: int = _SHA256_CHUNK_SIZE) -> str:
    """Compute SHA-256 hex digest using fixed-size reads (Python 3.9+ compatible)."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0x01:
            i += 2
            continue
        seg_len = int.from_bytes(data[i + 2 : i + 4], "big")
        if marker in _JPEG_SOF_MARKERS:
            if i + 9 <= n:
                h = int.from_bytes(data[i + 5 : i + 7], "big")
                w = int.from_bytes(data[i + 7 : i + 9], "big")
                return w, h
        if seg_len < 2:
            break
        i += 2 + seg_len
    return None


def _jpeg_size_stream(f: BinaryIO) -> tuple[int, int] | None:
    """Scan JPEG markers via bounded reads and segment seeks without loading the full file."""
    f.seek(2)
    while True:
        b = f.read(1)
        if not b:
            return None
        if b != b"\xff":
            while True:
                pos = f.tell()
                chunk = f.read(4096)
                if not chunk:
                    return None
                idx = chunk.find(b"\xff")
                if idx != -1:
                    f.seek(pos + idx + 1)
                    break
        while True:
            mb = f.read(1)
            if not mb:
                return None
            marker = mb[0]
            if marker != 0xFF:
                break
        if marker == 0x00:
            continue
        if marker in (0xD9, 0xDA):
            return None
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        len_bytes = f.read(2)
        if len(len_bytes) < 2:
            return None
        seg_len = int.from_bytes(len_bytes, "big")
        if seg_len < 2:
            return None
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 7:
                return None
            sof = f.read(5)
            if len(sof) < 5:
                return None
            h = int.from_bytes(sof[1:3], "big")
            w = int.from_bytes(sof[3:5], "big")
            return w, h
        f.seek(seg_len - 2, os.SEEK_CUR)


def image_info_bytes(data: bytes) -> dict[str, Any]:
    fmt = "unknown"
    dims: tuple[int, int] | None = None
    if data.startswith(b"\xff\xd8\xff"):
        fmt = "jpeg"
        dims = _jpeg_size(data)
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt = "png"
        dims = _png_size(data)
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        fmt = "webp"
    return {
        "format": fmt,
        "width": dims[0] if dims else None,
        "height": dims[1] if dims else None,
        "bytes": len(data),
    }


def image_info(path: Path) -> dict[str, Any]:
    empty: dict[str, Any] = {"format": "unknown", "width": None, "height": None, "bytes": 0}
    if not path.is_file():
        return empty
    try:
        size = path.stat().st_size
    except OSError:
        return empty
    if size <= 0:
        return empty

    fmt = "unknown"
    dims: tuple[int, int] | None = None
    try:
        with path.open("rb") as f:
            head = f.read(24)
            if head.startswith(b"\xff\xd8\xff"):
                fmt = "jpeg"
                dims = _jpeg_size_stream(f)
            elif head.startswith(b"\x89PNG\r\n\x1a\n"):
                fmt = "png"
                dims = _png_size(head)
            elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                fmt = "webp"
    except OSError:
        return empty

    info: dict[str, Any] = {
        "format": fmt,
        "width": dims[0] if dims else None,
        "height": dims[1] if dims else None,
        "bytes": size,
    }
    if info["width"] is None:
        try:
            from PIL import Image

            with Image.open(path) as im:
                info["width"], info["height"] = im.size
        except (ImportError, OSError, ValueError):
            info["width"], info["height"] = None, None
    if info["width"] is None:
        sips_bin = shutil.which("sips")
        if sips_bin:
            try:
                proc = subprocess.run(
                    [sips_bin, "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                out = proc.stdout
                w = re.search(r"pixelWidth:\s*(\d+)", out)
                h = re.search(r"pixelHeight:\s*(\d+)", out)
                if w and h:
                    info["width"], info["height"] = int(w.group(1)), int(h.group(1))
            except (OSError, subprocess.SubprocessError):
                info["width"], info["height"] = None, None
    return info
