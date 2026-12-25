"""Unit tests for skills/_shared/catalog.py and offline CLI parity."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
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
EXAMPLE_CASE_FIELDS = _catalog.EXAMPLE_CASE_FIELDS
_as_list = _catalog._as_list
_join_zh = _catalog._join_zh
build_example_cases_data = _catalog.build_example_cases_data
load_cases = _catalog.load_cases
load_example_cases = _catalog.load_example_cases
load_library = _catalog.load_library
load_templates = _catalog.load_templates
parse_template_doc = _catalog.parse_template_doc
repo_root = _catalog.repo_root
resolve_template_and_subtemplate = _catalog.resolve_template_and_subtemplate
write_example_cases_index = _catalog.write_example_cases_index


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


class TestLazyCasesLoading(unittest.TestCase):
    AGX = str(REPO_ROOT / "skills/agx-gemini-image/scripts/agximg.py")
    GPT = str(REPO_ROOT / "skills/imagine-agy/scripts/gptimg.py")

    def _copy_repo_tree(
        self,
        tmp: str,
        *,
        include_cases: bool = True,
        include_example_cases: bool = True,
    ) -> Path:
        root = Path(tmp)
        data_dir = root / "data"
        docs_dir = root / "docs"
        data_dir.mkdir()
        docs_dir.mkdir()
        shutil.copy2(DEFAULT_REPO / "style-library.json", data_dir / "style-library.json")
        shutil.copy2(REPO_ROOT / "docs" / "templates.md", docs_dir / "templates.md")
        if include_cases:
            shutil.copy2(DEFAULT_REPO / "cases.json", data_dir / "cases.json")
        if include_example_cases:
            shutil.copy2(DEFAULT_REPO / "example-cases.json", data_dir / "example-cases.json")
        return data_dir

    def _run_cli(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, script, *args],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def test_vendored_example_cases_matches_style_library_and_cases(self) -> None:
        index_path = DEFAULT_REPO / "example-cases.json"
        self.assertTrue(index_path.is_file(), "data/example-cases.json must exist")

        actual = json.loads(index_path.read_text(encoding="utf-8"))
        expected = build_example_cases_data(DEFAULT_REPO)
        self.assertEqual(actual, expected)

        lib = load_templates(DEFAULT_REPO)
        all_cases = {c["id"]: c for c in load_cases(DEFAULT_REPO)}
        referenced_ids = {cid for t in lib["templates"] for cid in (t.get("exampleCases") or [])}
        actual_cases = actual["cases"]
        self.assertEqual(len(actual_cases), len(referenced_ids))
        self.assertEqual({c["id"] for c in actual_cases}, referenced_ids)
        for c in actual_cases:
            self.assertEqual(tuple(c.keys()), EXAMPLE_CASE_FIELDS)
            source = all_cases[c["id"]]
            for field in EXAMPLE_CASE_FIELDS:
                self.assertEqual(c[field], source.get(field))

    def test_template_only_commands_succeed_without_cases_or_with_unreadable_sentinel(self) -> None:
        for mode in ("absent", "sentinel"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                data_dir = self._copy_repo_tree(
                    tmp, include_cases=False, include_example_cases=False
                )
                if mode == "sentinel":
                    # Replace both case files with corrupt/unparseable sentinels to prove zero reads.
                    (data_dir / "cases.json").write_text("{CORRUPT_SENTINEL", encoding="utf-8")
                    (data_dir / "example-cases.json").write_text(
                        "{CORRUPT_SENTINEL", encoding="utf-8"
                    )

                commands = [
                    (self.AGX, ["--repo", str(data_dir), "list"]),
                    (
                        self.AGX,
                        [
                            "--repo",
                            str(data_dir),
                            "show",
                            "infographic-engine",
                            "--case-limit",
                            "0",
                        ],
                    ),
                    (
                        self.AGX,
                        [
                            "--repo",
                            str(data_dir),
                            "generate",
                            "--template",
                            "infographic-engine",
                            "--prompt",
                            "test diagram",
                            "--aspect",
                            "9:16",
                            "--dry-run",
                        ],
                    ),
                    (self.GPT, ["--repo", str(data_dir), "list"]),
                    (
                        self.GPT,
                        [
                            "--repo",
                            str(data_dir),
                            "show",
                            "poster-layout-system",
                            "--case-limit",
                            "0",
                        ],
                    ),
                ]
                for script, cli_args in commands:
                    proc = self._run_cli(script, *cli_args)
                    self.assertEqual(
                        proc.returncode,
                        0,
                        f"Command failed ({script} {cli_args}): {proc.stderr}",
                    )

    def test_example_cases_index_matches_cases_fallback_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_with:
            with tempfile.TemporaryDirectory() as tmp_without:
                repo_with = self._copy_repo_tree(
                    tmp_with, include_cases=True, include_example_cases=True
                )
                # Ensure example-cases.json is strictly newer than cases.json and corrupt cases.json
                # in repo_with to prove the index is actually used instead of cases.json.
                (repo_with / "cases.json").write_text("{UNREADABLE_IF_USED", encoding="utf-8")
                now_ns = (repo_with / "cases.json").stat().st_mtime_ns + 5_000_000_000
                os.utime(repo_with / "example-cases.json", ns=(now_ns, now_ns))

                repo_without = self._copy_repo_tree(
                    tmp_without, include_cases=True, include_example_cases=False
                )

                cases_to_compare = [
                    (self.AGX, ["recommend", "生成一张城市生态系统图谱信息图"]),
                    (self.AGX, ["recommend", "生成一张城市生态系统图谱信息图", "--json"]),
                    (self.AGX, ["search", "海报 字体"]),
                    (self.AGX, ["search", "海报 字体", "--json"]),
                    (self.AGX, ["show", "infographic-engine"]),
                    (self.AGX, ["show", "infographic-engine", "--json"]),
                    (self.GPT, ["show", "poster-layout-system"]),
                ]
                for script, cli_args in cases_to_compare:
                    with self.subTest(script=Path(script).name, args=cli_args):
                        proc_with = self._run_cli(script, "--repo", str(repo_with), *cli_args)
                        proc_without = self._run_cli(script, "--repo", str(repo_without), *cli_args)
                        self.assertEqual(proc_with.returncode, 0, proc_with.stderr)
                        self.assertEqual(proc_without.returncode, 0, proc_without.stderr)
                        self.assertEqual(proc_with.stdout, proc_without.stdout)

    def test_load_example_cases_fallback_on_stale_or_malformed_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = self._copy_repo_tree(tmp, include_cases=True, include_example_cases=True)
            index_path = data_dir / "example-cases.json"
            cases_path = data_dir / "cases.json"
            style_path = data_dir / "style-library.json"

            # Anchor synthetic timestamps in the past so write_example_cases_index() at the end
            # naturally writes a newer mtime than both dependencies even on a fresh checkout.
            base_ns = time.time_ns() - 60_000_000_000
            os.utime(cases_path, ns=(base_ns, base_ns))
            os.utime(style_path, ns=(base_ns, base_ns))

            # Fresh index returns 34 cases.
            fresh_ns = base_ns + 1_000_000
            os.utime(index_path, ns=(fresh_ns, fresh_ns))
            self.assertEqual(len(load_example_cases(data_dir)), 34)

            # Small checkout-order mtime skew (style-library.json 50ms newer) still uses slim index.
            skew_ns = fresh_ns + 50_000_000
            os.utime(style_path, ns=(skew_ns, skew_ns))
            self.assertEqual(len(load_example_cases(data_dir)), 34)

            # Significantly newer cases.json triggers fallback to full cases.json (546 cases).
            newer_ns = fresh_ns + 5_000_000_000
            os.utime(cases_path, ns=(newer_ns, newer_ns))
            self.assertGreater(len(load_example_cases(data_dir)), 500)

            # Restore fresh index, then make style-library.json significantly newer -> fallback.
            restored_ns = newer_ns + 5_000_000_000
            os.utime(index_path, ns=(restored_ns, restored_ns))
            self.assertEqual(len(load_example_cases(data_dir)), 34)
            os.utime(style_path, ns=(restored_ns + 5_000_000_000, restored_ns + 5_000_000_000))
            self.assertGreater(len(load_example_cases(data_dir)), 500)

            # Malformed JSON triggers fallback even when mtime is newer.
            index_path.write_text("{not valid json", encoding="utf-8")
            newest_ns = style_path.stat().st_mtime_ns + 5_000_000_000
            os.utime(index_path, ns=(newest_ns, newest_ns))
            self.assertGreater(len(load_example_cases(data_dir)), 500)

            # Invalid schema triggers fallback even when mtime is newer.
            index_path.write_text('{"cases": "not-a-list"}', encoding="utf-8")
            os.utime(index_path, ns=(newest_ns + 1_000_000, newest_ns + 1_000_000))
            self.assertGreater(len(load_example_cases(data_dir)), 500)

            # Rebuild helper restores valid 34-case index.
            write_example_cases_index(data_dir)
            self.assertEqual(len(load_example_cases(data_dir)), 34)

    def test_gptimg_search_still_finds_unreferenced_cases(self) -> None:
        example_ids = {c["id"] for c in load_example_cases(DEFAULT_REPO)}
        all_cases = load_cases(DEFAULT_REPO)
        unreferenced = next(c for c in all_cases if c["id"] not in example_ids and c.get("title"))
        proc = self._run_cli(self.GPT, "search", str(unreferenced["id"]), "--limit", "50")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"case {unreferenced['id']}", proc.stdout)


if __name__ == "__main__":
    unittest.main()
