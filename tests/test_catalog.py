"""Unit tests for skills/_shared/catalog.py and offline CLI parity."""

from __future__ import annotations

import argparse
import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

if TYPE_CHECKING:
    from _shared import catalog as _catalog
else:
    _skills_dir = str(Path(__file__).resolve().parents[1] / "skills")
    if _skills_dir not in sys.path:
        sys.path.insert(0, _skills_dir)
    _catalog = importlib.import_module("_shared.catalog")

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = _catalog.DEFAULT_REPO
_as_list = _catalog._as_list
_join_zh = _catalog._join_zh
load_library = _catalog.load_library
parse_template_doc = _catalog.parse_template_doc
repo_root = _catalog.repo_root
resolve_template_and_subtemplate = _catalog.resolve_template_and_subtemplate


class TestCatalogHelpers(unittest.TestCase):
    def test_default_repo_points_to_vendored_data(self) -> None:
        self.assertEqual(DEFAULT_REPO, (REPO_ROOT / "data").resolve())
        self.assertTrue((DEFAULT_REPO / "style-library.json").is_file())

    def test_repo_root_default_and_override(self) -> None:
        args = argparse.Namespace(repo=None)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AWESOME_GPT_IMAGE2_DIR", None)
            self.assertEqual(repo_root(args), DEFAULT_REPO)

        args_override = argparse.Namespace(repo=str(DEFAULT_REPO))
        self.assertEqual(repo_root(args_override), DEFAULT_REPO)

    def test_repo_root_missing_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            args = argparse.Namespace(repo=tmp)
            with self.assertRaises(SystemExit):
                repo_root(args)

    def test_load_library_has_22_templates_and_cases(self) -> None:
        lib, cases = load_library(DEFAULT_REPO)
        self.assertEqual(len(lib["templates"]), 22)
        self.assertGreater(len(cases), 500)

    def test_parse_template_doc_recovers_unclosed_fence(self) -> None:
        docs = parse_template_doc(DEFAULT_REPO)
        self.assertIn("tpl-poster", docs)
        poster_blocks = docs["tpl-poster"]["blocks"]
        self.assertGreaterEqual(len(poster_blocks), 2)
        self.assertTrue(any(not b["fence_closed"] for b in poster_blocks))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "docs").mkdir()
            (root / "docs" / "templates.md").write_text(
                '<a name="tpl-demo"></a>\n'
                "### Demo\n"
                "**First Block**\n"
                "```text\n"
                "unclosed body line\n"
                "**Second Block**\n"
                "```json\n"
                '{"ok": true}\n'
                "```\n",
                encoding="utf-8",
            )
            parsed = parse_template_doc(root / "data")
            blocks = parsed["tpl-demo"]["blocks"]
            self.assertEqual(len(blocks), 2)
            self.assertEqual(blocks[0]["title"], "First Block")
            self.assertFalse(blocks[0]["fence_closed"])
            self.assertEqual(blocks[1]["title"], "Second Block")
            self.assertTrue(blocks[1]["fence_closed"])

    def test_as_list_and_join_zh(self) -> None:
        self.assertEqual(_as_list("hello"), ["hello"])
        self.assertEqual(_as_list("   "), [])
        self.assertEqual(_as_list(["a", 2]), ["a", "2"])
        self.assertEqual(_as_list(None), [])
        self.assertEqual(_join_zh("raw"), "raw")
        self.assertEqual(_join_zh(["甲", "乙"]), "甲；乙")
        self.assertEqual(_join_zh(["a", "b"], "; "), "a; b")

    def test_resolve_template_and_subtemplate(self) -> None:
        t, sub = resolve_template_and_subtemplate(DEFAULT_REPO, "infographic-engine", None)
        self.assertEqual(t["id"], "infographic-engine")
        self.assertIsNone(sub)

        _, sub_by_idx = resolve_template_and_subtemplate(DEFAULT_REPO, "infographic-engine", "1")
        self.assertIsNotNone(sub_by_idx)

        _, sub_by_name = resolve_template_and_subtemplate(
            DEFAULT_REPO, "infographic-engine", "json"
        )
        self.assertIsNotNone(sub_by_name)
        assert sub_by_name is not None
        self.assertIn("json", sub_by_name.lower())

        with self.assertRaises(SystemExit) as ctx_unknown:
            resolve_template_and_subtemplate(
                DEFAULT_REPO,
                "no-such-template",
                None,
                unknown_template_hint="用 `list` 或 `recommend` 查看",
            )
        self.assertIn("recommend", str(ctx_unknown.exception))

        with self.assertRaises(SystemExit) as ctx_sub:
            resolve_template_and_subtemplate(
                DEFAULT_REPO, "infographic-engine", "nonexistent-subtemplate-xyz"
            )
        self.assertIn("没有子模板", str(ctx_sub.exception))

    def test_cli_runs_from_external_cwd(self) -> None:
        agx = str(REPO_ROOT / "skills/agx-gemini-image/scripts/agximg.py")
        gpt = str(REPO_ROOT / "skills/imagine-agy/scripts/gptimg.py")
        for script in (agx, gpt):
            proc = subprocess.run(
                [sys.executable, script, "list"],
                cwd="/tmp",
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("infographic-engine", proc.stdout)


if __name__ == "__main__":
    unittest.main()
