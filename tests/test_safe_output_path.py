from __future__ import annotations

import base64
import http.server
import importlib.util
import json
import os
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
AGXIMG_PATH = REPO_ROOT / "skills" / "agx-gemini-image" / "scripts" / "agximg.py"
GPTIMG_PATH = REPO_ROOT / "skills" / "imagine-agy" / "scripts" / "gptimg.py"

# Valid 1x1 PNG bytes for mock download / stub agy verification
PNG_1X1_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agximg = _load_module("agximg", AGXIMG_PATH)
gptimg = _load_module("gptimg", GPTIMG_PATH)


class ResolveSafeOutputPathTests(unittest.TestCase):
    MODULES = (("agximg", agximg), ("gptimg", gptimg))

    def test_valid_filenames_with_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "allowed_out"
            out_dir.mkdir()
            for mod_name, mod in self.MODULES:
                with self.subTest(module=mod_name):
                    target = mod.resolve_safe_output_path(out_dir, "poster.png", ".png")
                    self.assertEqual(target, (out_dir / "poster.png").resolve())
                    sidecar = mod.ensure_safe_sidecar_path(out_dir, target)
                    self.assertEqual(sidecar, (out_dir / "poster.png.meta.json").resolve())

    def test_valid_filenames_missing_suffix_appends_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "allowed_out"
            out_dir.mkdir()
            for mod_name, mod in self.MODULES:
                with self.subTest(module=mod_name, ext=".png"):
                    target = mod.resolve_safe_output_path(out_dir, "diagram", ".png")
                    self.assertEqual(target, (out_dir / "diagram.png").resolve())
                with self.subTest(module=mod_name, ext=".jpg"):
                    target = mod.resolve_safe_output_path(out_dir, "diagram", ".jpg")
                    self.assertEqual(target, (out_dir / "diagram.jpg").resolve())

    def test_rejects_traversal_separators_absolute_and_special_names(self) -> None:
        bad_names = [
            "",
            "   ",
            ".",
            "..",
            "../escaped.png",
            "../../etc/passwd",
            "sub/dir.png",
            "sub\\dir.png",
            "/abs/path.png",
            "\\abs\\path.png",
            "C:escaped.png",
            "C:\\escaped.png",
            "null\x00byte.png",
            "foo/..",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "allowed_out"
            out_dir.mkdir()
            for mod_name, mod in self.MODULES:
                for bad in bad_names:
                    with self.subTest(module=mod_name, bad=bad):
                        with self.assertRaises(ValueError):
                            mod.resolve_safe_output_path(out_dir, bad, ".png")

    def test_symlinked_output_directory_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            real_out = tmp_path / "real_out"
            real_out.mkdir()
            link_out = tmp_path / "link_out"
            link_out.symlink_to(real_out, target_is_directory=True)
            for mod_name, mod in self.MODULES:
                with self.subTest(module=mod_name):
                    target = mod.resolve_safe_output_path(link_out, "banner", ".jpg")
                    self.assertEqual(target, (real_out / "banner.jpg").resolve())
                    self.assertTrue(target.is_relative_to(real_out.resolve()))
                    sidecar = mod.ensure_safe_sidecar_path(link_out, target)
                    self.assertEqual(sidecar, (real_out / "banner.jpg.meta.json").resolve())

    def test_rejects_symlink_target_escaping_output_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "allowed_out"
            out_dir.mkdir()
            outside = tmp_path / "outside.png"
            (out_dir / "escape.png").symlink_to(outside)
            for mod_name, mod in self.MODULES:
                with self.subTest(module=mod_name):
                    with self.assertRaises(ValueError):
                        mod.resolve_safe_output_path(out_dir, "escape.png", ".png")

    def test_rejects_symlink_sidecar_escaping_output_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "allowed_out"
            out_dir.mkdir()
            outside_meta = tmp_path / "outside.meta.json"
            (out_dir / "safe.png.meta.json").symlink_to(outside_meta)
            for mod_name, mod in self.MODULES:
                with self.subTest(module=mod_name):
                    target = mod.resolve_safe_output_path(out_dir, "safe.png", ".png")
                    with self.assertRaises(ValueError):
                        mod.ensure_safe_sidecar_path(out_dir, target)


class CliRejectionTests(unittest.TestCase):
    def test_agximg_download_rejects_invalid_names_before_contacting_proxy(self) -> None:
        requests_seen: list[str] = []

        class RecordingHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                requests_seen.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format: str, *args: Any) -> None:
                pass

        with socketserver.TCPServer(("127.0.0.1", 0), RecordingHandler) as httpd:
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    run_dir = Path(tmp)
                    out_dir = run_dir / "allowed_out"
                    for bad in (
                        "../escaped_agx.png",
                        "/tmp/escaped_agx.png",
                        "sub/dir.png",
                        "",
                        "..",
                    ):
                        with self.subTest(bad=bad):
                            proc = subprocess.run(
                                [
                                    sys.executable,
                                    str(AGXIMG_PATH),
                                    "download",
                                    "--conversation",
                                    "c_inertcanary01",
                                    "--out",
                                    str(out_dir),
                                    "--name",
                                    bad,
                                    "--proxy",
                                    f"http://127.0.0.1:{port}",
                                    "--timeout",
                                    "5",
                                ],
                                capture_output=True,
                                text=True,
                                check=False,
                            )
                            self.assertNotEqual(proc.returncode, 0)
                            self.assertIn("无效输出文件名", proc.stderr)
                    self.assertEqual(requests_seen, [])
                    self.assertFalse(out_dir.exists())
                    self.assertEqual(list(run_dir.iterdir()), [])
            finally:
                httpd.shutdown()

    def test_agximg_generate_rejects_invalid_names_before_invoking_agx_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            out_dir = run_dir / "allowed_out"
            for bad in ("../escaped_agx.jpg", "/tmp/escaped_agx.jpg", "sub/dir.jpg", "", ".."):
                with self.subTest(bad=bad):
                    proc = subprocess.run(
                        [
                            sys.executable,
                            str(AGXIMG_PATH),
                            "generate",
                            "--template",
                            "infographic-engine",
                            "--prompt",
                            "inert path traversal test",
                            "--out",
                            str(out_dir),
                            "--name",
                            bad,
                            "--timeout",
                            "5",
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn("无效输出文件名", proc.stderr)
            self.assertFalse(out_dir.exists())
            self.assertEqual(list(run_dir.iterdir()), [])

    def test_gptimg_generate_rejects_invalid_names_before_invoking_agy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            bin_dir = run_dir / "bin"
            bin_dir.mkdir()
            marker = run_dir / "agy_was_invoked"
            stub_agy = bin_dir / "agy"
            stub_agy.write_text(
                f"#!/usr/bin/env bash\ntouch {marker}\nexit 0\n",
                encoding="utf-8",
            )
            stub_agy.chmod(stub_agy.stat().st_mode | stat.S_IXUSR)

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
            out_dir = run_dir / "allowed_out"

            for bad in ("../escaped_gpt.jpg", "/tmp/escaped_gpt.jpg", "sub/dir.jpg", "", ".."):
                with self.subTest(bad=bad):
                    proc = subprocess.run(
                        [
                            sys.executable,
                            str(GPTIMG_PATH),
                            "generate",
                            "--template",
                            "infographic-engine",
                            "--prompt",
                            "inert path traversal test",
                            "--out",
                            str(out_dir),
                            "--name",
                            bad,
                            "--timeout",
                            "5",
                        ],
                        capture_output=True,
                        text=True,
                        env=env,
                        check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn("无效输出文件名", proc.stderr)
            self.assertFalse(marker.exists())
            self.assertFalse(out_dir.exists())

    def test_gptimg_generate_allows_valid_filename_inside_out_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            bin_dir = run_dir / "bin"
            bin_dir.mkdir()
            out_dir = run_dir / "allowed_out"
            expected_target = (out_dir / "valid_poster.jpg").resolve()

            stub_agy = bin_dir / "agy"
            stub_agy.write_text(
                "#!/usr/bin/env python3\n"
                "import base64, pathlib\n"
                f"pathlib.Path({str(expected_target)!r}).write_bytes(base64.b64decode({base64.b64encode(PNG_1X1_BYTES).decode()!r}))\n",
                encoding="utf-8",
            )
            stub_agy.chmod(stub_agy.stat().st_mode | stat.S_IXUSR)

            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(GPTIMG_PATH),
                    "generate",
                    "--template",
                    "infographic-engine",
                    "--prompt",
                    "valid poster test",
                    "--out",
                    str(out_dir),
                    "--name",
                    "valid_poster",
                    "--timeout",
                    "10",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(expected_target.is_file())
            sidecar = out_dir / "valid_poster.jpg.meta.json"
            self.assertTrue(sidecar.is_file())
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            self.assertTrue(meta["ok"])
            self.assertEqual(meta["output"], str(expected_target))


if __name__ == "__main__":
    unittest.main()
