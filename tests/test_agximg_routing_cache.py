"""Unit and regression tests for agximg routing optimizations and disk index cache."""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS_DIR = str(REPO_ROOT / "skills" / "agx-gemini-image" / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

agximg = importlib.import_module("agximg")

REPRESENTATIVE_QUERIES = {
    "zh_infographic": "做一张关于AI Agent架构的科普信息图",
    "en_poster": "minimalist typography event poster for design conference",
    "mixed_ui": "SaaS analytics dashboard UI screenshot 仪表盘界面",
    "broad_multi": "做一个好看的产品宣传海报和配图",
    "zero_match": "zzzzzz qqqqqq xxxxxx",
}


def _copy_catalog(dst_root: Path) -> Path:
    data_dir = dst_root / "data"
    docs_dir = dst_root / "docs"
    data_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(agximg.DEFAULT_REPO / "style-library.json", data_dir / "style-library.json")
    shutil.copy2(agximg.DEFAULT_REPO / "cases.json", data_dir / "cases.json")
    shutil.copy2(
        agximg.DEFAULT_REPO.parent / "docs" / "templates.md",
        docs_dir / "templates.md",
    )
    return data_dir


class TestAgximgRoutingAndCache(unittest.TestCase):
    def test_cold_and_warm_equivalence(self) -> None:
        with tempfile.TemporaryDirectory() as cache_home:
            for name, query in REPRESENTATIVE_QUERIES.items():
                with self.subTest(query=name):
                    with mock.patch.dict(
                        os.environ,
                        {"XDG_CACHE_HOME": cache_home, "AGXIMG_NO_CACHE": "1"},
                        clear=False,
                    ):
                        cold = agximg._score_candidates(query, agximg.DEFAULT_REPO, 3)

                    with mock.patch.dict(
                        os.environ,
                        {"XDG_CACHE_HOME": cache_home, "AGXIMG_NO_CACHE": "0"},
                        clear=False,
                    ):
                        # First call populates cache; second call reads from cache.
                        first_cached = agximg._score_candidates(query, agximg.DEFAULT_REPO, 3)
                        warm = agximg._score_candidates(query, agximg.DEFAULT_REPO, 3)

                    self.assertEqual(cold, first_cached)
                    self.assertEqual(cold, warm)

    def test_deduplicating_localized_dicts_removes_only_spurious_en_zh_tokens(self) -> None:
        lib, cases = agximg.load_library(agximg.DEFAULT_REPO)
        cases_by_id = {cid: c for c in cases if isinstance(cid := c.get("id"), int)}
        profiles = agximg._build_template_profiles(lib, cases_by_id)
        self.assertEqual(len(profiles), 22)

        checked_fields = 0
        for p in profiles:
            t = p["template"]
            fields_by_label = {f["label"]: f["tokens"] for f in p["fields"]}
            for label, key in (("标题", "title"), ("描述", "description"), ("适用场景", "useWhen")):
                checked_fields += 1
                raw = t.get(key)
                old_tokens = agximg._tokenize(agximg._localized_all([raw, raw]))
                new_tokens = fields_by_label.get(label, set())
                # Zero tokens added by removing [v, v] wrapping.
                self.assertEqual(new_tokens - old_tokens, set())
                # Only literal 'en' and/or 'zh' dictionary keys are removed.
                removed = old_tokens - new_tokens
                self.assertTrue(removed <= {"en", "zh"}, f"{t['id']} {label} removed={removed}")
                # Neither 'en' nor 'zh' remains unless present in the localized text itself.
                plain_text_tokens = agximg._tokenize(agximg._localized_all(raw))
                for lang_tok in ("en", "zh"):
                    if lang_tok not in plain_text_tokens:
                        self.assertNotIn(lang_tok, new_tokens)
        self.assertEqual(checked_fields, 66)

    def test_en_zh_query_no_longer_matches_all_templates_with_spurious_noise(self) -> None:
        with mock.patch.dict(os.environ, {"AGXIMG_NO_CACHE": "1"}, clear=False):
            res_en = agximg._score_candidates("en", agximg.DEFAULT_REPO, 22)
            res_zh = agximg._score_candidates("zh", agximg.DEFAULT_REPO, 22)

        # Previously every single template matched 标题/描述/适用场景 with +12.0 noise.
        self.assertLess(len(res_en["candidates"]), 22)
        self.assertLess(len(res_zh["candidates"]), 22)
        for res in (res_en, res_zh):
            for cand in res["candidates"]:
                matched_fields = {r["field"] for r in cand["reasons"]}
                self.assertFalse(
                    {"标题", "描述", "适用场景"}.issubset(matched_fields),
                    f"Spurious en/zh match on {cand['id']}: {cand['reasons']}",
                )

    def test_warm_cache_hit_skips_index_rebuild_and_bounds_enrichment(self) -> None:
        with tempfile.TemporaryDirectory() as cache_home:
            query = REPRESENTATIVE_QUERIES["broad_multi"]
            with mock.patch.dict(
                os.environ,
                {"XDG_CACHE_HOME": cache_home, "AGXIMG_NO_CACHE": "0"},
                clear=False,
            ):
                # Warm up the cache.
                expected = agximg._score_candidates(query, agximg.DEFAULT_REPO, 3)

                with contextlib.ExitStack() as stack:
                    m_load = stack.enter_context(
                        mock.patch.object(agximg, "load_library", wraps=agximg.load_library)
                    )
                    m_prof = stack.enter_context(
                        mock.patch.object(
                            agximg,
                            "_build_template_profiles",
                            wraps=agximg._build_template_profiles,
                        )
                    )
                    m_idf = stack.enter_context(
                        mock.patch.object(agximg, "_compute_idf", wraps=agximg._compute_idf)
                    )
                    m_pick = stack.enter_context(
                        mock.patch.object(
                            agximg,
                            "pick_recommended_subtemplate",
                            wraps=agximg.pick_recommended_subtemplate,
                        )
                    )
                    m_aspect = stack.enter_context(
                        mock.patch.object(
                            agximg,
                            "template_default_aspect",
                            wraps=agximg.template_default_aspect,
                        )
                    )
                    warm = agximg._score_candidates(query, agximg.DEFAULT_REPO, 3)

                self.assertEqual(warm, expected)
                self.assertEqual(m_load.call_count, 0)
                self.assertEqual(m_prof.call_count, 0)
                self.assertEqual(m_idf.call_count, 0)
                self.assertLessEqual(m_pick.call_count, 3)
                self.assertLessEqual(m_aspect.call_count, 3)

    def test_zero_match_skips_doc_parsing_and_aspect_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as cache_home:
            with mock.patch.dict(
                os.environ,
                {"XDG_CACHE_HOME": cache_home, "AGXIMG_NO_CACHE": "0"},
                clear=False,
            ):
                with contextlib.ExitStack() as stack:
                    m_doc = stack.enter_context(
                        mock.patch.object(
                            agximg, "parse_template_doc", wraps=agximg.parse_template_doc
                        )
                    )
                    m_aspect = stack.enter_context(
                        mock.patch.object(
                            agximg, "load_aspect_defaults", wraps=agximg.load_aspect_defaults
                        )
                    )
                    res = agximg._score_candidates(
                        REPRESENTATIVE_QUERIES["zero_match"], agximg.DEFAULT_REPO, 3
                    )

                self.assertEqual(res["candidates"], [])
                self.assertEqual(m_doc.call_count, 0)
                self.assertEqual(m_aspect.call_count, 0)

    def test_cache_invalidation_on_style_library_and_cases_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_home = root / "cache"
            repo = _copy_catalog(root / "repo")

            with mock.patch.dict(
                os.environ,
                {"XDG_CACHE_HOME": str(cache_home), "AGXIMG_NO_CACHE": "0"},
                clear=False,
            ):
                # Populate cache.
                agximg._score_candidates("infographic", repo, 3)

                # Modify style-library.json (size + mtime change).
                style_path = repo / "style-library.json"
                style_data = json.loads(style_path.read_text(encoding="utf-8"))
                style_data["templates"][0]["tags"].append("uniquefreshmarker")
                style_path.write_text(
                    json.dumps(style_data, ensure_ascii=False, indent=2), encoding="utf-8"
                )

                with mock.patch.object(
                    agximg, "_build_template_profiles", wraps=agximg._build_template_profiles
                ) as m_prof:
                    res = agximg._score_candidates("uniquefreshmarker", repo, 3)
                self.assertEqual(m_prof.call_count, 1)
                self.assertEqual(res["candidates"][0]["id"], style_data["templates"][0]["id"])

                # Modify cases.json (size + mtime change).
                cases_path = repo / "cases.json"
                cases_data = json.loads(cases_path.read_text(encoding="utf-8"))
                first_cid = style_data["templates"][0]["exampleCases"][0]
                for c in cases_data["cases"]:
                    if c.get("id") == first_cid:
                        c["title"] = str(c.get("title", "")) + " uniqueCaseMarkerToken"
                        break
                cases_path.write_text(
                    json.dumps(cases_data, ensure_ascii=False, indent=2), encoding="utf-8"
                )

                with mock.patch.object(
                    agximg, "_build_template_profiles", wraps=agximg._build_template_profiles
                ) as m_prof2:
                    res2 = agximg._score_candidates("uniqueCaseMarkerToken", repo, 3)
                self.assertEqual(m_prof2.call_count, 1)
                self.assertEqual(res2["candidates"][0]["id"], style_data["templates"][0]["id"])

    def test_distinct_repos_have_isolated_cache_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_home = root / "cache"
            repo_a = _copy_catalog(root / "repo_a")
            repo_b = _copy_catalog(root / "repo_b")

            # Add distinct marker to repo_b only.
            style_b = repo_b / "style-library.json"
            data_b = json.loads(style_b.read_text(encoding="utf-8"))
            data_b["templates"][1]["tags"].append("onlyinrepobtoken")
            style_b.write_text(json.dumps(data_b, ensure_ascii=False), encoding="utf-8")

            with mock.patch.dict(
                os.environ,
                {"XDG_CACHE_HOME": str(cache_home), "AGXIMG_NO_CACHE": "0"},
                clear=False,
            ):
                path_a = agximg._index_cache_path(repo_a)
                path_b = agximg._index_cache_path(repo_b)
                self.assertNotEqual(path_a, path_b)

                res_a = agximg._score_candidates("onlyinrepobtoken", repo_a, 3)
                res_b = agximg._score_candidates("onlyinrepobtoken", repo_b, 3)
                self.assertEqual(res_a["candidates"], [])
                self.assertEqual(res_b["candidates"][0]["id"], data_b["templates"][1]["id"])
                self.assertTrue(path_a.is_file())
                self.assertTrue(path_b.is_file())

    def test_corrupt_cache_and_readonly_cache_dir_fallback_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_home = root / "cache"
            with mock.patch.dict(
                os.environ,
                {"XDG_CACHE_HOME": str(cache_home), "AGXIMG_NO_CACHE": "0"},
                clear=False,
            ):
                # Corrupt JSON in cache file.
                cache_path = agximg._index_cache_path(agximg.DEFAULT_REPO)
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text("{corrupt json", encoding="utf-8")

                res = agximg._score_candidates("infographic", agximg.DEFAULT_REPO, 3)
                self.assertGreater(len(res["candidates"]), 0)
                # Cache should have been atomically repaired.
                repaired = json.loads(cache_path.read_text(encoding="utf-8"))
                self.assertEqual(repaired["cache_version"], agximg.INDEX_CACHE_VERSION)

                # Version mismatch falls back and rebuilds.
                repaired["cache_version"] = 999
                cache_path.write_text(json.dumps(repaired), encoding="utf-8")
                with mock.patch.object(
                    agximg, "_build_template_profiles", wraps=agximg._build_template_profiles
                ) as m_prof:
                    res_v = agximg._score_candidates("infographic", agximg.DEFAULT_REPO, 3)
                self.assertEqual(m_prof.call_count, 1)
                self.assertEqual(res_v, res)

            # Non-writable cache path (point XDG_CACHE_HOME to a regular file, plus chmod 0o555 dir).
            blocking_file = root / "not_a_dir"
            blocking_file.write_text("blocker", encoding="utf-8")
            with mock.patch.dict(
                os.environ,
                {"XDG_CACHE_HOME": str(blocking_file), "AGXIMG_NO_CACHE": "0"},
                clear=False,
            ):
                res_ro = agximg._score_candidates("infographic", agximg.DEFAULT_REPO, 3)
                self.assertEqual(res_ro, res)

            ro_dir = root / "ro_cache"
            ro_dir.mkdir()
            ro_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)
            try:
                with mock.patch.dict(
                    os.environ,
                    {"XDG_CACHE_HOME": str(ro_dir), "AGXIMG_NO_CACHE": "0"},
                    clear=False,
                ):
                    res_ro2 = agximg._score_candidates("infographic", agximg.DEFAULT_REPO, 3)
                    self.assertEqual(res_ro2, res)
            finally:
                ro_dir.chmod(stat.S_IRWXU)

    def test_parse_template_doc_anchors_filter(self) -> None:
        full = agximg.parse_template_doc(agximg.DEFAULT_REPO)
        subset_anchors = {"tpl-infographic", "tpl-poster"}
        filtered = agximg.parse_template_doc(agximg.DEFAULT_REPO, anchors=subset_anchors)
        self.assertEqual(set(filtered.keys()), subset_anchors)
        for anchor in subset_anchors:
            self.assertEqual(filtered[anchor], full[anchor])
        self.assertEqual(agximg.parse_template_doc(agximg.DEFAULT_REPO, anchors=[]), {})

    def test_cache_never_writes_inside_repo_tree(self) -> None:
        with tempfile.TemporaryDirectory() as cache_home:
            with mock.patch.dict(
                os.environ,
                {"XDG_CACHE_HOME": cache_home, "AGXIMG_NO_CACHE": "0"},
                clear=False,
            ):
                cache_path = agximg._index_cache_path(agximg.DEFAULT_REPO)
                self.assertFalse(str(cache_path.resolve()).startswith(str(REPO_ROOT.resolve())))
                agximg._score_candidates("poster", agximg.DEFAULT_REPO, 3)
                self.assertTrue(cache_path.is_file())


if __name__ == "__main__":
    unittest.main()
