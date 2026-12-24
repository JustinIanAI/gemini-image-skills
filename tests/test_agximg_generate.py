import argparse
import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
AGXIMG_PATH = REPO_ROOT / "skills" / "agx-gemini-image" / "scripts" / "agximg.py"


def _load_agximg():
    spec = importlib.util.spec_from_file_location("agximg", AGXIMG_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_generate_args(out_dir: pathlib.Path, **overrides) -> argparse.Namespace:
    defaults = {
        "repo": str(REPO_ROOT / "data"),
        "template": "infographic-engine",
        "subtemplate": None,
        "prompt": "A clean architectural infographic",
        "prompt_file": None,
        "intent": None,
        "aspect": "9:16",
        "dry_run": False,
        "name": "test-output.png",
        "out": str(out_dir),
        "model": "hydrogen",
        "effort": "low",
        "transport": "http",
        "feature_mode": "remy",
        "timeout": 60,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


class TestAgximgGenerate(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.agximg = _load_agximg()

    def test_legacy_agent_browser_helper_removed(self) -> None:
        self.assertFalse(hasattr(self.agximg, "_download_via_agent_browser_legacy"))

    def test_generate_cdp_failure_reports_error_and_writes_meta(self) -> None:
        fake_agx_cli = types.ModuleType("agx_cli")
        fake_agx_cli.load_state = lambda: {"state": "ok"}
        fake_agx_cli.load_cookie = lambda: "SID=fake; __Secure-1PSID=fake"

        def fake_stream_gemini_turn(prompt, state, cookie, *, on_frame=None, **kwargs):
            if on_frame:
                on_frame(
                    {},
                    {
                        "conversationId": "c_abc123def456",
                        "servingUrl": "https://lh3.googleusercontent.com/gg-dl/fake_img_token",
                    },
                )
            return {"modelAttributionName": "gemini-test", "text": "Generated image"}

        fake_agx_cli.stream_gemini_turn = fake_stream_gemini_turn

        cdp_error = "cdp-proxy 不可用 (http://localhost:3456): connection refused"

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp)
            args = _make_generate_args(out_dir)
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(sys.modules, {"agx_cli": fake_agx_cli}))
                mock_cdp = stack.enter_context(
                    mock.patch.object(
                        self.agximg,
                        "_download_via_cdp",
                        return_value=(False, cdp_error, {}),
                    )
                )
                stack.enter_context(contextlib.redirect_stdout(stdout_buf))
                stack.enter_context(contextlib.redirect_stderr(stderr_buf))
                rc = self.agximg.cmd_generate(args)

            self.assertEqual(rc, 1)
            mock_cdp.assert_called_once()

            stderr_text = stderr_buf.getvalue()
            self.assertIn("cdp-proxy 下载失败", stderr_text)
            self.assertIn(cdp_error, stderr_text)
            self.assertIn("c_abc123def456", stderr_text)
            self.assertNotIn("agent-browser", stderr_text)

            sidecar = out_dir / "test-output.png.meta.json"
            self.assertTrue(sidecar.is_file())
            meta = json.loads(sidecar.read_text(encoding="utf-8"))

            expected_keys = {
                "ok",
                "template_id",
                "template_title",
                "template_anchor",
                "subtemplate",
                "repo",
                "intent",
                "prompt",
                "aspect",
                "output",
                "model",
                "elapsed_seconds",
                "serving_url",
                "image_metadata",
                "download_method",
                "download_ok",
                "download_errors",
                "image",
                "agx_summary_text",
                "created_at",
            }
            self.assertEqual(set(meta.keys()), expected_keys)
            self.assertFalse(meta["ok"])
            self.assertFalse(meta["download_ok"])
            self.assertEqual(meta["download_method"], "not-attempted")
            self.assertEqual(meta["download_errors"], [f"cdp-proxy: {cdp_error}"])
            self.assertEqual(
                meta["serving_url"],
                "https://lh3.googleusercontent.com/gg-dl/fake_img_token",
            )

    def test_generate_missing_conversation_id_preserves_warning(self) -> None:
        fake_agx_cli = types.ModuleType("agx_cli")
        fake_agx_cli.load_state = lambda: {"state": "ok"}
        fake_agx_cli.load_cookie = lambda: "SID=fake"

        def fake_stream_gemini_turn(prompt, state, cookie, *, on_frame=None, **kwargs):
            if on_frame:
                on_frame(
                    {},
                    {"servingUrl": "https://lh3.googleusercontent.com/gg-dl/no_conv_token"},
                )
            return {"modelAttributionName": "gemini-test", "text": "Generated"}

        fake_agx_cli.stream_gemini_turn = fake_stream_gemini_turn

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp)
            args = _make_generate_args(out_dir)
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(sys.modules, {"agx_cli": fake_agx_cli}))
                mock_cdp = stack.enter_context(mock.patch.object(self.agximg, "_download_via_cdp"))
                stack.enter_context(contextlib.redirect_stdout(stdout_buf))
                stack.enter_context(contextlib.redirect_stderr(stderr_buf))
                rc = self.agximg.cmd_generate(args)

            self.assertEqual(rc, 1)
            mock_cdp.assert_not_called()
            self.assertIn("未提取到 conversationId", stderr_buf.getvalue())

            sidecar = out_dir / "test-output.png.meta.json"
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            self.assertFalse(meta["ok"])
            self.assertFalse(meta["download_ok"])
            self.assertEqual(meta["download_method"], "not-attempted")
            self.assertEqual(
                meta["download_errors"],
                ["未从 agx 响应提取到 conversationId，无法走 cdp-proxy 下载路径"],
            )

    def test_generate_dry_run_skips_agx_and_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp)
            args = _make_generate_args(out_dir, dry_run=True)
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()

            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                rc = self.agximg.cmd_generate(args)

            self.assertEqual(rc, 0)
            self.assertIn("[dry-run] template: infographic-engine", stdout_buf.getvalue())
            self.assertEqual(list(out_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
