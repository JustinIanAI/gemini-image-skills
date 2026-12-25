"""Shared zero-dependency image format and dimension inspection helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any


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
        if marker in (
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
        ):
            if i + 9 <= n:
                h = int.from_bytes(data[i + 5 : i + 7], "big")
                w = int.from_bytes(data[i + 7 : i + 9], "big")
                return w, h
        if seg_len < 2:
            break
        i += 2 + seg_len
    return None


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
    data = path.read_bytes() if path.is_file() else b""
    info = image_info_bytes(data)
    if info["width"] is None and data:
        try:
            from PIL import Image

            with Image.open(path) as im:
                info["width"], info["height"] = im.size
        except (ImportError, OSError, ValueError):
            info["width"], info["height"] = None, None
    if info["width"] is None and path.is_file():
        import shutil
        import subprocess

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
