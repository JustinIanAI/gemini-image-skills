"""Security tests for output filename and sidecar path containment (CWE-22)."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _shared import paths as _paths
else:
    _skills_dir = str(Path(__file__).resolve().parents[1] / "skills")
    if _skills_dir not in sys.path:
        sys.path.insert(0, _skills_dir)
    _paths = importlib.import_module("_shared.paths")

REPO_ROOT = Path(__file__).resolve().parents[1]
ensure_safe_sidecar_path = _paths.ensure_safe_sidecar_path
resolve_safe_output_path = _paths.resolve_safe_output_path


class TestSafeOutputPaths(unittest.TestCase):
    def test_valid_names_and_default_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            p1 = resolve_safe_output_path(out_dir, "poster.png", ".png")
            self.assertEqual(p1, (out_dir / "poster.png").resolve())

            p2 = resolve_safe_output_path(out_dir, "diagram", ".jpg")
            self.assertEqual(p2, (out_dir / "diagram.jpg").resolve())

            sidecar = ensure_safe_sidecar_path(out_dir, p2)
            self.assertEqual(sidecar, (out_dir / "diagram.jpg.meta.json").resolve())

    def test_rejects_traversal_separators_drives_and_null_bytes(self) -> None:
        bad_names = [
            "",
            " ",
            " leading.png",
            "trailing.png ",
            ".",
            "..",
            "../escaped.png",
            "..\\escaped.png",
            "sub/dir.png",
            "sub\\dir.png",
            "/tmp/escaped.png",
            "C:escaped.png",
            "D:\\escaped.png",
            "bad\x00name.png",
            "bad\nname.png",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            for name in bad_names:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    resolve_safe_output_path(out_dir, name, ".png")

    def test_rejects_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "allowed_out"
            out_dir.mkdir()
            outside = root / "outside.png"
            outside.write_bytes(b"original")
            symlink_target = out_dir / "link.png"
            symlink_target.symlink_to(outside)

            with self.assertRaises(ValueError):
                resolve_safe_output_path(out_dir, "link.png", ".png")

            # Also verify sidecar symlink escape is rejected
            real_img = out_dir / "good.png"
            real_img.write_bytes(b"img")
            outside_meta = root / "outside.meta.json"
            (out_dir / "good.png.meta.json").symlink_to(outside_meta)
            with self.assertRaises(ValueError):
                ensure_safe_sidecar_path(out_dir, real_img)

    def test_cli_commands_reject_traversal_before_creating_files(self) -> None:
        agx = str(REPO_ROOT / "skills/agx-gemini-image/scripts/agximg.py")
        gpt = str(REPO_ROOT / "skills/imagine-agy/scripts/gptimg.py")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allowed_out = root / "allowed_out"
            stub_bin = root / "bin"
            stub_bin.mkdir()
            stub_agy = stub_bin / "agy"
            stub_agy.write_text("#!/bin/sh\necho SHOULD_NOT_RUN\nexit 0\n", encoding="utf-8")
            stub_agy.chmod(0o755)

            # 1. agximg.py download
            proc_dl = subprocess.run(
                [
                    sys.executable,
                    agx,
                    "download",
                    "--conversation",
                    "c_inertcanary01",
                    "--out",
                    str(allowed_out),
                    "--name",
                    "../escaped_agx_canary.png",
                    "--proxy",
                    "http://127.0.0.1:9",
                    "--timeout",
                    "5",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertNotEqual(proc_dl.returncode, 0)
            self.assertFalse((root / "escaped_agx_canary.png").exists())
            self.assertFalse((root / "escaped_agx_canary.png.meta.json").exists())
            self.assertFalse(allowed_out.exists())

            # 2. agximg.py generate
            proc_gen = subprocess.run(
                [
                    sys.executable,
                    agx,
                    "generate",
                    "--template",
                    "infographic-engine",
                    "--prompt",
                    "inert path traversal test",
                    "--out",
                    str(allowed_out),
                    "--name",
                    "../escaped_agx_gen.jpg",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertNotEqual(proc_gen.returncode, 0)
            self.assertFalse((root / "escaped_agx_gen.jpg").exists())
            self.assertFalse(allowed_out.exists())

            # 3. gptimg.py generate
            env = dict(os.environ)
            env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"
            proc_gpt = subprocess.run(
                [
                    sys.executable,
                    gpt,
                    "generate",
                    "--template",
                    "infographic-engine",
                    "--prompt",
                    "inert path traversal verification",
                    "--out",
                    str(allowed_out),
                    "--name",
                    "../escaped_gpt_canary.jpg",
                    "--timeout",
                    "15",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertNotEqual(proc_gpt.returncode, 0)
            self.assertFalse((root / "escaped_gpt_canary.jpg").exists())
            self.assertFalse((root / "escaped_gpt_canary.jpg.meta.json").exists())
            self.assertFalse(allowed_out.exists())


if __name__ == "__main__":
    unittest.main()
