"""Unit tests for skills/_shared/image_info.py."""

from __future__ import annotations

import builtins
import contextlib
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


def _make_png(width: int, height: int) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"


def _make_jpeg(width: int, height: int) -> bytes:
    # Minimal SOI + SOF0 segment with height and width
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00"
    seg_len = len(sof0_payload) + 2
    return b"\xff\xd8\xff\xc0" + struct.pack(">H", seg_len) + sof0_payload + b"\xff\xd9"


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

    def test_sips_fallback_with_mocked_subprocess(self) -> None:
        import subprocess

        real_import = builtins.__import__

        def _block_pil_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("PIL disabled in test")
            return real_import(name, *args, **kwargs)

        fake_proc = subprocess.CompletedProcess(
            args=["/usr/bin/sips"],
            returncode=0,
            stdout="  pixelWidth: 800\n  pixelHeight: 600\n",
            stderr="",
        )
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("builtins.__import__", side_effect=_block_pil_import))
            stack.enter_context(mock.patch("shutil.which", return_value="/usr/bin/sips"))
            mock_run = stack.enter_context(mock.patch("subprocess.run", return_value=fake_proc))
            tmp = stack.enter_context(tempfile.TemporaryDirectory())
            webp_path = Path(tmp) / "sample.webp"
            webp_path.write_bytes(_make_webp())

            info = image_info(webp_path)
            self.assertEqual(info["format"], "webp")
            self.assertEqual(info["width"], 800)
            self.assertEqual(info["height"], 600)
            mock_run.assert_called_once()

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch("builtins.__import__", side_effect=_block_pil_import))
            stack.enter_context(mock.patch("shutil.which", return_value="/usr/bin/sips"))
            stack.enter_context(
                mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("sips", 20))
            )
            tmp = stack.enter_context(tempfile.TemporaryDirectory())
            webp_path = Path(tmp) / "timeout.webp"
            webp_path.write_bytes(_make_webp())

            info = image_info(webp_path)
            self.assertEqual(info["format"], "webp")
            self.assertIsNone(info["width"])
            self.assertIsNone(info["height"])


if __name__ == "__main__":
    unittest.main()
