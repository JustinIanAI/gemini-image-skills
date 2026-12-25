"""Shared template catalog helpers for gemini-image-skills (stdlib only)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# Vendored template data lives in ./data (originally from awesome-gpt-image-2;
# see ATTRIBUTION.md). Overridable with --repo or AWESOME_GPT_IMAGE2_DIR.
DEFAULT_REPO = Path(__file__).resolve().parents[2] / "data"


def repo_root(args: argparse.Namespace) -> Path:
    raw = getattr(args, "repo", None) or os.environ.get("AWESOME_GPT_IMAGE2_DIR")
    root = Path(raw).expanduser() if raw else DEFAULT_REPO
    root = root.resolve()
    if not (root / "style-library.json").is_file():
        sys.exit(
            f"找不到模板数据目录: {root} (默认 {DEFAULT_REPO}；用 --repo 或 AWESOME_GPT_IMAGE2_DIR 指定)"
        )
    return root


EXAMPLE_CASE_FIELDS: tuple[str, ...] = ("id", "title", "imageAlt", "sourceLabel", "prompt")
# Tolerate small checkout/copy timestamp skew (e.g., git checkout writes style-library.json
# milliseconds after example-cases.json in alphabetical order).
EXAMPLE_CASES_MTIME_TOLERANCE_NS: int = 2_000_000_000


def load_templates(repo: Path) -> dict[str, Any]:
    return dict(json.loads((repo / "style-library.json").read_text(encoding="utf-8")))


def load_cases(repo: Path) -> list[dict[str, Any]]:
    cases_data = json.loads((repo / "cases.json").read_text(encoding="utf-8"))
    return list(cases_data.get("cases") or [])


def _is_valid_example_cases_payload(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    cases = data.get("cases")
    if not isinstance(cases, list):
        return False
    return all(isinstance(item, dict) and "id" in item for item in cases)


def load_example_cases(repo: Path) -> list[dict[str, Any]]:
    """Load slim example-cases.json if present, fresh, and valid; otherwise fall back to cases.json."""
    index_path = repo / "example-cases.json"
    if index_path.is_file():
        try:
            index_mtime = index_path.stat().st_mtime_ns
            stale = False
            for dep_name in ("cases.json", "style-library.json"):
                dep_path = repo / dep_name
                if (
                    dep_path.is_file()
                    and dep_path.stat().st_mtime_ns - index_mtime > EXAMPLE_CASES_MTIME_TOLERANCE_NS
                ):
                    stale = True
                    break
            if not stale:
                data = json.loads(index_path.read_text(encoding="utf-8"))
                if _is_valid_example_cases_payload(data):
                    return list(data["cases"])
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return load_cases(repo)
    return load_cases(repo)


def build_example_cases_data(repo: Path) -> dict[str, Any]:
    """Build the slim example-cases payload for all IDs referenced in style-library.json."""
    lib = load_templates(repo)
    cases = load_cases(repo)
    referenced_ids: set[Any] = set()
    for t in lib.get("templates") or []:
        for cid in t.get("exampleCases") or []:
            referenced_ids.add(cid)

    slim_cases: list[dict[str, Any]] = []
    for c in cases:
        if c.get("id") in referenced_ids:
            slim_cases.append({field: c.get(field) for field in EXAMPLE_CASE_FIELDS})

    return {
        "totalCases": len(slim_cases),
        "cases": slim_cases,
    }


def write_example_cases_index(repo: Path) -> Path:
    """Regenerate and write repo/example-cases.json from style-library.json and cases.json."""
    payload = build_example_cases_data(repo)
    out_path = repo / "example-cases.json"
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return out_path


def load_library(repo: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    return load_templates(repo), load_cases(repo)


def parse_template_doc(repo: Path) -> dict[str, dict[str, Any]]:
    """Parse docs/templates.md into {anchor: {heading, blocks: [{title, lang, text}]}}.

    Upstream has at least one unclosed fenced block (tpl-poster: 签名练习拆解图模板);
    recover by treating a new `**label**` + fence right after it as an implicit close.
    """
    path = repo.parent / "docs" / "templates.md"
    if not path.is_file():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    sections: dict[str, dict[str, Any]] = {}
    cur_anchor: str | None = None
    cur_heading = ""
    last_label = ""
    anchor_re = re.compile(r'<a name="([^"]+)"')
    label_re = re.compile(r"^\*\*(.+?)\*\*\s*$")
    fence_re = re.compile(r"^```(\w*)\s*$")
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i]
        m = anchor_re.search(line)
        if m:
            a = m.group(1)
            if a.startswith("tpl-"):
                cur_anchor = a
                cur_heading = ""
                last_label = ""
                sections.setdefault(cur_anchor, {"anchor": cur_anchor, "heading": "", "blocks": []})
            else:
                cur_anchor = None
        if cur_anchor and line.startswith("### "):
            cur_heading = line[4:].strip()
            sections[cur_anchor]["heading"] = cur_heading
        bm = label_re.match(line)
        if cur_anchor and bm:
            last_label = bm.group(1).strip()
        fm = fence_re.match(line)
        if cur_anchor and fm:
            lang = fm.group(1) or "text"
            body: list[str] = []
            j = i + 1
            closed = False
            while j < n:
                if lines[j].startswith("```"):
                    closed = True
                    break
                if label_re.match(lines[j]):
                    k = j + 1
                    while k < n and not lines[k].strip():
                        k += 1
                    if k < n and fence_re.match(lines[k]):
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
    lib = load_templates(repo)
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
