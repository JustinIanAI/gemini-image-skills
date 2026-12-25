"""Security and download-path tests for skills/agx-gemini-image/scripts/agximg.py."""

from __future__ import annotations

import argparse
import contextlib
import http.server
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
AGX_SCRIPT = REPO_ROOT / "skills/agx-gemini-image/scripts/agximg.py"


def _load_agximg() -> Any:
    spec = importlib.util.spec_from_file_location("agximg_test_mod", AGX_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agximg = _load_agximg()


class TestAgximgSecurityAndDownload(unittest.TestCase):
    def test_norm_conv_id_and_conversation_url(self) -> None:
        self.assertEqual(agximg._norm_conv_id("c_abc123"), "abc123")
        self.assertEqual(agximg._norm_conv_id("abc123"), "abc123")
        self.assertEqual(agximg._norm_conv_id("https://gemini.google.com/app/abc123"), "abc123")
        self.assertEqual(
            agximg._norm_conv_id("https://gemini.google.com/app/c_abc123?hl=en"), "abc123"
        )
        self.assertEqual(
            agximg._conversation_url("c_abc123"), "https://gemini.google.com/app/abc123"
        )

        bad_ids = [
            "",
            "c_/../../cn",
            "../x",
            "abc?foo=1",
            "abc#frag",
            "https://evil.com/app/abc123",
            "https://gemini.google.com/app/../abc123",
            "short",
        ]
        # Note: "short" is 5 chars and valid; use "ab" (<4 chars) as too-short invalid
        bad_ids[-1] = "ab"
        for bad in bad_ids:
            with self.subTest(bad=bad):
                self.assertEqual(agximg._norm_conv_id(bad), "")
                with self.assertRaises(ValueError):
                    agximg._conversation_url(bad)

    def test_find_conversation_id_enforces_allowlist(self) -> None:
        self.assertEqual(
            agximg._find_conversation_id([{"conversationId": "c_888c8dd054fe3d80"}]),
            "c_888c8dd054fe3d80",
        )
        self.assertEqual(
            agximg._find_conversation_id([{"conversationId": "c_/../../cn"}]),
            "",
        )

    def test_validate_cdp_proxy_url(self) -> None:
        self.assertEqual(
            agximg._validate_cdp_proxy_url("http://localhost:3456"),
            "http://localhost:3456",
        )
        self.assertEqual(
            agximg._validate_cdp_proxy_url("http://localhost:3456/"),
            "http://localhost:3456",
        )
        self.assertEqual(
            agximg._validate_cdp_proxy_url("http://127.0.0.1:3457"),
            "http://127.0.0.1:3457",
        )
        self.assertEqual(
            agximg._validate_cdp_proxy_url("http://[::1]:3456"),
            "http://[::1]:3456",
        )

        rejected = [
            "",
            "http://example.com:3456",
            "http://169.254.169.254:80",
            "https://localhost:3456",
            "http://localhost:3456/redirect",
            "http://127.0.0.1:3456/redirect?ignored=",
            "http://localhost:3456?a=1",
            "http://localhost:3456#frag",
            "http://user:pass@127.0.0.1:3456",
            "file:///etc/passwd",
            "data:text/plain,INERT_SCHEME_MARKER_CDP_PROXY#",
            "http://localhost",
        ]
        for raw in rejected:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                agximg._validate_cdp_proxy_url(raw)

    def test_cdp_http_blocks_redirects_and_non_http_schemes(self) -> None:
        hits: list[str] = []

        class _RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                hits.append(self.path)
                if self.path == "/health":
                    self.send_response(302)
                    self.send_header("Location", "/internal-target")
                    self.end_headers()
                    return
                if self.path == "/internal-target":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"INERT_SSRF_MARKER_CDP_PROXY")
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # 1. Direct 302 redirect on /health must be blocked without following
                proc_302 = subprocess.run(
                    [
                        sys.executable,
                        str(AGX_SCRIPT),
                        "download",
                        "--conversation",
                        "test123",
                        "--out",
                        tmp,
                        "--proxy",
                        f"http://127.0.0.1:{port}",
                        "--timeout",
                        "5",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertNotEqual(proc_302.returncode, 0)
                self.assertNotIn("/internal-target", hits)
                self.assertNotIn("INERT_SSRF_MARKER_CDP_PROXY", proc_302.stderr)

                # 2. Embedded path + query in --proxy must fail validation immediately
                proc_path = subprocess.run(
                    [
                        sys.executable,
                        str(AGX_SCRIPT),
                        "download",
                        "--conversation",
                        "test123",
                        "--out",
                        tmp,
                        "--proxy",
                        f"http://127.0.0.1:{port}/redirect?ignored=",
                        "--timeout",
                        "5",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertNotEqual(proc_path.returncode, 0)
                self.assertNotIn("/internal-target", hits)
                self.assertNotIn("INERT_SSRF_MARKER_CDP_PROXY", proc_path.stderr)

                # 3. data: scheme must fail validation without reflecting marker
                proc_data = subprocess.run(
                    [
                        sys.executable,
                        str(AGX_SCRIPT),
                        "download",
                        "--conversation",
                        "test123",
                        "--out",
                        tmp,
                        "--proxy",
                        "data:text/plain,INERT_SCHEME_MARKER_CDP_PROXY#",
                        "--timeout",
                        "5",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertNotEqual(proc_data.returncode, 0)
                self.assertNotIn("INERT_SCHEME_MARKER_CDP_PROXY", proc_data.stderr)
        finally:
            server.shutdown()
            server.server_close()

    def test_download_rejects_traversal_conversation_id_before_network(self) -> None:
        new_requests: list[str] = []

        class _MockProxy(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                new_requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"targetId": "t1"}')

            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status": "ok", "connected": true}')

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockProxy)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                allowed_out = root / "allowed_out"
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(AGX_SCRIPT),
                        "download",
                        "--conversation",
                        "c_/../../cn",
                        "--out",
                        str(allowed_out),
                        "--proxy",
                        f"http://127.0.0.1:{port}",
                        "--timeout",
                        "10",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(new_requests, [])
                self.assertFalse((root / "cn.png").exists())
                self.assertFalse((root / "cn.png.meta.json").exists())
        finally:
            server.shutdown()
            server.server_close()

    def test_cmd_generate_cdp_failure_has_no_agent_browser_fallback(self) -> None:
        self.assertFalse(hasattr(agximg, "_download_via_agent_browser_legacy"))

        fake_agx = types.ModuleType("agx_cli")

        def _fake_stream(prompt: str, state: Any, cookie: Any, **kwargs: Any) -> dict[str, Any]:
            on_frame = kwargs["on_frame"]
            on_frame(
                {},
                {
                    "conversationId": "c_abc123456789",
                    "servingUrl": "https://lh3.googleusercontent.com/gg-dl/test_asset_1",
                },
            )
            return {"text": "done", "modelAttributionName": "hydrogen"}

        fake_agx.load_state = lambda: {}  # type: ignore[attr-defined]
        fake_agx.load_cookie = lambda: "SID=fake"  # type: ignore[attr-defined]
        fake_agx.stream_gemini_turn = _fake_stream  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            args = argparse.Namespace(
                repo=str(REPO_ROOT / "data"),
                template="infographic-engine",
                subtemplate=None,
                prompt="test infographic diagram",
                prompt_file=None,
                intent=None,
                aspect="9:16",
                dry_run=False,
                name="cdp-fail-test.png",
                out=str(out_dir),
                model="hydrogen",
                effort="low",
                transport="http",
                feature_mode="remy",
                timeout=30,
            )
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(sys.modules, {"agx_cli": fake_agx}))
                stack.enter_context(
                    mock.patch.object(
                        agximg,
                        "_download_via_cdp",
                        return_value=(False, "cdp-proxy offline", {"ok": False}),
                    )
                )
                stack.enter_context(mock.patch("sys.stdout", stdout_buf))
                stack.enter_context(mock.patch("sys.stderr", stderr_buf))
                rc = agximg.cmd_generate(args)

            self.assertEqual(rc, 1)
            self.assertIn("cdp-proxy", stderr_buf.getvalue())
            self.assertNotIn("agent-browser", stderr_buf.getvalue())

            sidecar = out_dir / "cdp-fail-test.png.meta.json"
            self.assertTrue(sidecar.is_file())
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            self.assertFalse(meta["ok"])
            self.assertFalse(meta["download_ok"])
            self.assertEqual(meta["download_method"], "not-attempted")
            self.assertEqual(meta["download_errors"], ["cdp-proxy: cdp-proxy offline"])
            for key in (
                "template_id",
                "prompt",
                "aspect",
                "output",
                "serving_url",
                "download_method",
                "download_ok",
                "download_errors",
                "image",
            ):
                self.assertIn(key, meta)

    def test_cmd_generate_reuses_dmeta_without_rereading_disk(self) -> None:
        fake_agx = types.ModuleType("agx_cli")

        def _fake_stream(prompt: str, state: Any, cookie: Any, **kwargs: Any) -> dict[str, Any]:
            on_frame = kwargs["on_frame"]
            on_frame(
                {},
                {
                    "conversationId": "c_reuse123456",
                    "servingUrl": "https://lh3.googleusercontent.com/gg-dl/test_reuse",
                },
            )
            return {"text": "done", "modelAttributionName": "hydrogen"}

        fake_agx.load_state = lambda: {}  # type: ignore[attr-defined]
        fake_agx.load_cookie = lambda: "SID=fake"  # type: ignore[attr-defined]
        fake_agx.stream_gemini_turn = _fake_stream  # type: ignore[attr-defined]

        expected_sha = "a" * 64
        dmeta = {
            "ok": True,
            "format": "png",
            "width": 1024,
            "height": 768,
            "bytes": 2_097_152,
            "sha256": expected_sha,
            "warnings": [],
        }

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            target = out_dir / "reuse-test.png"
            target.write_bytes(b"\x89PNG\r\n\x1a\n")

            args = argparse.Namespace(
                repo=str(REPO_ROOT / "data"),
                template="infographic-engine",
                subtemplate=None,
                prompt="test infographic diagram",
                prompt_file=None,
                intent=None,
                aspect="9:16",
                dry_run=False,
                name="reuse-test.png",
                out=str(out_dir),
                model="hydrogen",
                effort="low",
                transport="http",
                feature_mode="remy",
                timeout=30,
            )
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(sys.modules, {"agx_cli": fake_agx}))
                stack.enter_context(
                    mock.patch.object(
                        agximg,
                        "_download_via_cdp",
                        return_value=(True, "cdp-proxy-blob-canvas", dmeta),
                    )
                )
                image_info_mock = stack.enter_context(
                    mock.patch.object(
                        agximg,
                        "image_info",
                        side_effect=AssertionError("image_info must not be called on dmeta hit"),
                    )
                )
                sha_mock = stack.enter_context(
                    mock.patch.object(
                        agximg,
                        "sha256_file",
                        side_effect=AssertionError("sha256_file must not be called on dmeta hit"),
                    )
                )
                stack.enter_context(
                    mock.patch.object(
                        Path,
                        "read_bytes",
                        side_effect=AssertionError("Path.read_bytes must not be called"),
                    )
                )
                stack.enter_context(mock.patch("sys.stdout", stdout_buf))
                stack.enter_context(mock.patch("sys.stderr", stderr_buf))
                rc = agximg.cmd_generate(args)

            self.assertEqual(rc, 0)
            self.assertEqual(image_info_mock.call_count, 0)
            self.assertEqual(sha_mock.call_count, 0)

            meta = json.loads((out_dir / "reuse-test.png.meta.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["ok"])
            self.assertEqual(
                meta["image"],
                {"format": "png", "width": 1024, "height": 768, "bytes": 2_097_152},
            )
            self.assertEqual(meta["sha256"], expected_sha)

    def test_cmd_generate_fallback_uses_bounded_reads_and_streaming_sha256(self) -> None:
        import hashlib
        import struct

        fake_agx = types.ModuleType("agx_cli")

        def _fake_stream(prompt: str, state: Any, cookie: Any, **kwargs: Any) -> dict[str, Any]:
            on_frame = kwargs["on_frame"]
            on_frame(
                {},
                {
                    "conversationId": "c_fallback123",
                    "servingUrl": "https://lh3.googleusercontent.com/gg-dl/test_fallback",
                },
            )
            return {"text": "done", "modelAttributionName": "hydrogen"}

        fake_agx.load_state = lambda: {}  # type: ignore[attr-defined]
        fake_agx.load_cookie = lambda: "SID=fake"  # type: ignore[attr-defined]
        fake_agx.stream_gemini_turn = _fake_stream  # type: ignore[attr-defined]

        ihdr = struct.pack(">IIBBBBB", 320, 240, 8, 2, 0, 0, 0)
        png_bytes = (
            b"\x89PNG\r\n\x1a\n"
            + struct.pack(">I", 13)
            + b"IHDR"
            + ihdr
            + b"\x00\x00\x00\x00"
            + (b"\xab" * (300 * 1024))
        )
        expected_sha = hashlib.sha256(png_bytes).hexdigest()

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            target = out_dir / "fallback-test.png"
            target.write_bytes(png_bytes)

            args = argparse.Namespace(
                repo=str(REPO_ROOT / "data"),
                template="infographic-engine",
                subtemplate=None,
                prompt="test infographic diagram",
                prompt_file=None,
                intent=None,
                aspect="9:16",
                dry_run=False,
                name="fallback-test.png",
                out=str(out_dir),
                model="hydrogen",
                effort="low",
                transport="http",
                feature_mode="remy",
                timeout=30,
            )
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(sys.modules, {"agx_cli": fake_agx}))
                # Simulate a download response lacking image metadata and sha256.
                stack.enter_context(
                    mock.patch.object(
                        agximg,
                        "_download_via_cdp",
                        return_value=(True, "cdp-proxy-blob-canvas", {"ok": True}),
                    )
                )
                stack.enter_context(
                    mock.patch.object(
                        Path,
                        "read_bytes",
                        side_effect=AssertionError("Path.read_bytes must not be called"),
                    )
                )
                stack.enter_context(mock.patch("sys.stdout", stdout_buf))
                stack.enter_context(mock.patch("sys.stderr", stderr_buf))
                rc = agximg.cmd_generate(args)

            self.assertEqual(rc, 0)
            meta = json.loads((out_dir / "fallback-test.png.meta.json").read_text(encoding="utf-8"))
            self.assertTrue(meta["ok"])
            self.assertEqual(
                meta["image"],
                {"format": "png", "width": 320, "height": 240, "bytes": len(png_bytes)},
            )
            self.assertEqual(meta["sha256"], expected_sha)


if __name__ == "__main__":
    unittest.main()
