"""Unit tests for skills/_shared/image_info.py."""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import importlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest import mock

if TYPE_CHECKING:
    from _shared import image_info as _image_info_mod
else:
    _skills_dir = str(Path(__file__).resolve().parents[1] / "skills")
    if _skills_dir not in sys.path:
        sys.path.insert(0, _skills_dir)
    _image_info_mod = importlib.import_module("_shared.image_info")

REPO_ROOT = Path(__file__).resolve().parents[1]
image_info = _image_info_mod.image_info
image_info_bytes = _image_info_mod.image_info_bytes
sha256_file = _image_info_mod.sha256_file


def _make_png(width: int, height: int, payload_bytes: int = 0) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    base = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    if payload_bytes > 0:
        return base + (b"\x00" * payload_bytes)
    return base


def _make_jpeg(width: int, height: int, *, app1_size: int = 0, sof_marker: int = 0xC0) -> bytes:
    # Minimal SOI + optional APP1 segments + SOF segment with height and width
    parts = [b"\xff\xd8"]
    remaining = app1_size
    while remaining > 0:
        # JPEG segment length is a 16-bit unsigned int (max 65535, payload max 65533).
        chunk = min(remaining, 60000)
        parts.append(b"\xff\xe1" + struct.pack(">H", chunk + 2) + (b"X" * chunk))
        remaining -= chunk
    sof_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00"
    seg_len = len(sof_payload) + 2
    parts.append(b"\xff" + bytes([sof_marker]) + struct.pack(">H", seg_len) + sof_payload)
    parts.append(b"\xff\xd9")
    return b"".join(parts)


def _make_webp() -> bytes:
    return b"RIFF\x10\x00\x00\x00WEBPVP8 \x00\x00\x00\x00"


class TestImageInfo(unittest.TestCase):
    def test_png_jpeg_webp_and_edge_cases_without_pil_or_sips(self) -> None:
        real_import = builtins.__import__

        def _block_pil_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("PIL disabled in test")
            return real_import(name, *args, **kwargs)

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("builtins.__import__", side_effect=_block_pil_import))
            stack.enter_context(mock.patch("shutil.which", return_value=None))
            tmp = stack.enter_context(tempfile.TemporaryDirectory())
            root = Path(tmp)

            png_path = root / "sample.png"
            png_bytes = _make_png(640, 480)
            png_path.write_bytes(png_bytes)
            self.assertEqual(
                image_info(png_path),
                {"format": "png", "width": 640, "height": 480, "bytes": len(png_bytes)},
            )

            jpg_path = root / "sample.jpg"
            jpg_bytes = _make_jpeg(1024, 768)
            jpg_path.write_bytes(jpg_bytes)
            self.assertEqual(
                image_info(jpg_path),
                {"format": "jpeg", "width": 1024, "height": 768, "bytes": len(jpg_bytes)},
            )

            webp_path = root / "sample.webp"
            webp_bytes = _make_webp()
            webp_path.write_bytes(webp_bytes)
            self.assertEqual(
                image_info(webp_path),
                {"format": "webp", "width": None, "height": None, "bytes": len(webp_bytes)},
            )

            unknown_path = root / "unknown.bin"
            unknown_path.write_bytes(b"hello world")
            self.assertEqual(
                image_info(unknown_path),
                {"format": "unknown", "width": None, "height": None, "bytes": 11},
            )

            truncated_png = root / "trunc.png"
            truncated_png.write_bytes(b"\x89PNG\r\n\x1a\nshort")
            self.assertEqual(
                image_info(truncated_png),
                {"format": "png", "width": None, "height": None, "bytes": 13},
            )

            empty_path = root / "empty.bin"
            empty_path.write_bytes(b"")
            self.assertEqual(
                image_info(empty_path),
                {"format": "unknown", "width": None, "height": None, "bytes": 0},
            )

            missing_path = root / "does-not-exist.png"
            self.assertEqual(
                image_info(missing_path),
                {"format": "unknown", "width": None, "height": None, "bytes": 0},
            )

    def test_image_info_bytes_directly(self) -> None:
        info = image_info_bytes(_make_png(320, 200))
        self.assertEqual(info["format"], "png")
        self.assertEqual(info["width"], 320)
        self.assertEqual(info["height"], 200)

    def test_jpeg_with_large_app_segments_and_progressive_sof(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 512 KiB of APP1/EXIF segments before SOF2 (progressive JPEG)
            jpg_bytes = _make_jpeg(2048, 1536, app1_size=512 * 1024, sof_marker=0xC2)
            jpg_path = root / "exif_large.jpg"
            jpg_path.write_bytes(jpg_bytes)
            self.assertEqual(
                image_info(jpg_path),
                {"format": "jpeg", "width": 2048, "height": 1536, "bytes": len(jpg_bytes)},
            )

            # JPEG with extra 0xFF fill bytes before SOF0
            sof_payload = struct.pack(">BHHB", 8, 900, 1600, 3) + b"\x01\x11\x00"
            fill_jpg = (
                b"\xff\xd8\xff\xff\xff\xc0"
                + struct.pack(">H", len(sof_payload) + 2)
                + sof_payload
                + b"\xff\xd9"
            )
            fill_path = root / "fill.jpg"
            fill_path.write_bytes(fill_jpg)
            self.assertEqual(
                image_info(fill_path),
                {"format": "jpeg", "width": 1600, "height": 900, "bytes": len(fill_jpg)},
            )

    def test_sha256_file_matches_hashlib_across_sizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label, payload in [
                ("empty", b""),
                ("small", b"hello gemini image skills"),
                ("exact_chunk", b"\x42" * (256 * 1024)),
                ("multi_chunk", bytes(range(256)) * 2500),  # ~640 KiB
            ]:
                with self.subTest(label=label):
                    p = root / f"{label}.bin"
                    p.write_bytes(payload)
                    self.assertEqual(
                        sha256_file(p),
                        hashlib.sha256(payload).hexdigest(),
                    )

    def test_bounded_reads_and_no_full_file_read_bytes(self) -> None:
        real_open = Path.open

        class _CountingReader:
            def __init__(self, inner: Any, sizes: list[int]) -> None:
                self._inner = inner
                self._sizes = sizes

            def read(self, n: int = -1) -> bytes:
                data = self._inner.read(n)
                self._sizes.append(len(data))
                return data

            def seek(self, offset: int, whence: int = 0) -> int:
                return self._inner.seek(offset, whence)

            def tell(self) -> int:
                return self._inner.tell()

            def __enter__(self) -> _CountingReader:
                self._inner.__enter__()
                return self

            def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
                return self._inner.__exit__(exc_type, exc, tb)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            big_png = root / "big.png"
            big_png.write_bytes(_make_png(1920, 1080, payload_bytes=2 * 1024 * 1024))

            big_jpg = root / "big.jpg"
            big_jpg.write_bytes(_make_jpeg(1920, 1080, app1_size=512 * 1024))

            read_sizes: list[int] = []

            def _tracked_open(self_path: Path, *args: Any, **kwargs: Any) -> Any:
                return _CountingReader(real_open(self_path, *args, **kwargs), read_sizes)

            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    mock.patch.object(
                        Path,
                        "read_bytes",
                        side_effect=AssertionError("Path.read_bytes must not be called"),
                    )
                )
                stack.enter_context(mock.patch.object(Path, "open", _tracked_open))

                # 1. 2 MB PNG should only read 24 header bytes
                read_sizes.clear()
                png_info = image_info(big_png)
                self.assertEqual(png_info["width"], 1920)
                self.assertEqual(png_info["height"], 1080)
                self.assertLessEqual(sum(read_sizes), 64)

                # 2. 512 KiB APP1 JPEG should seek past APP1 and read O(1) bytes
                read_sizes.clear()
                jpg_info = image_info(big_jpg)
                self.assertEqual(jpg_info["width"], 1920)
                self.assertEqual(jpg_info["height"], 1080)
                self.assertLessEqual(sum(read_sizes), 256)

                # 3. Streaming sha256_file must read in <= 256 KiB chunks
                read_sizes.clear()
                digest = sha256_file(big_png)
                self.assertEqual(len(digest), 64)
                self.assertGreater(len(read_sizes), 2)
                self.assertLessEqual(max(read_sizes), 256 * 1024)


if __name__ == "__main__":
    unittest.main()
