#!/usr/bin/env python3
"""agx-gemini-image: awesome-gpt-image-2 templates + agx (Gemini web MCP) image generation.

Subcommands:
  list       列出 22 个模板
  recommend  按自然语言意图给模板打分（自动选模板 + 默认子模板 + 默认画幅 + 置信度）
  search     关键词搜索模板
  show       查看模板原文/JSON 进阶模板/指导/避坑/示例案例
  generate   用最终 prompt 调 agx 生图（支持 --aspect 分层画幅 + --dry-run + cdp-proxy 自动下载）
  download   通过 cdp-proxy + blob URL canvas 从已有 Gemini 会话导出图片

This skill uses agx (NOT agy) to generate images via Gemini web, then downloads
the generated image via the local cdp-proxy (real Chrome session) because:
- agx returns only a servingUrl (https://lh3.googleusercontent.com/gg-dl/...)
  and imageBytes is always null; direct servingUrl requests return 403.
- In the real logged-in Chrome page the <img> src is a session-scoped
  blob:https://gemini.google.com/<uuid>; drawing it to a canvas and calling
  toDataURL('image/png') yields the original PNG bytes.

Template catalog comes from the vendored ./data directory (originally curated from
the awesome-gpt-image-2 project; see ATTRIBUTION.md for provenance and license).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SKILL_DIR = pathlib.Path(__file__).resolve().parents[1]
# Vendored template data lives in ./data (originally from awesome-gpt-image-2;
# see ATTRIBUTION.md). Overridable with --repo or AWESOME_GPT_IMAGE2_DIR.
DEFAULT_REPO = pathlib.Path(__file__).resolve().parents[3] / "data"
DEFAULT_OUT_DIR = pathlib.Path(__file__).resolve().parents[3] / "outputs"
ASPECT_DEFAULTS_PATH = SKILL_DIR / "aspect_defaults.json"
AGX_BIN = pathlib.Path.home() / ".local" / "bin" / "agx"
AGX_MCP_MODULE = str(pathlib.Path.home() / ".local" / "bin" / "agx")
DEFAULT_CDP_PROXY = os.environ.get("CDP_PROXY_URL", "http://localhost:3456")


# ---------------------------------------------------------------------------
# Template parsing (read-only upstream data)
# ---------------------------------------------------------------------------

def repo_root(args: argparse.Namespace) -> pathlib.Path:
    raw = getattr(args, "repo", None) or os.environ.get("AWESOME_GPT_IMAGE2_DIR")
    root = pathlib.Path(raw).expanduser() if raw else DEFAULT_REPO
    root = root.resolve()
    if not (root / "style-library.json").is_file():
        sys.exit(f"找不到模板数据目录: {root} (默认 {DEFAULT_REPO}；用 --repo 或 AWESOME_GPT_IMAGE2_DIR 指定)")
    return root


def load_library(repo: pathlib.Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    lib = json.loads((repo / "style-library.json").read_text(encoding="utf-8"))
    cases_data = json.loads((repo / "cases.json").read_text(encoding="utf-8"))
    return lib, list(cases_data.get("cases") or [])


def parse_template_doc(repo: pathlib.Path) -> dict[str, dict[str, Any]]:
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
                        break
                body.append(lines[j])
                j += 1
            sections[cur_anchor]["blocks"].append({
                "title": last_label or f"模板 {len(sections[cur_anchor]['blocks']) + 1}",
                "lang": lang,
                "text": "\n".join(body).strip(),
                "fence_closed": closed or (j < n and lines[j].startswith("```")),
            })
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


def _localized(v: Any, lang: str = "zh") -> str:
    if isinstance(v, dict):
        return str(v.get(lang) or v.get("en") or "")
    return str(v or "")


def _localized_all(v: Any) -> str:
    if isinstance(v, dict):
        parts = []
        for key in ("zh", "en"):
            val = v.get(key)
            if isinstance(val, list):
                parts.extend(str(x) for x in val)
            elif val:
                parts.append(str(val))
        return " ".join(parts)
    if isinstance(v, list):
        return " ".join(str(x) for x in v)
    return str(v or "")


def pick_recommended_subtemplate(blocks: list[dict[str, Any]]) -> tuple[int | None, str | None]:
    """Prefer the JSON advanced template, then the regular template, then first block."""
    if not blocks:
        return None, None
    for idx, b in enumerate(blocks):
        if "json" in b["title"].lower():
            return idx + 1, b["title"]
    for idx, b in enumerate(blocks):
        if "常规" in b["title"]:
            return idx + 1, b["title"]
    return 1, blocks[0]["title"]


# ---------------------------------------------------------------------------
# Aspect ratio defaults & prompt aspect handling
# ---------------------------------------------------------------------------

FALLBACK_PHRASES = {
    "1:1": "square 1:1 aspect ratio",
    "9:16": "vertical 9:16 portrait aspect ratio",
    "16:9": "landscape 16:9 widescreen aspect ratio",
    "3:4": "vertical 3:4 portrait aspect ratio",
    "4:3": "landscape 4:3 aspect ratio",
    "3:2": "landscape 3:2 aspect ratio",
    "2:3": "vertical 2:3 portrait aspect ratio",
}
SUPPORTED_ASPECT_CODES = ["1:1", "9:16", "16:9", "3:4", "4:3", "3:2", "2:3", "auto"]
# Ratios we accept when *detecting* an existing phrase in a hand-written prompt.
# Keeps clock times like 06:00 / 09:12 (and 16:09) from being mistaken for aspect ratios.
ASPECT_RATIO_WHITELIST = {
    "1:1", "4:3", "3:4", "16:9", "9:16", "3:2", "2:3", "4:5", "5:4",
    "21:9", "9:21", "2:1", "1:2", "5:3", "3:5", "6:5", "5:6",
}

# Optional orientation/descriptor words before and after <a>:<b>.
_ORIENT_BEFORE = r"(?:(?:vertical|portrait|landscape|horizontal|square|widescreen|竖版|横版|方形|方图|竖图|横图)\s+)*"
_RATIO_TOKEN = r"(?<![0-9A-Za-z_:])([1-9]\d?)\s*[:：]\s*([1-9]\d?)(?![0-9A-Za-z_:])"
_ORIENT_AFTER = r"(?:\s*(?:portrait|landscape|widescreen|square|vertical|horizontal|orientation))?(?:\s+aspect\s+ratio)?(?:\s*(?:竖版|横版|方图|竖图|横图))?"
ASPECT_PHRASE_RE = re.compile(
    r"(?<![A-Za-z])" + _ORIENT_BEFORE + _RATIO_TOKEN + _ORIENT_AFTER,
    re.IGNORECASE,
)


def load_aspect_defaults() -> dict[str, Any]:
    data: dict[str, Any] = {
        "global_default": "1:1",
        "phrases": dict(FALLBACK_PHRASES),
        "supported_codes": list(SUPPORTED_ASPECT_CODES),
        "template_defaults": {},
    }
    try:
        loaded = json.loads(ASPECT_DEFAULTS_PATH.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data.update(loaded)
    except FileNotFoundError:
        pass
    except Exception as e:
        sys.exit(f"读取 aspect_defaults.json 失败: {e}")
    merged_phrases = dict(FALLBACK_PHRASES)
    merged_phrases.update(data.get("phrases") or {})
    data["phrases"] = merged_phrases
    return data


def canonical_phrase(code: str, defaults: dict[str, Any] | None = None) -> str:
    d = defaults or load_aspect_defaults()
    return d["phrases"].get(code) or FALLBACK_PHRASES.get(code) or f"{code} aspect ratio"


def template_default_aspect(template_id: str, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    d = defaults or load_aspect_defaults()
    tdefault = (d.get("template_defaults") or {}).get(template_id)
    gdefault = d.get("global_default") or "1:1"
    if tdefault:
        code, source = tdefault, "template"
    else:
        code, source = gdefault, "global"
    return {
        "code": code,
        "phrase": canonical_phrase(code, d),
        "source": source,
        "template_default": tdefault,
        "global_default": gdefault,
    }


def parse_aspect_arg(raw: str) -> str:
    """Normalize a --aspect argument (code or phrase) to a supported code."""
    s = (raw or "").strip().lower()
    if not s:
        sys.exit("--aspect 不能为空；支持: " + " | ".join(SUPPORTED_ASPECT_CODES))
    if s == "auto":
        return "auto"
    m = re.search(r"(\d{1,2})\s*[:：]\s*(\d{1,2})", s)
    if m:
        code = f"{int(m.group(1))}:{int(m.group(2))}"
        if code in SUPPORTED_ASPECT_CODES and code != "auto":
            return code
        sys.exit(f"不支持的 --aspect 比例 {code!r}；支持: " + " | ".join(SUPPORTED_ASPECT_CODES))
    sys.exit(
        f"无法解析 --aspect {raw!r}；支持代号 " + " | ".join(SUPPORTED_ASPECT_CODES)
        + "，或含比例的短语如 \"vertical 9:16 portrait\""
    )


def detect_aspect_phrases(text: str) -> list[dict[str, Any]]:
    """Find aspect-ratio phrases in prompt text (only plausible ratios from whitelist)."""
    hits: list[dict[str, Any]] = []
    for m in ASPECT_PHRASE_RE.finditer(text or ""):
        a, b = m.group(1), m.group(2)
        code = f"{int(a)}:{int(b)}"
        # Exact digits must be in whitelist (no leading zeros since regex excludes them).
        if code not in ASPECT_RATIO_WHITELIST:
            continue
        hits.append({
            "start": m.start(),
            "end": m.end(),
            "text": m.group(0).strip(),
            "code": code,
        })
    return hits


def resolve_aspect(prompt: str, template_id: str, aspect_arg: str | None) -> tuple[str, dict[str, Any]]:
    """Apply layered aspect priority and return (final_prompt, aspect_info).

    Priority: explicit --aspect > template default (aspect_defaults.json) > global default.
    - No aspect phrase in prompt -> append canonical phrase.
    - Existing phrase matches target -> keep untouched.
    - Conflict + explicit --aspect -> replace all detected phrases, warning.
    - Conflict + no --aspect -> warn only, respect hand-written prompt (no rewrite).
    - --aspect auto -> reuse prompt's detected aspect if present, else fallback defaults.
    """
    defaults = load_aspect_defaults()
    tinfo = template_default_aspect(template_id, defaults)
    requested = (aspect_arg or "").strip() or None
    warnings: list[str] = []
    matches = detect_aspect_phrases(prompt)
    detected_codes = sorted({m["code"] for m in matches})

    explicit = False
    source: str
    if requested and requested.lower() == "auto":
        if matches:
            code = matches[0]["code"]
            phrase = canonical_phrase(code, defaults) if code in defaults["phrases"] else matches[0]["text"]
            info = {
                "code": code,
                "phrase": phrase,
                "source": "prompt",
                "requested": "auto",
                "template_default": tinfo["template_default"],
                "global_default": tinfo["global_default"],
                "action": "kept",
                "prompt_phrases": [m["text"] for m in matches],
                "warnings": warnings,
            }
            return prompt, info
        target = tinfo["code"]
        source = tinfo["source"]
    elif requested:
        target = parse_aspect_arg(requested)
        source = "cli"
        explicit = True
    else:
        target = tinfo["code"]
        source = tinfo["source"]

    phrase = canonical_phrase(target, defaults)

    if not matches:
        final_prompt = prompt.rstrip() + f"\n\n{phrase}."
        action = "appended"
    elif detected_codes == [target]:
        final_prompt = prompt
        action = "kept"
    else:
        old_desc = "、".join(sorted({f"{m['text']}（{m['code']}）" for m in matches}))
        if explicit:
            new_prompt = prompt
            for m in reversed(matches):
                new_prompt = new_prompt[:m["start"]] + phrase + new_prompt[m["end"]:]
            final_prompt = new_prompt
            action = "replaced"
            warnings.append(
                f"aspect 冲突：prompt 中检测到 {old_desc}，显式 --aspect={target} 优先；"
                f"已替换为「{phrase}」"
            )
        else:
            # Respect hand-written prompt: warn only, no rewrite, effective aspect = prompt's.
            final_prompt = prompt
            effective_code = matches[0]["code"]
            effective_phrase = (
                canonical_phrase(effective_code, defaults)
                if effective_code in defaults["phrases"] else matches[0]["text"]
            )
            warnings.append(
                f"aspect 冲突：prompt 手写画幅为 {old_desc}，模板/全局默认是 {target}；"
                f"未传 --aspect，尊重手写 prompt 未改写（如需强制请传 --aspect {effective_code}）"
            )
            info = {
                "code": effective_code,
                "phrase": effective_phrase,
                "source": "prompt",
                "requested": requested,
                "template_default": tinfo["template_default"],
                "global_default": tinfo["global_default"],
                "requested_target": target,
                "requested_source": source,
                "action": "conflict-kept-prompt",
                "prompt_phrases": [m["text"] for m in matches],
                "warnings": warnings,
            }
            return final_prompt, info

    info = {
        "code": target,
        "phrase": phrase,
        "source": source,
        "requested": requested,
        "template_default": tinfo["template_default"],
        "global_default": tinfo["global_default"],
        "action": action,
        "prompt_phrases": [m["text"] for m in matches],
        "warnings": warnings,
    }
    return final_prompt, info


# ---------------------------------------------------------------------------
# Intent -> template recommendation (stdlib only, zh/en keyword scoring)
# ---------------------------------------------------------------------------

EN_STOP = {
    "a", "an", "the", "and", "or", "for", "of", "to", "in", "on", "with", "by",
    "from", "as", "at", "is", "are", "be", "this", "that", "use", "used", "using",
    "when", "your", "you", "it", "its", "into", "not", "no", "avoid", "keep",
    "make", "add", "can", "should", "must", "one", "more", "than", "based",
    "like", "such", "also", "via", "per", "each", "all", "any", "if", "so",
    "do", "does", "has", "have", "will", "up", "out", "about", "over", "only",
}

EN_SYNONYMS: dict[str, list[str]] = {
    "photo": ["photograph", "photography", "realistic", "camera", "lens"],
    "photograph": ["photo", "photography", "realistic", "camera", "lens"],
    "photography": ["photo", "photograph", "realistic", "camera", "lens"],
    "icon": ["logo", "brand", "identity", "app"],
    "app": ["application", "mobile", "icon", "ui"],
    "logo": ["brand", "identity", "icon"],
    "brand": ["identity", "logo"],
    "infographic": ["diagram", "chart", "graph", "visualization"],
    "infographics": ["infographic", "diagram", "chart", "visualization"],
    "poster": ["campaign", "cover"],
    "product": ["commerce", "packaging", "ecommerce"],
    "character": ["figure", "toy", "persona"],
    "toy": ["collectible", "figure", "3d"],
    "collectible": ["toy", "figure", "3d"],
    "storyboard": ["scene", "story", "narrative"],
    "screenshot": ["ui", "interface", "screen"],
    "ui": ["interface", "screenshot", "app", "dashboard"],
    "dashboard": ["ui", "interface", "screenshot"],
    "illustration": ["art", "drawing", "anime"],
    "document": ["publishing", "manual", "whitepaper", "page"],
    "architecture": ["interior", "space", "building", "city", "map"],
    "history": ["classical", "dynasty", "ancient"],
    "beauty": ["cosmetic", "skincare", "makeup", "report"],
    "exploded": ["breakdown", "diagram", "product"],
    "breakdown": ["exploded", "diagram", "product"],
}

# Chinese / mixed trigger -> extra query terms (lower weight than original terms).
ZH_CONCEPT_EXPANSIONS: list[tuple[str, str]] = [
    (r"信息图|信息图谱|图谱|图解|可视化|知识图|知识卡片|科普图|长图", "infographic diagram chart visualization 信息图 图解 图谱 可视化"),
    (r"海报|封面|宣传图|宣传画", "poster campaign 海报"),
    (r"图标|标志|标识|徽标", "icon logo brand identity 图标 logo 品牌"),
    (r"品牌|视觉识别|\bvi\b", "brand identity logo 品牌"),
    (r"摄影|写实|照片|实拍|相机|镜头|纪实", "photography realistic photo camera lens 摄影 写实"),
    (r"产品|商品|电商|包装|卖点|详情页", "product commerce packaging ecommerce 产品 商品"),
    (r"建筑|室内|城市地图|空间|户型|园区", "architecture interior city map space 建筑 城市 空间"),
    (r"角色|人物设定|设定表|三视图|动作分解", "character design sheet 角色 设定"),
    (r"玩具|公仔|手办|潮玩|盲盒", "collectible toy 3d figure 玩具 3d"),
    (r"插画|水彩|水墨|动漫|绘画|艺术|手绘", "illustration art anime watercolor 插画 艺术"),
    (r"分镜|故事|叙事|场景故事|镜头语言", "storyboard scene storytelling narrative 分镜 叙事"),
    (r"古风|历史|朝代|诗词|国风|古典", "history classical dynasty scroll 古风 历史"),
    (r"文档|白皮书|手册|出版物|图鉴|百科|报告页面", "document publishing manual whitepaper page 文档 白皮书 手册"),
    (r"拆解|爆炸图|研发|结构图|组件", "breakdown exploded r&d diagram 拆解 爆炸图"),
    (r"界面|截图|仪表盘|dashboard|\bui\b", "ui screenshot interface dashboard 界面 截图"),
    (r"美妆|口红|肤质|护肤|推荐报告", "beauty personalized report 美妆 报告"),
    (r"科学|尺度|微观|宏观|放大", "scientific scale diagram 科学 尺度"),
]

NORMS = r"[一-鿿]"


def _tokenize(text: str) -> set[str]:
    """Tokenize zh/en text without external deps: EN words (+simple plural) + zh 2/3-grams."""
    tokens: set[str] = set()
    if not text:
        return tokens
    low = text.lower()
    for m in re.finditer(r"[a-z][a-z0-9]+", low):
        w = m.group(0)
        if w in EN_STOP or len(w) < 2:
            continue
        tokens.add(w)
        if len(w) > 3 and w.endswith("s"):
            tokens.add(w[:-1])
    for run in re.findall(r"[一-鿿]+", text):
        if len(run) == 1:
            tokens.add(run)
            continue
        for i in range(len(run) - 1):
            tokens.add(run[i:i + 2])
        for i in range(len(run) - 2):
            tokens.add(run[i:i + 3])
    return tokens


def _query_token_weights(query: str) -> dict[str, float]:
    weights: dict[str, float] = {tok: 1.0 for tok in _tokenize(query)}
    low = query.lower()
    for pat, extra in ZH_CONCEPT_EXPANSIONS:
        if re.search(pat, low, re.IGNORECASE):
            for tok in _tokenize(extra):
                weights.setdefault(tok, 0.5)
    for tok in list(weights.keys()):
        if weights[tok] >= 1.0 and tok in EN_SYNONYMS:
            for syn in EN_SYNONYMS[tok]:
                for st in _tokenize(syn):
                    weights.setdefault(st, 0.5)
    return weights


def _build_template_profiles(
    lib: dict[str, Any], cases_by_id: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    for order, t in enumerate(lib["templates"]):
        fields: list[dict[str, Any]] = []

        def add(label: str, weight: float, text: Any) -> None:
            toks = _tokenize(_localized_all(text))
            if toks:
                fields.append({"label": label, "weight": weight, "tokens": toks})

        add("标题", 6.0, [t.get("title"), t.get("title")])
        add("ID", 4.5, t.get("id", "").replace("-", " ").replace("_", " "))
        add("标签", 4.0, t.get("tags") or [])
        add("分类", 2.5, t.get("category") or "")
        add("描述", 3.0, [t.get("description"), t.get("description")])
        add("适用场景", 3.0, [t.get("useWhen"), t.get("useWhen")])
        add("风格/场景", 1.8, _as_list(t.get("styles")) + _as_list(t.get("scenes")))
        add("指导", 1.0, t.get("guidance") or [])
        add("避坑", 0.7, t.get("pitfalls") or [])
        for cid in t.get("exampleCases") or []:
            c = cases_by_id.get(cid)
            if not c:
                continue
            add(f"案例{cid}标题", 2.5, [c.get("title", ""), c.get("imageAlt", "")])
            add(f"案例{cid}prompt", 0.45, c.get("prompt", ""))
        profiles.append({"order": order, "template": t, "fields": fields})
    return profiles


def _compute_idf(profiles: list[dict[str, Any]]) -> dict[str, float]:
    n = len(profiles)
    df: dict[str, int] = {}
    for p in profiles:
        union: set[str] = set()
        for f in p["fields"]:
            union |= f["tokens"]
        for tok in union:
            df[tok] = df.get(tok, 0) + 1
    return {tok: 1.0 + math.log((n + 1) / (count + 1)) for tok, count in df.items()}


# Scoring threshold: raw weighted score above this counts as a meaningful signal.
MIN_SCORE = 4.0
# top1 counts as clearly leading when its score is at least this multiple of top2.
LEAD_RATIO = 1.6
# cross-category ambiguity when top2 is from another category and holds this share of top1.
CROSS_CATEGORY_SHARE = 0.6


def _score_candidates(query: str, repo: pathlib.Path, top: int) -> dict[str, Any]:
    lib, cases = load_library(repo)
    cases_by_id = {c.get("id"): c for c in cases}
    profiles = _build_template_profiles(lib, cases_by_id)
    idf = _compute_idf(profiles)
    qweights = _query_token_weights(query)
    docs = parse_template_doc(repo)
    defaults = load_aspect_defaults()

    scored: list[dict[str, Any]] = []
    for p in profiles:
        t = p["template"]
        score = 0.0
        reasons: list[dict[str, Any]] = []
        for f in p["fields"]:
            matched = [tok for tok in qweights if tok in f["tokens"]]
            if not matched:
                continue
            term_vals = [(qweights[tok] * idf.get(tok, 1.0), tok) for tok in matched]
            term_vals.sort(key=lambda x: (-x[0], -len(x[1]), x[1]))
            if f["label"].startswith("案例") and "prompt" in f["label"]:
                term_vals = term_vals[:10]
            contrib = sum(v for v, _ in term_vals) * f["weight"]
            score += contrib
            reasons.append({
                "field": f["label"],
                "weight": f["weight"],
                "score": round(contrib, 3),
                "terms": [tok for _, tok in term_vals[:5]],
            })
        if score <= 0:
            continue
        reasons.sort(key=lambda r: -r["score"])
        # Filter out weak noise from long case prompt bigrams (e.g. vague "做张图").
        if (
            score < MIN_SCORE * 0.75
            and all(r["field"].startswith("案例") and "prompt" in r["field"] for r in reasons)
        ):
            continue
        blocks = (docs.get(t["anchor"]) or {}).get("blocks", [])
        sub_idx, sub_title = pick_recommended_subtemplate(blocks)
        aspect = template_default_aspect(t["id"], defaults)
        scored.append({
            "order": p["order"],
            "id": t["id"],
            "title": t.get("title") or {},
            "title_zh": _localized(t.get("title"), "zh") or t["id"],
            "title_en": _localized(t.get("title"), "en"),
            "category": t.get("category") or "",
            "description_zh": _localized(t.get("description"), "zh"),
            "score": round(score, 3),
            "reasons": reasons,
            "recommended_subtemplate": sub_title,
            "recommended_subtemplate_index": sub_idx,
            "default_aspect": {
                "code": aspect["code"],
                "phrase": aspect["phrase"],
                "source": aspect["source"],
                "template_default": aspect["template_default"],
                "global_default": aspect["global_default"],
            },
        })

    scored.sort(key=lambda c: (-c["score"], c["order"]))
    top_n = max(1, min(int(top), len(profiles)))
    candidates = scored[:top_n]
    for rank, c in enumerate(candidates, start=1):
        c.pop("order", None)
        c["rank"] = rank

    s1 = candidates[0]["score"] if candidates else 0.0
    s2 = candidates[1]["score"] if len(candidates) > 1 else 0.0
    low_signal = s1 < MIN_SCORE
    if s1 <= 0:
        top1_leads = False
        cross_cat = False
    else:
        top1_leads = (s2 == 0) or (s1 >= LEAD_RATIO * s2)
        cross_cat = bool(
            len(candidates) > 1
            and candidates[1]["category"] != candidates[0]["category"]
            and s2 >= CROSS_CATEGORY_SHARE * s1
        )
    confidence = "high" if (not low_signal and top1_leads and not cross_cat) else "low"
    ask_user = confidence != "high"
    margin_ratio = round(s1 / s2, 2) if s2 > 0 else None

    directions: list[dict[str, Any]] = []
    for c in candidates[:3]:
        desc = re.sub(r"^生成", "", c["description_zh"]).strip().rstrip("。；;")
        directions.append({
            "template_id": c["id"],
            "business_direction": desc or c["title_zh"],
            "title_zh": c["title_zh"],
        })

    suggested_question: str | None = None
    if ask_user:
        if directions and not low_signal:
            opts = []
            for i, d in enumerate(directions):
                opts.append(f"{chr(65 + i)}. {d['business_direction']}")
            suggested_question = (
                "你想更接近哪种方向：" + "；".join(opts)
                + "？也可以补充主题用途、必须出现的文字和期望画幅。"
            )
        else:
            suggested_question = (
                "你想做哪类图？（例如：信息图/知识图解、App 图标/品牌视觉、海报/封面、"
                "写实摄影/产品图、角色插画/分镜）请补充主题、用途、必须出现的文字和画幅偏好。"
            )

    return {
        "intent": query,
        "confidence": confidence,
        "ask_user": ask_user,
        "signals": {
            "top1_score": s1,
            "top2_score": s2,
            "margin_ratio": margin_ratio,
            "top1_leads": top1_leads,
            "cross_category_ambiguity": cross_cat,
            "low_signal": low_signal,
            "min_score_threshold": MIN_SCORE,
            "lead_ratio_threshold": LEAD_RATIO,
            "cross_category_share_threshold": CROSS_CATEGORY_SHARE,
        },
        "suggested_question": suggested_question,
        "candidate_directions": directions,
        "candidates": candidates,
    }


def _print_recommend_text(result: dict[str, Any]) -> None:
    sig = result["signals"]
    print(f"意图: {result['intent']}")
    print(
        f"置信度: {result['confidence']}  "
        f"(top1_leads={sig['top1_leads']}, cross_category_ambiguity={sig['cross_category_ambiguity']}, "
        f"low_signal={sig['low_signal']}, top1={sig['top1_score']}, top2={sig['top2_score']}, "
        f"margin={sig['margin_ratio']})"
    )
    cands = result["candidates"]
    if not cands:
        print("候选模板: 无（意图信息不足，未命中任何模板关键词）")
    for c in cands:
        print(
            f"{c['rank']}. {c['id']} — {c['title_zh']}  score={c['score']}  [{c['category']}]"
        )
        asp = c["default_aspect"]
        print(f"   推荐子模板: {c['recommended_subtemplate']} (index={c['recommended_subtemplate_index']})")
        print(f"   默认画幅: {asp['code']} — {asp['phrase']} (source={asp['source']})")
        reason_parts = []
        for r in c["reasons"][:5]:
            reason_parts.append(f"{r['field']}[{'/'.join(r['terms'][:4])}]")
        print("   命中原因: " + "; ".join(reason_parts))
    print(f"ask_user: {result['ask_user']}")
    if result["suggested_question"]:
        print(f"建议追问: {result['suggested_question']}")
    elif cands:
        print("建议: 高置信，直接选 top1 模板并用 show 查看模板填充 prompt；不要向用户反问模板 id/子模板。")
    else:
        print("建议: 向用户追问一句具体想做什么图。")


def cmd_recommend(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    if not args.intent or not args.intent.strip():
        sys.exit("recommend 需要非空的意图文本")
    result = _score_candidates(args.intent.strip(), repo, args.top)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_recommend_text(result)
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    result = _score_candidates(args.query.strip(), repo, args.top)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"query: {args.query}")
    if not result["candidates"]:
        print("(无匹配模板；可用 `list` 查看全部模板)")
        return 0
    for c in result["candidates"]:
        print(f"{c['id']:<28} {c['title_zh']:<14} score={c['score']:<7} [{c['category']}]")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    lib, cases = load_library(repo)
    tmap = {t["id"]: t for t in lib["templates"]}
    if args.template not in tmap:
        sys.exit(f"未知模板 id: {args.template!r}；用 `list` 查看 22 个模板")
    t = tmap[args.template]
    docs = parse_template_doc(repo)
    blocks = (docs.get(t["anchor"]) or {}).get("blocks", [])
    sub_idx, sub_title = pick_recommended_subtemplate(blocks)
    if args.subtemplate:
        for i, b in enumerate(blocks):
            if args.subtemplate.lower() in b["title"].lower() or args.subtemplate == str(i + 1):
                sub_idx, sub_title = i + 1, b["title"]
                break
        else:
            sys.exit(
                f"模板 {t['id']} 的 anchor={t['anchor']} 下没有子模板 {args.subtemplate!r}；"
                f"可用: {[b['title'] for b in blocks]}"
            )
    selected_block = blocks[sub_idx - 1] if sub_idx and sub_idx <= len(blocks) else None
    cases_by_id = {c.get("id"): c for c in cases}
    case_rows = []
    for cid in (t.get("exampleCases") or [])[: max(0, args.case_limit)]:
        c = cases_by_id.get(cid)
        if c:
            case_rows.append({
                "id": cid,
                "title": c.get("title"),
                "imageAlt": c.get("imageAlt"),
                "prompt": c.get("prompt", ""),
            })
    aspect = template_default_aspect(t["id"])
    data = {
        "template": t,
        "default_aspect": aspect,
        "subtemplate": {
            "index": sub_idx,
            "title": sub_title,
            "lang": selected_block["lang"] if selected_block else None,
            "text": selected_block["text"] if selected_block else None,
            "all_titles": [b["title"] for b in blocks],
        },
        "cases": case_rows,
    }
    if args.json:
        out = dict(data)
        if out["subtemplate"]["text"] and args.max_chars > 0:
            out["subtemplate"]["text"] = out["subtemplate"]["text"][: args.max_chars]
        for c in out["cases"]:
            c["prompt"] = c["prompt"][: args.max_chars]
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print(f"模板: {t['id']} — {_localized(t.get('title'), 'zh')} / {_localized(t.get('title'), 'en')}")
    print(f"分类: {t.get('category')}  anchor={t['anchor']}  风格={t.get('styles')}  场景={t.get('scenes')}")
    print(f"标签: {', '.join(_as_list(t.get('tags')))}")
    print(f"默认画幅: {aspect['code']} — {aspect['phrase']} (source={aspect['source']})")
    print("描述: " + _localized_all(t.get("description")))
    print("适用: " + _localized_all(t.get("useWhen")))
    print("指导:")
    for line in _as_list(t.get("guidance", {}).get("zh") if isinstance(t.get("guidance"), dict) else t.get("guidance")) + \
            _as_list(t.get("guidance", {}).get("en") if isinstance(t.get("guidance"), dict) else []):
        print(f"  - {line}")
    print("避坑:")
    for line in _as_list(t.get("pitfalls", {}).get("zh") if isinstance(t.get("pitfalls"), dict) else t.get("pitfalls")) + \
            _as_list(t.get("pitfalls", {}).get("en") if isinstance(t.get("pitfalls"), dict) else []):
        print(f"  - {line}")
    print(f"子模板: {[b['title'] for b in blocks]}")
    if selected_block:
        print(f"\n--- 子模板 [{sub_idx}] {sub_title} ({selected_block['lang']}) ---")
        text = selected_block["text"]
        if args.max_chars > 0 and len(text) > args.max_chars:
            text = text[: args.max_chars] + f"\n... [截断，共 {len(selected_block['text'])} 字符]"
        print(text)
    if case_rows:
        print("\n--- 示例案例 ---")
        for c in case_rows:
            print(f"[case {c['id']}] {c['title']} | image: {c.get('imageAlt')}")
            p = c["prompt"]
            limit = args.max_chars if args.max_chars > 0 else len(p)
            print(p[: min(800, limit)] + ("..." if len(p) > min(800, limit) else ""))
            print()
    return 0


# ---------------------------------------------------------------------------
# Image info helpers
# ---------------------------------------------------------------------------

def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if marker == 0x01:
            i += 2
            continue
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 9 <= n:
                h = int.from_bytes(data[i + 5:i + 7], "big")
                w = int.from_bytes(data[i + 7:i + 9], "big")
                return w, h
        if seg_len < 2:
            break
        i += 2 + seg_len
    return None


def _image_info_bytes(data: bytes) -> dict[str, Any]:
    fmt = "unknown"
    dims: tuple[int, int] | None = None
    if data.startswith(b"\xff\xd8\xff"):
        fmt = "jpeg"
        dims = _jpeg_size(data)
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt = "png"
        dims = _png_size(data)
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        fmt = "webp"
    return {
        "format": fmt,
        "width": dims[0] if dims else None,
        "height": dims[1] if dims else None,
        "bytes": len(data),
    }


def _image_info(path: pathlib.Path) -> dict[str, Any]:
    data = path.read_bytes() if path.is_file() else b""
    info = _image_info_bytes(data)
    if info["width"] is None and data:
        try:
            from PIL import Image  # type: ignore
            with Image.open(path) as im:
                info["width"], info["height"] = im.size
        except Exception:
            pass
    if info["width"] is None and path.is_file():
        try:
            if shutil.which("sips"):
                out = subprocess.run(
                    ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                    capture_output=True, text=True, timeout=20,
                ).stdout
                w = re.search(r"pixelWidth:\s*(\d+)", out)
                h = re.search(r"pixelHeight:\s*(\d+)", out)
                if w and h:
                    info["width"], info["height"] = int(w.group(1)), int(h.group(1))
        except Exception:
            pass
    return info


# ---------------------------------------------------------------------------
# cdp-proxy blob URL + canvas download (primary / recommended path)
# ---------------------------------------------------------------------------

def _norm_conv_id(conversation_id: str) -> str:
    cid = (conversation_id or "").strip()
    m = re.search(r"/app/([A-Za-z0-9]+)", cid)
    if m:
        cid = m.group(1)
    if cid.startswith("c_"):
        cid = cid[2:]
    return cid


def _conversation_url(conversation_id: str) -> str:
    return f"https://gemini.google.com/app/{_norm_conv_id(conversation_id)}"


def _cdp_http(base: str, method: str, path: str, data: str | None = None, timeout: float = 60) -> Any:
    """Raw HTTP call to cdp-proxy.

    IMPORTANT: /eval and /clickAt read the POST body as raw JS/CSS selector.
    Do NOT URL-encode it (spaces/parentheses would break JS evaluation).
    """
    url = base.rstrip("/") + path
    body = data.encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:400]
        raise RuntimeError(f"cdp-proxy {method} {path.split('?')[0]} -> HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"无法连接 cdp-proxy ({base}): {e.reason}") from e
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _cdp_health(base: str) -> tuple[bool, str]:
    try:
        h = _cdp_http(base, "GET", "/health", timeout=3)
    except Exception as e:
        return False, str(e)
    if isinstance(h, dict) and h.get("status") == "ok":
        if not h.get("connected"):
            return False, f"cdp-proxy 已启动但未连接浏览器 (health={json.dumps(h, ensure_ascii=False)})"
        return True, json.dumps(h, ensure_ascii=False)
    return False, f"cdp-proxy /health 异常: {h}"


def _cdp_hint(base: str) -> str:
    proxy_path = pathlib.Path.home() / ".agents" / "skills" / "web-access" / "scripts" / "cdp-proxy.mjs"
    shown = str(proxy_path) if proxy_path.exists() else "~/.agents/skills/web-access/scripts/cdp-proxy.mjs"
    return (
        "cdp-proxy 不可用。启动方式（本机 Chrome 需已登录 Gemini 且开启远程调试开关）：\n"
        f"  node {shown} --browser chrome\n"
        f"  当前代理地址: {base}（可用 --proxy 或 CDP_PROXY_URL 覆盖）"
    )


def _cdp_eval(base: str, target: str, expr: str, timeout: float = 30) -> Any:
    res = _cdp_http(base, "POST", f"/eval?target={urllib.parse.quote(target)}", expr, timeout=timeout)
    if isinstance(res, dict):
        if "value" in res:
            return res["value"]
        if "error" in res:
            raise RuntimeError(f"eval 失败: {res['error']}")
    raise RuntimeError(f"eval 返回异常: {str(res)[:200]}")


def _cdp_eval_json(base: str, target: str, expr: str, timeout: float = 30) -> Any:
    value = _cdp_eval(base, target, expr, timeout=timeout)
    if isinstance(value, str):
        return json.loads(value)
    return value


def _cdp_new(base: str, url: str, timeout: float = 90) -> str:
    res = _cdp_http(base, "POST", "/new", url, timeout=timeout)
    if not isinstance(res, dict) or not res.get("targetId"):
        raise RuntimeError(f"/new 返回异常: {res}")
    return str(res["targetId"])


def _cdp_close(base: str, target: str | None) -> None:
    if not target:
        return
    try:
        _cdp_http(base, "GET", f"/close?target={urllib.parse.quote(target)}", timeout=10)
    except Exception:
        pass


def _cdp_scroll(base: str, target: str, y: int = 3000) -> None:
    try:
        _cdp_http(base, "GET", f"/scroll?target={urllib.parse.quote(target)}&y={y}&direction=down", timeout=10)
    except Exception:
        pass


def _cdp_click_at(base: str, target: str, selector: str, timeout: float = 20) -> tuple[bool, str]:
    try:
        res = _cdp_http(base, "POST", f"/clickAt?target={urllib.parse.quote(target)}", selector, timeout=timeout)
        if isinstance(res, dict) and (res.get("clicked") or not res.get("error")):
            return True, json.dumps(res, ensure_ascii=False)[:200]
        return False, str(res)[:200]
    except Exception as e:
        return False, str(e)[:200]


_CONV_IMG_STATE_JS = (
    "(() => {"
    " const list = [...document.querySelectorAll('img.image')];"
    " const i = list.find(x => x.naturalWidth > 0 && (x.src || '').startsWith('blob:'))"
    "   || list.find(x => x.naturalWidth > 0) || list[0];"
    " return JSON.stringify({"
    "   count: list.length,"
    "   src: i ? (i.src || '') : '',"
    "   w: i ? i.naturalWidth : 0,"
    "   h: i ? i.naturalHeight : 0,"
    "   complete: i ? i.complete : false,"
    "   title: document.title,"
    "   url: location.href,"
    "   ready: document.readyState,"
    "   dialogs: document.querySelectorAll('[role=dialog]').length"
    " });"
    "})()"
)

_EXTRACT_CANVAS_JS = (
    "(() => {"
    " const i = document.images[0] || document.querySelector('img');"
    " if (!i) return JSON.stringify({error: 'no-img'});"
    " if (!i.complete || i.naturalWidth <= 0) return JSON.stringify({error: 'not-loaded', w: i.naturalWidth});"
    " const c = document.createElement('canvas');"
    " c.width = i.naturalWidth; c.height = i.naturalHeight;"
    " const ctx = c.getContext('2d');"
    " ctx.drawImage(i, 0, 0);"
    " const url = c.toDataURL('image/png');"
    " return JSON.stringify({"
    "   width: i.naturalWidth, height: i.naturalHeight, mime: 'image/png',"
    "   base64: url.slice(url.indexOf(',') + 1)"
    " });"
    "})()"
)


def _download_via_cdp(
    conversation_id: str,
    target_path: pathlib.Path,
    timeout: int = 120,
    proxy_url: str | None = None,
    verbose: bool = False,
) -> tuple[bool, str, dict[str, Any]]:
    """Download the generated image from a Gemini conversation via cdp-proxy.

    Flow:
      1) open https://gemini.google.com/app/<conv id without c_> in a background tab
      2) scroll to trigger lazy load; clickAt the image button (real mouse gesture)
         to open/activate the image when <img> src is empty or naturalWidth == 0
      3) eval img.image: require blob:https://gemini.google.com/<uuid> and naturalWidth > 0
      4) open the blob URL in a NEW tab immediately (blob is session-scoped memory ref)
      5) draw <img> to canvas -> toDataURL('image/png'), return base64, decode & write in Python
      6) validate magic/format/size/dimensions, compute sha256, write .meta.json
    """
    base = (proxy_url or DEFAULT_CDP_PROXY).rstrip("/")
    conv_norm = _norm_conv_id(conversation_id)
    conv_url = _conversation_url(conversation_id)
    started = time.time()
    warnings: list[str] = []

    def log(msg: str) -> None:
        if verbose:
            print(f"[cdp-download] {msg}", file=sys.stderr)

    ok_health, health_msg = _cdp_health(base)
    if not ok_health:
        return False, f"{health_msg}\n{_cdp_hint(base)}", {
            "ok": False,
            "conversation_id": conversation_id,
            "download_method": "cdp-proxy-blob-canvas",
            "elapsed_seconds": round(time.time() - started, 1),
        }

    if not conv_norm:
        return False, f"无效 conversationId: {conversation_id!r}", {
            "ok": False,
            "conversation_id": conversation_id,
            "download_method": "cdp-proxy-blob-canvas",
        }

    conv_tid: str | None = None
    blob_tid: str | None = None
    blob_url = ""
    img_state: dict[str, Any] = {}
    click_log: list[dict[str, Any]] = []
    try:
        log(f"opening conversation {conv_url}")
        conv_tid = _cdp_new(base, conv_url, timeout=max(30, min(timeout, 90)))
        deadline = time.time() + max(10, timeout)
        last_scroll = 0.0
        last_click = 0.0
        clicked_any = False

        while time.time() < deadline:
            try:
                img_state = _cdp_eval_json(base, conv_tid, _CONV_IMG_STATE_JS, timeout=20)
            except Exception as e:
                img_state = {"error": str(e)}
            log(f"state: {json.dumps(img_state, ensure_ascii=False)[:240]}")
            src = str(img_state.get("src") or "")
            w = int(img_state.get("w") or 0)
            if src.startswith("blob:") and w > 0:
                break

            # Scroll to trigger lazy loading periodically.
            now = time.time()
            if now - last_scroll > 2.5:
                _cdp_scroll(base, conv_tid, 3000)
                last_scroll = now

            # If the image element exists but is lazy/empty, click its real button
            # (clickAt dispatches a trusted mouse gesture; JS el.click() does not).
            has_img_el = int(img_state.get("count") or 0) > 0
            if has_img_el and (not clicked_any or now - last_click > 5.0):
                clicked = False
                for sel in ("button:has(img.image)", "button.image-button", "img.image"):
                    ok_click, click_detail = _cdp_click_at(base, conv_tid, sel)
                    click_log.append({"selector": sel, "ok": ok_click, "detail": click_detail})
                    if ok_click:
                        clicked = True
                        break
                clicked_any = clicked or clicked_any
                last_click = now
                if clicked:
                    time.sleep(1.2)
                    continue
            time.sleep(1.5)

        src = str(img_state.get("src") or "")
        w = int(img_state.get("w") or 0)
        h = int(img_state.get("h") or 0)
        if not src.startswith("blob:") or w <= 0:
            detail = json.dumps(img_state, ensure_ascii=False)[:400]
            return False, (
                "未能在会话页拿到已加载的 img.image（要求 src=blob: 且 naturalWidth>0）。"
                f"最后状态: {detail}。排查：确认该会话确实包含生成图、Chrome 中已登录 Gemini、"
                "页面已滚动加载；若旧会话的 blob 已失效，请重新运行 download 打开会话页获取新的 blob URL"
                "（blob 是会话级内存引用，不能跨会话复用）。"
            ), {
                "ok": False,
                "conversation_id": conversation_id,
                "download_method": "cdp-proxy-blob-canvas",
                "blob_url": src,
                "last_state": img_state,
                "click_log": click_log,
                "elapsed_seconds": round(time.time() - started, 1),
            }
        blob_url = src
        log(f"blob url acquired: {blob_url} ({w}x{h}); opening new tab for canvas extraction")

        # Blob URLs are session-scoped memory refs: open a new tab and extract immediately.
        blob_tid = _cdp_new(base, blob_url, timeout=60)
        extract: dict[str, Any] = {"error": "no-attempt"}
        for attempt in range(6):
            try:
                extract = _cdp_eval_json(base, blob_tid, _EXTRACT_CANVAS_JS, timeout=90)
            except Exception as e:
                extract = {"error": str(e)}
                # One retry on transient tab-not-ready / evaluation errors.
            if isinstance(extract, dict) and extract.get("base64"):
                break
            log(f"canvas extract attempt {attempt + 1} not ready: {str(extract)[:160]}")
            time.sleep(1.0)

        if not isinstance(extract, dict) or not extract.get("base64"):
            return False, (
                "blob URL 已打开但 canvas 提取失败（blob 可能已过期/页面未加载完成）。"
                f"提取状态: {str(extract)[:300]}。blob URL 是会话级内存引用，"
                "必须在打开新 tab 后立刻提取；请重新运行 download（不要跨会话复用旧 blob URL）。"
            ), {
                "ok": False,
                "conversation_id": conversation_id,
                "download_method": "cdp-proxy-blob-canvas",
                "blob_url": blob_url,
                "extract_state": {k: (v if k != "base64" else f"<{len(v)} chars>") for k, v in extract.items()} if isinstance(extract, dict) else extract,
                "elapsed_seconds": round(time.time() - started, 1),
            }

        b64 = extract.get("base64") or ""
        try:
            raw = base64.b64decode(b64, validate=True)
        except Exception as e:
            return False, (
                f"canvas base64 解码失败: {e}；blob URL 可能已失效，请重新运行 download。"
            ), {
                "ok": False,
                "conversation_id": conversation_id,
                "download_method": "cdp-proxy-blob-canvas",
                "blob_url": blob_url,
                "elapsed_seconds": round(time.time() - started, 1),
            }

        if not raw:
            return False, "提取到的图片字节为空；请重新运行 download。", {
                "ok": False,
                "conversation_id": conversation_id,
                "download_method": "cdp-proxy-blob-canvas",
            }

        info = _image_info_bytes(raw)
        if info["format"] not in ("png", "jpeg"):
            return False, (
                f"提取结果魔数不是 PNG/JPEG（format={info['format']}, head={raw[:8].hex()}）；"
                "blob URL 可能已过期，请重新运行 download。"
            ), {
                "ok": False,
                "conversation_id": conversation_id,
                "download_method": "cdp-proxy-blob-canvas",
                "blob_url": blob_url,
                "elapsed_seconds": round(time.time() - started, 1),
            }
        if not info["width"] or not info["height"]:
            return False, "无法解析提取图片的宽高；请重新运行 download。", {
                "ok": False,
                "conversation_id": conversation_id,
                "download_method": "cdp-proxy-blob-canvas",
                "blob_url": blob_url,
            }

        canvas_w = int(extract.get("width") or 0)
        canvas_h = int(extract.get("height") or 0)
        if canvas_w and canvas_h and (canvas_w != info["width"] or canvas_h != info["height"]):
            warnings.append(
                f"canvas 尺寸 {canvas_w}x{canvas_h} 与文件头解析尺寸 "
                f"{info['width']}x{info['height']} 不一致"
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        elapsed = round(time.time() - started, 1)
        meta = {
            "ok": True,
            "conversation_id": conversation_id.strip(),
            "conversation_id_normalized": conv_norm,
            "conversation_url": conv_url,
            "output": str(target_path.resolve()),
            "download_method": "cdp-proxy-blob-canvas",
            "blob_url": blob_url,
            "format": info["format"],
            "bytes": len(raw),
            "width": info["width"],
            "height": info["height"],
            "canvas_width": canvas_w or None,
            "canvas_height": canvas_h or None,
            "source_img_natural_width": w,
            "source_img_natural_height": h,
            "sha256": sha,
            "click_log": click_log,
            "warnings": warnings,
            "elapsed_seconds": elapsed,
            "elapsed": elapsed,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        sidecar = resolve_safe_sidecar_path(target_path.parent, target_path)
        sidecar.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return True, "cdp-proxy-blob-canvas", meta

    except Exception as e:
        return False, f"cdp-proxy 下载异常: {e}", {
            "ok": False,
            "conversation_id": conversation_id,
            "download_method": "cdp-proxy-blob-canvas",
            "blob_url": blob_url,
            "click_log": click_log,
            "elapsed_seconds": round(time.time() - started, 1),
        }
    finally:
        _cdp_close(base, blob_tid)
        _cdp_close(base, conv_tid)


def resolve_safe_output_path(
    out_dir: pathlib.Path,
    raw_name: str,
    default_ext: str,
) -> pathlib.Path:
    """Validate an output filename and resolve it strictly inside out_dir."""
    if not isinstance(raw_name, str) or "\x00" in raw_name:
        raise ValueError(f"Invalid output filename {raw_name!r}: null bytes are not allowed")
    name = raw_name.strip()
    if not name or name in (".", ".."):
        raise ValueError(f"Invalid output filename {raw_name!r}: filename must be a single non-empty basename")
    if "/" in name or "\\" in name:
        raise ValueError(f"Invalid output filename {raw_name!r}: path separators are not allowed")
    if pathlib.PureWindowsPath(name).drive:
        raise ValueError(f"Invalid output filename {raw_name!r}: drive prefixes are not allowed")

    candidate = pathlib.Path(name)
    if (
        candidate.is_absolute()
        or pathlib.PurePosixPath(name).is_absolute()
        or pathlib.PureWindowsPath(name).is_absolute()
        or candidate.name != name
        or len(candidate.parts) != 1
    ):
        raise ValueError(f"Invalid output filename {raw_name!r}: must be a single filename without directory components")

    if default_ext:
        ext = default_ext if default_ext.startswith(".") else f".{default_ext}"
        if not candidate.suffix:
            name = f"{name}{ext}"

    resolved_out = out_dir.expanduser().resolve()
    target = (resolved_out / name).resolve()
    if not target.is_relative_to(resolved_out) or target.parent != resolved_out:
        raise ValueError(
            f"Invalid output filename {raw_name!r}: resolved path {target} escapes output directory {resolved_out}"
        )
    return target


def resolve_safe_sidecar_path(out_dir: pathlib.Path, target: pathlib.Path) -> pathlib.Path:
    """Resolve the .meta.json sidecar path and verify it stays strictly inside out_dir."""
    resolved_out = out_dir.expanduser().resolve()
    sidecar = target.with_suffix(target.suffix + ".meta.json").resolve()
    if not sidecar.is_relative_to(resolved_out) or sidecar.parent != resolved_out:
        raise ValueError(
            f"Invalid sidecar path {sidecar}: escapes output directory {resolved_out}"
        )
    return sidecar


def cmd_download(args: argparse.Namespace) -> int:
    conv = args.conversation.strip()
    conv_norm = _norm_conv_id(conv)
    out_dir = pathlib.Path(args.out).expanduser().resolve()
    raw_name = args.name if args.name is not None else f"gemini-{conv_norm[:12] or 'image'}.png"
    try:
        target = resolve_safe_output_path(out_dir, raw_name, ".png")
        resolve_safe_sidecar_path(out_dir, target)
    except ValueError as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    ok, msg, meta = _download_via_cdp(
        conv, target, timeout=args.timeout, proxy_url=args.proxy, verbose=args.verbose,
    )
    if ok:
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return 0
    meta = dict(meta or {})
    meta.update({"ok": False, "error": msg, "output": str(target)})
    print(json.dumps(meta, ensure_ascii=False, indent=2), file=sys.stderr)
    return 1


# ---------------------------------------------------------------------------
# Legacy (deprecated, unstable) agent-browser download path — fallback only
# ---------------------------------------------------------------------------

def _download_via_agent_browser_legacy(
    conversation_id: str,
    target: pathlib.Path,
    cookie_str: str,
    download_only: bool = False,
) -> tuple[bool, str]:
    """DEPRECATED / unstable fallback: agent-browser lightbox > Download.

    2026-12-17 起仅作为 cdp-proxy blob-canvas 失败后的兜底：headless/注入 Cookie
    的浏览器经常不渲染生成图（naturalWidth=0），Download 菜单也常不产生下载事件。
    """
    ab = shutil.which("agent-browser") or "/opt/homebrew/bin/agent-browser"
    if not pathlib.Path(ab).exists():
        return False, "agent-browser not found (已弃用 fallback 也不可用)"

    pairs = []
    for pair in cookie_str.split(";"):
        if "=" not in pair:
            continue
        name, value = pair.split("=", 1)
        name, value = name.strip(), value.strip()
        if not name or not value:
            continue
        pairs.append((name, value))

    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".sh", delete=False, dir="/tmp") as f:
        for name, value in pairs:
            secure = "true" if name.startswith("__Secure-") or name.startswith("__Host-") else "false"
            f.write(f'agent-browser cookies set {name} "{value}" --url https://gemini.google.com --secure {secure}\n')
        tmp = f.name
    os.chmod(tmp, 0o600)
    subprocess.run(["bash", tmp], capture_output=True, timeout=120)
    os.unlink(tmp)

    downloads = pathlib.Path.home() / "Downloads"
    baseline = set()
    try:
        baseline = {p.name for p in downloads.glob("watermarked_img_*")}
    except Exception:
        pass

    conv_id = _norm_conv_id(conversation_id)
    conv_url = f"https://gemini.google.com/app/{conv_id}"
    subprocess.run([ab, "open", conv_url], capture_output=True, timeout=30)
    time.sleep(10)

    for _ in range(3):
        subprocess.run([ab, "scroll", "down", "3000"], capture_output=True, timeout=10)
        time.sleep(2)

    img_clicked = False
    for sel in ["img.image", "[class*='image animate'] img", "img[class*='image']"]:
        try:
            r = subprocess.run([ab, "click", sel], capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                img_clicked = True
                break
        except subprocess.TimeoutExpired:
            continue
    if not img_clicked:
        snap = subprocess.run([ab, "snapshot"], capture_output=True, text=True, timeout=15).stdout
        for m in re.finditer(r'button \[ref=(e\d+)\]:\s*\n\s*- img', snap):
            subprocess.run([ab, "click", m.group(1)], capture_output=True, timeout=10)
            img_clicked = True
            break
    time.sleep(3)
    if not img_clicked:
        return False, "generated image button not found (img lazy-loaded and no button matched)"

    snap = subprocess.run([ab, "snapshot"], capture_output=True, text=True, timeout=15).stdout
    more_ref = dl_ref = None
    for line in snap.splitlines():
        if "More options" in line and "ref=" in line and not more_ref:
            m = re.search(r"ref=(e\d+)", line)
            if m:
                more_ref = m.group(1)
        if 'menuitem "Download"' in line and "ref=" in line and not dl_ref:
            m = re.search(r"ref=(e\d+)", line)
            if m:
                dl_ref = m.group(1)
    if not more_ref:
        return False, "More options button not found in lightbox"
    if not dl_ref:
        return False, "Download menuitem not found"

    subprocess.run([ab, "click", more_ref], capture_output=True, timeout=10)
    time.sleep(2)

    snap2 = subprocess.run([ab, "snapshot"], capture_output=True, text=True, timeout=15).stdout
    dl_ref2 = None
    for line in snap2.splitlines():
        if 'menuitem "Download"' in line and "ref=" in line:
            m = re.search(r"ref=(e\d+)", line)
            if m:
                dl_ref2 = m.group(1)
    if dl_ref2:
        dl_ref = dl_ref2
    subprocess.run([ab, "click", dl_ref], capture_output=True, timeout=10)
    time.sleep(8)

    candidates = []
    try:
        for p in downloads.glob("watermarked_img_*"):
            if p.name in baseline:
                continue
            try:
                candidates.append((p.stat().st_mtime, p))
            except OSError:
                pass
    except Exception:
        pass
    if not candidates:
        try:
            candidates = sorted(
                ((p.stat().st_mtime, p) for p in downloads.glob("watermarked_img_*")),
                key=lambda x: x[0], reverse=True,
            )
        except Exception:
            pass
    if not candidates:
        return False, "no watermarked_img file in ~/Downloads/ (legacy agent-browser fallback failed)"
    latest = max(candidates, key=lambda x: x[0])[1]
    target.write_bytes(latest.read_bytes())
    return True, f"agent-browser (deprecated fallback): lightbox > More options > Download ({latest.name})"


# ---------------------------------------------------------------------------
# agx image generation
# ---------------------------------------------------------------------------

def cmd_generate(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    lib, _ = load_library(repo)
    tmap = {t["id"]: t for t in lib["templates"]}
    if args.template not in tmap:
        sys.exit(f"未知模板 id: {args.template!r}；用 `list` 或 `recommend` 查看")
    t = tmap[args.template]

    subtemplate_title = None
    docs = parse_template_doc(repo)
    blocks = (docs.get(t["anchor"]) or {}).get("blocks", [])
    if args.subtemplate:
        hit = [
            b for b in blocks
            if args.subtemplate.lower() in b["title"].lower()
            or args.subtemplate == str(blocks.index(b) + 1)
        ]
        if not hit:
            sys.exit(
                f"模板 {t['id']} 的 anchor={t['anchor']} 下没有子模板 {args.subtemplate!r}；"
                f"可用: {[b['title'] for b in blocks]}"
            )
        subtemplate_title = hit[0]["title"]

    prompt = ""
    if args.prompt_file:
        prompt = pathlib.Path(args.prompt_file).read_text(encoding="utf-8").strip()
    elif args.prompt:
        prompt = args.prompt.strip()
    elif getattr(args, "intent", None):
        sys.exit(
            "收到 --intent 但缺少 --prompt/--prompt-file：generate 不会自动生成完整 prompt。\n"
            f"请先运行 `agximg.py recommend \"{args.intent}\"` 选模板，用 `agximg.py show {args.template}` "
            "查看模板原文/JSON 进阶模板，由 Agent 填好完整 prompt 写入文件后再用 --prompt-file 传入。"
        )
    else:
        sys.exit(
            "需要 --prompt 或 --prompt-file（按所选模板结构填好的最终生图 prompt）；"
            "不知道选哪个模板可先运行 `agximg.py recommend \"<意图>\"`"
        )
    if not prompt:
        sys.exit("prompt 为空")

    # Layered aspect resolution: --aspect (cli) > template default > global default.
    final_prompt, aspect_info = resolve_aspect(prompt, args.template, getattr(args, "aspect", None))
    for w in aspect_info.get("warnings", []):
        print(f"[aspect] warning: {w}", file=sys.stderr)

    if getattr(args, "dry_run", False):
        print(f"[dry-run] template: {args.template}")
        print("[dry-run] aspect: " + json.dumps(aspect_info, ensure_ascii=False))
        print(f"[dry-run] final_prompt ({len(final_prompt)} chars):")
        print(final_prompt)
        return 0

    out_dir = pathlib.Path(args.out).expanduser().resolve()
    raw_name = args.name if args.name is not None else f"{args.template}.jpg"
    try:
        target = resolve_safe_output_path(out_dir, raw_name, ".jpg")
        resolve_safe_sidecar_path(out_dir, target)
    except ValueError as e:
        sys.exit(str(e))
    out_dir.mkdir(parents=True, exist_ok=True)

    # --- Use agx stream_gemini_turn to generate image ---
    sys.path.insert(0, AGX_MCP_MODULE)
    import agx_cli as ga

    state = ga.load_state()
    cookie = ga.load_cookie()
    captured: list[dict[str, Any]] = []

    def on_frame(snap: dict[str, Any], raw_ev: dict[str, Any]) -> None:
        captured.append(raw_ev)

    started = time.time()
    summary = ga.stream_gemini_turn(
        final_prompt,
        state, cookie,
        model=args.model or "hydrogen",
        effort=args.effort or "low",
        transport=args.transport or "http",
        feature_mode=args.feature_mode or "remy",
        timeout=args.timeout,
        persist_conversation=False,
        on_frame=on_frame,
    )
    elapsed = round(time.time() - started, 1)

    serving_url, img_meta = _find_serving_url(captured)
    conversation_id = _find_conversation_id(captured)
    model_actual = summary.get("modelAttributionName") or summary.get("meta", {}).get("model_display") or args.model

    # Download: primary = cdp-proxy blob URL + canvas; fallback = deprecated agent-browser.
    download_ok = False
    download_method = "not-attempted"
    download_errors: list[str] = []
    if conversation_id:
        ok_cdp, method_or_err, dmeta = _download_via_cdp(
            conversation_id, target, timeout=120, proxy_url=None, verbose=False,
        )
        if ok_cdp:
            download_ok = True
            download_method = method_or_err
            download_errors.extend(dmeta.get("warnings") or [])
        else:
            download_errors.append(f"cdp-proxy: {method_or_err}")
            print(
                f"[agx] cdp-proxy 下载失败: {method_or_err}\n[agx] 回退已弃用且不稳定的 agent-browser 路径…",
                file=sys.stderr,
            )
            if cookie:
                ok_ab, method_ab = _download_via_agent_browser_legacy(conversation_id, target, cookie)
                if ok_ab:
                    download_ok = True
                    download_method = method_ab
                else:
                    download_errors.append(f"agent-browser(legacy): {method_ab}")
            else:
                download_errors.append("agent-browser(legacy): 无 cookie 可用")
    elif serving_url:
        download_errors.append("未从 agx 响应提取到 conversationId，无法走 cdp-proxy 下载路径")
        print("[agx] 未提取到 conversationId，无法自动下载", file=sys.stderr)

    info = _image_info(target) if target.is_file() else {"format": "unknown", "width": None, "height": None, "bytes": 0}
    ok = download_ok and info["format"] in ("jpeg", "png", "webp") and info["bytes"] > 0

    meta = {
        "ok": ok,
        "template_id": t["id"],
        "template_title": _localized(t.get("title"), "zh") or _localized(t.get("title"), "en"),
        "template_anchor": t["anchor"],
        "subtemplate": subtemplate_title,
        "repo": str(repo),
        "intent": getattr(args, "intent", None),
        "prompt": final_prompt,
        "aspect": aspect_info,
        "output": str(target),
        "model": model_actual,
        "elapsed_seconds": elapsed,
        "serving_url": serving_url,
        "image_metadata": img_meta,
        "download_method": download_method,
        "download_ok": download_ok,
        "download_errors": download_errors,
        "image": info,
        "agx_summary_text": (summary.get("text") or summary.get("summary", {}).get("text") or "")[:500],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    if target.is_file():
        meta["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
    sidecar = resolve_safe_sidecar_path(out_dir, target)
    sidecar.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _find_serving_url(items: list[dict[str, Any]]) -> tuple[str | None, dict[str, Any] | None]:
    """Extract servingUrl and imageMetadata from raw stream items."""
    for item in items:
        blob = json.dumps(item, ensure_ascii=False)
        m = re.search(r"https://lh3\.googleusercontent\.com/(?:gg|gg-dl)/[A-Za-z0-9_-]+", blob)
        if m:
            serving_url = m.group(0)
            meta_m = re.search(r'"imageMetadata":\s*\{([^}]+)\}', blob)
            meta = {}
            if meta_m:
                try:
                    meta = json.loads("{" + meta_m.group(1) + "}")
                except Exception:
                    pass
            return serving_url, meta
    return None, None


def _find_conversation_id(items: list[dict[str, Any]]) -> str:
    """Extract conversationId from raw stream items."""
    for item in items:
        blob = json.dumps(item, ensure_ascii=False)
        m = re.search(r'"conversationId":\s*"([^"]+)"', blob)
        if m:
            return m.group(1)
    return ""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="模板库(内置 data/) + agx (Gemini web MCP) 生图")
    p.add_argument("--repo", help="awesome-gpt-image-2 仓库路径")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出 22 个模板").set_defaults(func=cmd_list)

    r = sub.add_parser("recommend", help="按自然语言意图给模板打分（自动选模板 + 默认子模板 + 默认画幅 + 置信度）")
    r.add_argument("intent", help="中文或英文意图（用户自然语言）")
    r.add_argument("--top", type=int, default=3, help="返回候选数（默认 3）")
    r.add_argument("--json", action="store_true", help="输出 JSON")
    r.set_defaults(func=cmd_recommend)

    s = sub.add_parser("search", help="关键词搜索模板")
    s.add_argument("query", help="关键词（中英文）")
    s.add_argument("--top", type=int, default=10, help="返回条数（默认 10）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(func=cmd_search)

    sh = sub.add_parser("show", help="查看模板原文、JSON 进阶模板、指导、避坑与示例案例")
    sh.add_argument("template", help="模板 id")
    sh.add_argument("--subtemplate", help="子模板标题子串或序号（默认优先 JSON 进阶模板）")
    sh.add_argument("--case-limit", type=int, default=2, help="示例案例数量（默认 2）")
    sh.add_argument("--max-chars", type=int, default=3000, help="子模板/案例 prompt 最大字符数（0=不限）")
    sh.add_argument("--json", action="store_true", help="输出 JSON")
    sh.set_defaults(func=cmd_show)

    g = sub.add_parser("generate", help="用选中的模板 prompt 调用 agx 生图（支持 --aspect 与 --dry-run）")
    g.add_argument("--template", required=True, help="模板 id（必须来自 style-library.json）")
    g.add_argument("--subtemplate", help="可选：docs/templates.md 中的子模板标题或序号（校验用）")
    g.add_argument("-p", "--prompt", help="按模板填好的最终 prompt")
    g.add_argument("--prompt-file", help="从文件读取最终 prompt")
    g.add_argument("--intent", help="原始用户意图（仅记录/缺失 prompt 时提示先 recommend；不会自动生成 prompt）")
    g.add_argument("--aspect", help="显式画幅：1:1|9:16|16:9|3:4|4:3|3:2|2:3|auto，或短语 vertical 9:16 portrait")
    g.add_argument("--dry-run", action="store_true", help="只解析/打印最终 prompt 与生效 aspect，不调用 agx、不写文件")
    g.add_argument("--name", help="输出文件名（默认 <template>.jpg）")
    g.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="输出目录（默认项目 outputs/）")
    g.add_argument("--model", default="hydrogen", help="agx 模型代号（hydrogen/neon/auto）")
    g.add_argument("--effort", default="low", help="思考强度（low/medium/high/max）")
    g.add_argument("--transport", default="http", choices=["http", "webchannel"], help="传输通道")
    g.add_argument("--feature-mode", default="remy", choices=["auto", "remy", "janus", "vesper", "chat"], help="Agent 子模式")
    g.add_argument("--timeout", type=int, default=300, help="agx 流式超时秒数")
    g.set_defaults(func=cmd_generate)

    d = sub.add_parser("download", help="通过 cdp-proxy + blob URL canvas 从已有 Gemini 会话导出图片")
    d.add_argument("--conversation", required=True, help="agx conversationId（c_xxx 或去掉 c_ 前缀的 xxx）")
    d.add_argument("--name", help="输出文件名（默认 gemini-<conv>.png；无后缀自动加 .png）")
    d.add_argument("--out", default=str(DEFAULT_OUT_DIR), help="输出目录（默认项目 outputs/）")
    d.add_argument("--timeout", type=int, default=120, help="等待会话页加载/图片渲染的秒数（默认 120）")
    d.add_argument("--proxy", default=DEFAULT_CDP_PROXY, help="cdp-proxy 地址（默认 http://localhost:3456 或 CDP_PROXY_URL）")
    d.add_argument("--verbose", action="store_true", help="打印 cdp 流程调试日志到 stderr")
    d.set_defaults(func=cmd_download)

    return p


def cmd_list(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    lib, _ = load_library(repo)
    defaults = load_aspect_defaults()
    for t in lib["templates"]:
        title = _localized(t.get("title"), "zh") or _localized(t.get("title"), "en")
        tdef = (defaults.get("template_defaults") or {}).get(t["id"]) or defaults.get("global_default", "1:1")
        print(
            f"{t['id']:<28} {title:<14} {t.get('category', ''):<24} "
            f"aspect={tdef:<5} anchor={t['anchor']}  cases={t.get('exampleCases')}"
        )
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
