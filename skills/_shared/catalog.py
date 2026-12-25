"""Shared template catalog helpers for gemini-image-skills (stdlib only)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Collection
from pathlib import Path
from typing import Any

# Vendored template data lives in ./data (originally from awesome-gpt-image-2;
# see ATTRIBUTION.md). Overridable with --repo or AWESOME_GPT_IMAGE2_DIR.
DEFAULT_REPO = Path(__file__).resolve().parents[2] / "data"

_ANCHOR_RE = re.compile(r'<a name="([^"]+)"')
_LABEL_RE = re.compile(r"^\*\*(.+?)\*\*\s*$")
_FENCE_RE = re.compile(r"^```(\w*)\s*$")


def repo_root(args: argparse.Namespace) -> Path:
    raw = getattr(args, "repo", None) or os.environ.get("AWESOME_GPT_IMAGE2_DIR")
    root = Path(raw).expanduser() if raw else DEFAULT_REPO
    root = root.resolve()
    if not (root / "style-library.json").is_file():
        sys.exit(
            f"找不到模板数据目录: {root} (默认 {DEFAULT_REPO}；用 --repo 或 AWESOME_GPT_IMAGE2_DIR 指定)"
        )
    return root


def load_library(repo: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    lib = json.loads((repo / "style-library.json").read_text(encoding="utf-8"))
    cases_data = json.loads((repo / "cases.json").read_text(encoding="utf-8"))
    return lib, list(cases_data.get("cases") or [])


def parse_template_doc(
    repo: Path, anchors: Collection[str] | None = None
) -> dict[str, dict[str, Any]]:
    """Parse docs/templates.md into {anchor: {heading, blocks: [{title, lang, text}]}}.

    When ``anchors`` is provided, only sections whose anchor is in ``anchors`` are parsed.
    Upstream has at least one unclosed fenced block (tpl-poster: 签名练习拆解图模板);
    recover by treating a new `**label**` + fence right after it as an implicit close.
    """
    anchor_filter: set[str] | None = set(anchors) if anchors is not None else None
    if anchor_filter is not None and not anchor_filter:
        return {}
    path = repo.parent / "docs" / "templates.md"
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    sections: dict[str, dict[str, Any]] = {}
    cur_anchor: str | None = None
    cur_heading = ""
    last_label = ""
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]
        m = _ANCHOR_RE.search(line)
        if m:
            a = m.group(1)
            if a.startswith("tpl-") and (anchor_filter is None or a in anchor_filter):
                cur_anchor = a
                cur_heading = ""
                last_label = ""
                sections.setdefault(cur_anchor, {"anchor": cur_anchor, "heading": "", "blocks": []})
            else:
                cur_anchor = None
        if cur_anchor is None:
            i += 1
            continue
        if line.startswith("### "):
            cur_heading = line[4:].strip()
            sections[cur_anchor]["heading"] = cur_heading
        bm = _LABEL_RE.match(line)
        if bm:
            last_label = bm.group(1).strip()
        fm = _FENCE_RE.match(line)
        if fm:
            lang = fm.group(1) or "text"
            body: list[str] = []
            j = i + 1
            closed = False
            while j < n:
                if lines[j].startswith("```"):
                    closed = True
                    break
                if _LABEL_RE.match(lines[j]):
                    k = j + 1
                    while k < n and not lines[k].strip():
                        k += 1
                    if k < n and _FENCE_RE.match(lines[k]):
                        break  # implicit close before next labelled template
                body.append(lines[j])
                j += 1
            sections[cur_anchor]["blocks"].append(
                {
                    "title": last_label or f"模板 {len(sections[cur_anchor]['blocks']) + 1}",
                    "lang": lang,
                    "text": "\n".join(body).strip(),
                    "fence_closed": closed or (j < n and lines[j].startswith("```")),
                }
            )
            last_label = ""
            i = j + 1 if closed else j
            continue
        i += 1
    return sections


def _as_list(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [str(x) for x in (v or [])]


def _join_zh(v: Any, sep: str = "；") -> str:
    if isinstance(v, str):
        return v
    return sep.join(_as_list(v))


def resolve_template_and_subtemplate(
    repo: Path,
    template_id: str,
    subtemplate: str | None,
    *,
    unknown_template_hint: str = "用 `list` 查看 22 个模板",
) -> tuple[dict[str, Any], str | None]:
    """Load catalog, validate template_id, and optionally match a subtemplate."""
    lib, _ = load_library(repo)
    tmap = {t["id"]: t for t in lib["templates"]}
    if template_id not in tmap:
        sys.exit(f"未知模板 id: {template_id!r}；{unknown_template_hint}")
    t = tmap[template_id]

    subtemplate_title: str | None = None
    docs = parse_template_doc(repo)
    blocks = (docs.get(t["anchor"]) or {}).get("blocks", [])
    if subtemplate:
        hit = [
            b
            for idx, b in enumerate(blocks)
            if subtemplate.lower() in b["title"].lower() or subtemplate == str(idx + 1)
        ]
        if not hit:
            sys.exit(
                f"模板 {t['id']} 的 anchor={t['anchor']} 下没有子模板 {subtemplate!r}；"
                f"可用: {[b['title'] for b in blocks]}"
            )
        subtemplate_title = hit[0]["title"]

    return t, subtemplate_title
