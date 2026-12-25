"""Regression tests verifying heavy stdlib imports remain deferred on offline CLI paths."""

from __future__ import annotations

import ast
import base64
import contextlib
import importlib.util
import io
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
AGX_SCRIPT = REPO_ROOT / "skills/agx-gemini-image/scripts/agximg.py"
GPT_SCRIPT = REPO_ROOT / "skills/imagine-agy/scripts/gptimg.py"
IMAGE_INFO_MOD = REPO_ROOT / "skills/_shared/image_info.py"

FORBIDDEN_ON_IMPORT = (
    "urllib.request",
    "urllib.error",
    "http.client",
    "ssl",
    "subprocess",
    "shutil",
    "hashlib",
    "base64",
    "binascii",
)

# argparse.ArgumentParser() internally imports shutil at parse time on Python 3.9+.
FORBIDDEN_AFTER_OFFLINE_CLI = (
    "urllib.request",
    "urllib.error",
    "http.client",
    "ssl",
    "subprocess",
    "hashlib",
    "base64",
    "binascii",
)


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _top_level_imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    imported: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


def _make_png(width: int, height: int) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"


class TestDeferredImports(unittest.TestCase):
    def test_no_top_level_deferred_imports_in_ast(self) -> None:
        agx_top = _top_level_imported_modules(AGX_SCRIPT)
        for mod in (
            "base64",
            "binascii",
            "hashlib",
            "ipaddress",
            "shutil",
            "subprocess",
            "time",
            "urllib.error",
            "urllib.parse",
            "urllib.request",
        ):
            self.assertNotIn(mod, agx_top, f"agximg.py should not eagerly import {mod}")

        gpt_top = _top_level_imported_modules(GPT_SCRIPT)
        for mod in ("hashlib", "shutil", "subprocess", "time"):
            self.assertNotIn(mod, gpt_top, f"gptimg.py should not eagerly import {mod}")

        img_top = _top_level_imported_modules(IMAGE_INFO_MOD)
        for mod in ("shutil", "subprocess"):
            self.assertNotIn(mod, img_top, f"_shared/image_info.py should not eagerly import {mod}")

    def test_agximg_offline_subcommands_keep_heavy_modules_unloaded(self) -> None:
        probe = (
            "import contextlib, importlib.util, io, json, sys\n"
            f"spec = importlib.util.spec_from_file_location('agximg_probe', {str(AGX_SCRIPT)!r})\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            f"loaded_on_import = [m for m in {list(FORBIDDEN_ON_IMPORT)!r} if m in sys.modules]\n"
            "parser = mod.build_parser()\n"
            "commands = [\n"
            "    ['list'],\n"
            "    ['recommend', '信息图', '--json'],\n"
            "    ['search', '信息图', '--json'],\n"
            "    ['show', 'infographic-engine', '--json'],\n"
            "    ['generate', '--template', 'infographic-engine', '--prompt', 'test', '--dry-run'],\n"
            "]\n"
            "buf = io.StringIO()\n"
            "with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):\n"
            "    for argv in commands:\n"
            "        args = parser.parse_args(argv)\n"
            "        rc = args.func(args)\n"
            "        assert rc == 0, f'{argv} failed with {rc}'\n"
            f"loaded_after_cli = [m for m in {list(FORBIDDEN_AFTER_OFFLINE_CLI)!r} if m in sys.modules]\n"
            "print(json.dumps({'on_import': loaded_on_import, 'after_cli': loaded_after_cli}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"on_import": [], "after_cli": []})

    def test_gptimg_offline_subcommands_keep_heavy_modules_unloaded(self) -> None:
        probe = (
            "import contextlib, importlib.util, io, json, sys\n"
            f"spec = importlib.util.spec_from_file_location('gptimg_probe', {str(GPT_SCRIPT)!r})\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            f"loaded_on_import = [m for m in {list(FORBIDDEN_ON_IMPORT)!r} if m in sys.modules]\n"
            "parser = mod.build_parser()\n"
            "commands = [\n"
            "    ['list'],\n"
            "    ['search', '信息图'],\n"
            "    ['show', 'infographic-engine'],\n"
            "]\n"
            "buf = io.StringIO()\n"
            "with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):\n"
            "    for argv in commands:\n"
            "        args = parser.parse_args(argv)\n"
            "        rc = args.func(args)\n"
            "        assert rc == 0, f'{argv} failed with {rc}'\n"
            f"loaded_after_cli = [m for m in {list(FORBIDDEN_AFTER_OFFLINE_CLI)!r} if m in sys.modules]\n"
            "print(json.dumps({'on_import': loaded_on_import, 'after_cli': loaded_after_cli}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"on_import": [], "after_cli": []})

    def test_cdp_helpers_with_mocked_opener(self) -> None:
        agximg = _load_module("agximg_deferred_test", AGX_SCRIPT)

        class _FakeResp:
            def __init__(self, payload: bytes) -> None:
                self._payload = payload

            def read(self) -> bytes:
                return self._payload

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = _FakeResp(b'{"value": "ok", "clicked": true}')

        with mock.patch.object(agximg, "_get_cdp_opener", return_value=fake_opener):
            self.assertEqual(
                agximg._cdp_http("http://127.0.0.1:3456", "GET", "/health"),
                {"value": "ok", "clicked": True},
            )
            self.assertEqual(
                agximg._cdp_eval("http://[::1]:3456", "tid 1", "1+1"),
                "ok",
            )
            agximg._cdp_scroll("http://localhost:3456", "tid 1", 500)
            ok_click, _ = agximg._cdp_click_at("http://localhost:3456", "tid 1", "img.image")
            self.assertTrue(ok_click)
            agximg._cdp_close("http://localhost:3456", "tid 1")

        # HTTPError and URLError error paths must resolve urllib.error cleanly
        fake_opener.open.side_effect = urllib.error.HTTPError(
            "http://127.0.0.1:3456/health",
            502,
            "Bad Gateway",
            {},
            io.BytesIO(b""),  # type: ignore[arg-type]
        )
        with mock.patch.object(agximg, "_get_cdp_opener", return_value=fake_opener):
            with self.assertRaisesRegex(RuntimeError, "HTTP 502"):
                agximg._cdp_http("http://127.0.0.1:3456", "GET", "/health")

        fake_opener.open.side_effect = urllib.error.URLError("connection refused")
        with mock.patch.object(agximg, "_get_cdp_opener", return_value=fake_opener):
            with self.assertRaisesRegex(RuntimeError, "无法连接 cdp-proxy"):
                agximg._cdp_http("http://127.0.0.1:3456", "GET", "/health")

    def test_download_via_cdp_deferred_imports_success_and_bad_base64(self) -> None:
        agximg = _load_module("agximg_deferred_download_test", AGX_SCRIPT)
        png_bytes = _make_png(128, 96)
        b64_png = base64.b64encode(png_bytes).decode("ascii")

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.png"
            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    mock.patch.object(agximg, "_cdp_health", return_value=(True, '{"status":"ok"}'))
                )
                stack.enter_context(
                    mock.patch.object(agximg, "_cdp_new", side_effect=["conv_tid", "blob_tid"])
                )
                stack.enter_context(
                    mock.patch.object(
                        agximg,
                        "_cdp_eval_json",
                        side_effect=[
                            {
                                "count": 1,
                                "src": "blob:https://gemini.google.com/abc",
                                "w": 128,
                                "h": 96,
                            },
                            {"width": 128, "height": 96, "mime": "image/png", "base64": b64_png},
                        ],
                    )
                )
                stack.enter_context(mock.patch.object(agximg, "_cdp_close"))
                ok, method, meta = agximg._download_via_cdp("c_abcd1234", target, timeout=15)

            self.assertTrue(ok, method)
            self.assertEqual(method, "cdp-proxy-blob-canvas")
            self.assertEqual(meta["width"], 128)
            self.assertEqual(meta["height"], 96)
            self.assertIn("sha256", meta)
            self.assertTrue(target.is_file())

            bad_target = Path(tmp) / "bad.png"
            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    mock.patch.object(agximg, "_cdp_health", return_value=(True, '{"status":"ok"}'))
                )
                stack.enter_context(
                    mock.patch.object(agximg, "_cdp_new", side_effect=["conv_tid", "blob_tid"])
                )
                stack.enter_context(
                    mock.patch.object(
                        agximg,
                        "_cdp_eval_json",
                        side_effect=[
                            {
                                "count": 1,
                                "src": "blob:https://gemini.google.com/abc",
                                "w": 128,
                                "h": 96,
                            },
                            {
                                "width": 128,
                                "height": 96,
                                "mime": "image/png",
                                "base64": "!!!bad!!!",
                            },
                        ],
                    )
                )
                stack.enter_context(mock.patch.object(agximg, "_cdp_close"))
                ok_bad, err_bad, _ = agximg._download_via_cdp("c_abcd1234", bad_target, timeout=15)

            self.assertFalse(ok_bad)
            self.assertIn("base64 解码失败", err_bad)


if __name__ == "__main__":
    unittest.main()
