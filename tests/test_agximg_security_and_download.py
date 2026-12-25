"""Security and download-path tests for skills/agx-gemini-image/scripts/agximg.py."""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import http.server
import importlib.util
import io
import json
import struct
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import zlib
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

    @staticmethod
    def _make_png(width: int = 32, height: int = 24) -> bytes:
        def _chunk(tag: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(tag + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        raw_scanlines = b"".join(b"\x00" + (b"\x10\x20\x30" * width) for _ in range(height))
        idat = zlib.compress(raw_scanlines)
        return (
            b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", idat)
            + _chunk(b"IEND", b"")
        )

    @staticmethod
    def _make_jpeg(width: int = 40, height: int = 30) -> bytes:
        # Minimal valid JPEG with SOI + SOF0 (width/height) + EOI
        sof0_body = (
            struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
        )
        sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_body) + 2) + sof0_body
        return b"\xff\xd8" + sof0 + b"\xff\xd9"

    @staticmethod
    def _make_webp(width: int = 16, height: int = 16) -> bytes:
        # Minimal RIFF/WEBP VP8X header
        vp8x = (
            b"VP8X"
            + struct.pack("<I", 10)
            + b"\x00\x00\x00\x00"
            + (width - 1).to_bytes(3, "little")
            + (height - 1).to_bytes(3, "little")
        )
        payload = b"WEBP" + vp8x
        return b"RIFF" + struct.pack("<I", len(payload)) + payload

    def _start_mock_cdp_server(
        self,
        *,
        blob_url: str,
        img_w: int,
        img_h: int,
        fetch_response: Any,
        intab_canvas_response: Any = None,
        second_tab_canvas_response: Any = None,
    ) -> tuple[http.server.ThreadingHTTPServer, dict[str, Any]]:
        state: dict[str, Any] = {
            "requests": [],
            "client_addrs": set(),
            "new_calls": [],
            "close_calls": [],
            "eval_bodies": [],
        }

        class _KeepAliveCdpHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                state["requests"].append(("GET", self.path))
                state["client_addrs"].add(self.client_address)
                if self.path == "/health":
                    self._send_json({"status": "ok", "connected": True})
                    return
                if self.path.startswith("/close"):
                    state["close_calls"].append(self.path)
                    self._send_json({"closed": True})
                    return
                if self.path.startswith("/scroll"):
                    self._send_json({"scrolled": True})
                    return
                self._send_json({"error": "not found"}, status=404)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length).decode("utf-8", "replace")
                state["requests"].append(("POST", self.path))
                state["client_addrs"].add(self.client_address)
                if self.path == "/new":
                    state["new_calls"].append(raw_body)
                    tid = f"tab-{len(state['new_calls'])}"
                    self._send_json({"targetId": tid})
                    return
                if self.path.startswith("/eval"):
                    state["eval_bodies"].append((self.path, raw_body))
                    if (
                        "document.querySelectorAll('img.image')" in raw_body
                        and "readyState" in raw_body
                    ):
                        img_state = {
                            "count": 1,
                            "src": blob_url,
                            "w": img_w,
                            "h": img_h,
                            "complete": True,
                            "title": "Gemini",
                            "url": "https://gemini.google.com/app/abc12345",
                            "ready": "complete",
                            "dialogs": 0,
                        }
                        self._send_json({"value": json.dumps(img_state)})
                        return
                    if "FileReader" in raw_body and "await fetch(" in raw_body:
                        if callable(fetch_response):
                            self._send_json(fetch_response())
                        else:
                            self._send_json({"value": fetch_response})
                        return
                    if "toDataURL('image/png')" in raw_body and "target=tab-1" in self.path:
                        if callable(intab_canvas_response):
                            self._send_json(intab_canvas_response())
                        else:
                            self._send_json({"value": intab_canvas_response})
                        return
                    if "toDataURL('image/png')" in raw_body and "target=tab-2" in self.path:
                        if callable(second_tab_canvas_response):
                            self._send_json(second_tab_canvas_response())
                        else:
                            self._send_json({"value": second_tab_canvas_response})
                        return
                    self._send_json({"error": f"unexpected eval: {raw_body[:80]}"})
                    return
                self._send_json({"error": "not found"}, status=404)

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveCdpHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, state

    def test_direct_blob_fetch_single_tab_and_single_tcp_connection(self) -> None:
        png = self._make_png(64, 48)
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        blob_url = "blob:https://gemini.google.com/11111111-2222-3333-4444-555555555555"
        server, state = self._start_mock_cdp_server(
            blob_url=blob_url,
            img_w=64,
            img_h=48,
            fetch_response=data_url,
        )
        port = server.server_address[1]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "direct.png"
                ok, method, meta = agximg._download_via_cdp(
                    "c_abc12345",
                    target,
                    timeout=10,
                    proxy_url=f"http://127.0.0.1:{port}",
                )
                self.assertTrue(ok, meta)
                self.assertEqual(method, "cdp-proxy-blob-fetch")
                # Only one tab opened (conversation tab), no second tab for blob URL
                self.assertEqual(len(state["new_calls"]), 1)
                self.assertEqual(state["new_calls"][0], "https://gemini.google.com/app/abc12345")
                # Single TCP connection reused across /health, /new, /eval, and /close
                self.assertEqual(len(state["client_addrs"]), 1)
                self.assertEqual(state["close_calls"], ["/close?target=tab-1"])
                self.assertEqual(target.read_bytes(), png)
                self.assertIsNone(meta["canvas_width"])
                self.assertIsNone(meta["canvas_height"])
                self.assertEqual(meta["warnings"], [])
        finally:
            server.shutdown()
            server.server_close()

    def test_direct_blob_fetch_png_and_jpeg_single_json_loads_and_sidecar(self) -> None:
        cases = [
            ("png", self._make_png(48, 36), "image/png", 48, 36),
            ("jpeg", self._make_jpeg(80, 60), "image/jpeg", 80, 60),
        ]
        blob_url = "blob:https://gemini.google.com/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        for fmt, payload, mime, w, h in cases:
            with self.subTest(fmt=fmt):
                data_url = f"data:{mime};base64," + base64.b64encode(payload).decode("ascii")
                server, _ = self._start_mock_cdp_server(
                    blob_url=blob_url,
                    img_w=w,
                    img_h=h,
                    fetch_response=data_url,
                )
                port = server.server_address[1]
                orig_loads = json.loads
                loads_inputs: list[Any] = []

                def _counting_loads(
                    s: Any,
                    *args: Any,
                    _sink: list[Any] = loads_inputs,
                    _orig: Any = orig_loads,
                    **kwargs: Any,
                ) -> Any:
                    _sink.append(s)
                    return _orig(s, *args, **kwargs)

                try:
                    with tempfile.TemporaryDirectory() as tmp:
                        target = Path(tmp) / f"img.{fmt}"
                        with mock.patch.object(agximg.json, "loads", side_effect=_counting_loads):
                            ok, method, meta = agximg._download_via_cdp(
                                "c_test12345",
                                target,
                                timeout=10,
                                proxy_url=f"http://127.0.0.1:{port}",
                            )
                        self.assertTrue(ok, meta)
                        self.assertEqual(method, "cdp-proxy-blob-fetch")
                        # Confirm the data URL payload was parsed only once (HTTP JSON envelope)
                        payload_parses = [
                            x
                            for x in loads_inputs
                            if (isinstance(x, (bytes, bytearray)) and b"data:image/" in x)
                            or (isinstance(x, str) and "data:image/" in x)
                        ]
                        self.assertEqual(len(payload_parses), 1)
                        self.assertEqual(target.read_bytes(), payload)
                        expected_sha = hashlib.sha256(payload).hexdigest()
                        self.assertEqual(meta["sha256"], expected_sha)
                        self.assertEqual(meta["format"], fmt)
                        self.assertEqual(meta["width"], w)
                        self.assertEqual(meta["height"], h)
                        self.assertIsNone(meta["canvas_width"])
                        self.assertIsNone(meta["canvas_height"])

                        sidecar = Path(tmp) / f"img.{fmt}.meta.json"
                        self.assertTrue(sidecar.is_file())
                        sidecar_data = orig_loads(sidecar.read_text(encoding="utf-8"))
                        for key in (
                            "ok",
                            "conversation_id",
                            "conversation_id_normalized",
                            "conversation_url",
                            "output",
                            "download_method",
                            "blob_url",
                            "format",
                            "bytes",
                            "width",
                            "height",
                            "canvas_width",
                            "canvas_height",
                            "source_img_natural_width",
                            "source_img_natural_height",
                            "sha256",
                            "click_log",
                            "warnings",
                            "elapsed_seconds",
                            "elapsed",
                            "created_at",
                        ):
                            self.assertIn(key, sidecar_data)
                finally:
                    server.shutdown()
                    server.server_close()

    def test_direct_blob_fetch_falls_back_to_in_tab_canvas(self) -> None:
        png = self._make_png(40, 30)
        canvas_data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        webp_data_url = "data:image/webp;base64," + base64.b64encode(
            self._make_webp(40, 30)
        ).decode("ascii")
        blob_url = "blob:https://gemini.google.com/12345678-1234-1234-1234-1234567890ab"

        failure_cases: list[tuple[str, Any]] = [
            ("error-prefix", "ERR:TypeError: Failed to fetch"),
            ("non-string-promise-placeholder", {}),
            ("corrupted-base64", "data:image/png;base64,!!!not-valid-base64!!!"),
            ("webp-payload", webp_data_url),
        ]
        for label, bad_fetch_value in failure_cases:
            with self.subTest(case=label):
                server, state = self._start_mock_cdp_server(
                    blob_url=blob_url,
                    img_w=40,
                    img_h=30,
                    fetch_response=bad_fetch_value,
                    intab_canvas_response=canvas_data_url,
                )
                port = server.server_address[1]
                try:
                    with tempfile.TemporaryDirectory() as tmp:
                        target = Path(tmp) / f"fallback-{label}.png"
                        ok, method, meta = agximg._download_via_cdp(
                            "c_fallback123",
                            target,
                            timeout=10,
                            proxy_url=f"http://127.0.0.1:{port}",
                        )
                        self.assertTrue(ok, meta)
                        self.assertEqual(method, "cdp-proxy-blob-canvas")
                        # Still only 1 tab opened!
                        self.assertEqual(len(state["new_calls"]), 1)
                        self.assertEqual(state["close_calls"], ["/close?target=tab-1"])
                        self.assertEqual(target.read_bytes(), png)
                        self.assertEqual(meta["canvas_width"], 40)
                        self.assertEqual(meta["canvas_height"], 30)
                        self.assertTrue(
                            any("fallback to in-tab canvas" in w for w in meta["warnings"])
                        )
                finally:
                    server.shutdown()
                    server.server_close()

    def test_in_tab_canvas_failure_falls_back_to_second_tab_canvas(self) -> None:
        png = self._make_png(50, 40)
        b64 = base64.b64encode(png).decode("ascii")
        legacy_payload = json.dumps({"width": 50, "height": 40, "mime": "image/png", "base64": b64})
        blob_url = "blob:https://gemini.google.com/99999999-8888-7777-6666-555555555555"
        server, state = self._start_mock_cdp_server(
            blob_url=blob_url,
            img_w=50,
            img_h=40,
            fetch_response="ERR:fetch-blocked",
            intab_canvas_response="ERR:SecurityError",
            second_tab_canvas_response=legacy_payload,
        )
        port = server.server_address[1]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "legacy-fallback.png"
                ok, method, meta = agximg._download_via_cdp(
                    "c_legacy123",
                    target,
                    timeout=10,
                    proxy_url=f"http://127.0.0.1:{port}",
                )
                self.assertTrue(ok, meta)
                self.assertEqual(method, "cdp-proxy-blob-canvas")
                self.assertEqual(len(state["new_calls"]), 2)
                self.assertEqual(state["new_calls"][1], blob_url)
                # Both tabs created by the script are closed in finally
                self.assertEqual(
                    state["close_calls"],
                    ["/close?target=tab-2", "/close?target=tab-1"],
                )
                self.assertEqual(target.read_bytes(), png)
                self.assertEqual(meta["canvas_width"], 50)
                self.assertEqual(meta["canvas_height"], 40)
                self.assertEqual(len(meta["warnings"]), 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_cdp_http_reconnects_after_server_drops_idle_keepalive_socket(self) -> None:
        """Verify _cdp_http recovers cleanly when the server drops a reused keep-alive socket."""
        client_ports: list[int] = []

        class _DropAfterFirstHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                client_ports.append(self.client_address[1])
                body = json.dumps(
                    {"status": "ok", "connected": True, "n": len(client_ports)}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                # Advertise keep-alive on the first response, then immediately close the socket
                # so the client's next write on the reused socket hits RemoteDisconnected / reset.
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                if len(client_ports) == 1:
                    self.close_connection = True

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _DropAfterFirstHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with agximg._CdpHttpSession(base) as session:
                first = agximg._cdp_http(base, "GET", "/health", timeout=5, session=session)
                self.assertEqual(first["status"], "ok")
                self.assertEqual(first["n"], 1)

                # Second request hits the closed keep-alive socket and must auto-reconnect once.
                second = agximg._cdp_http(base, "GET", "/health", timeout=5, session=session)
                self.assertEqual(second["status"], "ok")
                self.assertEqual(second["n"], 2)
                self.assertEqual(len(client_ports), 2)
                self.assertNotEqual(client_ports[0], client_ports[1])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
