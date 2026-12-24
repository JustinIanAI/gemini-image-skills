#!/usr/bin/env python3
"""gpt-image2-imagine-agy: awesome-gpt-image-2 templates + imagine-agy execution.

Template catalog comes from the vendored ./data directory (data/style-library.json,
data/cases.json, docs/templates.md; originally curated from the awesome-gpt-image-2
project — see ATTRIBUTION.md). Image generation is executed by the local
Antigravity CLI (`agy`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

SKILL_DIR = Path(__file__).resolve().parents[1]
# Vendored template data lives in ./data (originally from awesome-gpt-image-2;
# see ATTRIBUTION.md). Overridable with --repo or AWESOME_GPT_IMAGE2_DIR.
DEFAULT_REPO = Path(__file__).resolve().parents[3] / "data"
DEFAULT_MODEL = "Gemini 4 Hydrogen (Low)"


def repo_root(args: argparse.Namespace) -> Path:
    raw = getattr(args, "repo", None) or os.environ.get("AWESOME_GPT_IMAGE2_DIR")
    root = Path(raw).expanduser() if raw else DEFAULT_REPO
    root = root.resolve()
    if not (root / "style-library.json").is_file():
        sys.exit(f"找不到模板数据目录: {root} (默认 {DEFAULT_REPO}；用 --repo 或 AWESOME_GPT_IMAGE2_DIR 指定)")
    return root


def load_library(repo: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    lib = json.loads((repo / "style-library.json").read_text(encoding="utf-8"))
    cases_data = json.loads((repo / "cases.json").read_text(encoding="utf-8"))
    return lib, list(cases_data.get("cases") or [])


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


def cmd_list(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    lib, _ = load_library(repo)
    for t in lib["templates"]:
        title = t["title"].get("zh") or t["title"].get("en")
        print(f"{t['id']:<28} {title:<14} {t['category']:<24} anchor={t['anchor']}  cases={t['exampleCases']}")
    return 0


def _match_template(t: dict[str, Any], tokens: list[str]) -> bool:
    hay = " ".join(
        [
            t["id"],
            t["title"].get("zh", ""),
            t["title"].get("en", ""),
            t["category"],
            t.get("description", {}).get("zh", ""),
            t.get("description", {}).get("en", ""),
            " ".join(t.get("styles") or []),
            " ".join(t.get("scenes") or []),
            " ".join(t.get("tags") or []),
            " ".join(_as_list(t.get("useWhen", {}).get("zh"))),
            " ".join(_as_list(t.get("useWhen", {}).get("en"))),
        ]
    ).lower()
    return all(tok in hay for tok in tokens)


def cmd_search(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    lib, cases = load_library(repo)
    tokens = [x.lower() for x in re.split(r"\s+", args.query.strip()) if x]
    print("== Templates ==")
    for t in lib["templates"]:
        if _match_template(t, tokens):
            print(f"{t['id']:<28} {t['title'].get('zh')} | {t['category']} | cases={t['exampleCases']}")
    print("\n== Cases ==")
    shown = 0
    for c in cases:
        hay = " ".join([str(c.get("id")), str(c.get("title", "")), str(c.get("prompt", "")), " ".join(c.get("styles") or []), " ".join(c.get("scenes") or [])]).lower()
        if all(tok in hay for tok in tokens):
            print(f"case {c['id']:<4} {c.get('title', '')[:40]:<40} prompt={str(c.get('prompt', ''))[:90]!r}")
            shown += 1
            if shown >= args.limit:
                break
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    lib, cases = load_library(repo)
    tmap = {t["id"]: t for t in lib["templates"]}
    t = tmap.get(args.template_id)
    if not t:
        sys.exit(f"未知模板 {args.template_id!r}；可用模板见 `list`（共 {len(tmap)} 个）")
    docs = parse_template_doc(repo)
    print(f"# 模板: {t['title'].get('zh')} / {t['title'].get('en')}")
    print(f"id: {t['id']}\ncategory: {t['category']}\nanchor: {t['anchor']}\nstyles: {t.get('styles')}\nscenes: {t.get('scenes')}\ntags: {t.get('tags')}")
    print("\n## 用途 (useWhen)")
    print("- ZH: " + _join_zh(t.get("useWhen", {}).get("zh")))
    print("- EN: " + _join_zh(t.get("useWhen", {}).get("en"), "; "))
    print("\n## 指导 (guidance)")
    for x in _as_list(t.get("guidance", {}).get("zh")):
        print("- " + x)
    print("\n## 避坑 (pitfalls)")
    for x in _as_list(t.get("pitfalls", {}).get("zh")):
        print("- " + x)
    sec = docs.get(t["anchor"])
    print(f"\n## 模板原文 (docs/templates.md#{t['anchor']} - {sec['heading'] if sec else 'N/A'})")
    for idx, b in enumerate((sec or {}).get("blocks", []), 1):
        print(f"\n### 子模板 {idx}: {b['title']} ({b['lang']})\n```{b['lang']}\n{b['text']}\n```")
    cindex = {c["id"]: c for c in cases}
    print("\n## 示例案例")
    for cid in t.get("exampleCases", [])[: args.case_limit]:
        c = cindex.get(cid)
        if not c:
            continue
        print(f"\n### case {cid}: {c.get('title', '')} ({c.get('sourceLabel', '')})")
        prompt = str(c.get("prompt", ""))
        if len(prompt) > args.max_chars:
            prompt = prompt[: args.max_chars] + f"…(截断，共 {len(prompt)} 字符，用 --max-chars 调大)"
        print(prompt)
    return 0


def _image_info(path: Path) -> dict[str, Any]:
    data = path.read_bytes()[:32] if path.is_file() else b""
    fmt = "unknown"
    if data.startswith(b"\xff\xd8\xff"):
        fmt = "jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt = "png"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        fmt = "webp"
    dims = None
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as im:
            dims = list(im.size)
    except Exception:
        pass
    if dims is None and shutil.which("sips"):
        try:
            out = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True, text=True, timeout=20).stdout
            w = re.search(r"pixelWidth:\s*(\d+)", out)
            h = re.search(r"pixelHeight:\s*(\d+)", out)
            if w and h:
                dims = [int(w.group(1)), int(h.group(1))]
        except Exception:
            pass
    return {"format": fmt, "width": dims[0] if dims else None, "height": dims[1] if dims else None, "bytes": path.stat().st_size if path.is_file() else 0}


def resolve_safe_output_path(
    out_dir: Path,
    raw_name: str,
    default_ext: str,
) -> Path:
    """Validate an output filename and resolve it strictly inside out_dir."""
    if not isinstance(raw_name, str) or "\x00" in raw_name:
        raise ValueError(f"Invalid output filename {raw_name!r}: null bytes are not allowed")
    name = raw_name.strip()
    if not name or name in (".", ".."):
        raise ValueError(f"Invalid output filename {raw_name!r}: filename must be a single non-empty basename")
    if "/" in name or "\\" in name:
        raise ValueError(f"Invalid output filename {raw_name!r}: path separators are not allowed")
    if PureWindowsPath(name).drive:
        raise ValueError(f"Invalid output filename {raw_name!r}: drive prefixes are not allowed")

    candidate = Path(name)
    if (
        candidate.is_absolute()
        or PurePosixPath(name).is_absolute()
        or PureWindowsPath(name).is_absolute()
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


def resolve_safe_sidecar_path(out_dir: Path, target: Path) -> Path:
    """Resolve the .meta.json sidecar path and verify it stays strictly inside out_dir."""
    resolved_out = out_dir.expanduser().resolve()
    sidecar = target.with_suffix(target.suffix + ".meta.json").resolve()
    if not sidecar.is_relative_to(resolved_out) or sidecar.parent != resolved_out:
        raise ValueError(
            f"Invalid sidecar path {sidecar}: escapes output directory {resolved_out}"
        )
    return sidecar


def cmd_generate(args: argparse.Namespace) -> int:
    repo = repo_root(args)
    lib, _ = load_library(repo)
    tmap = {t["id"]: t for t in lib["templates"]}
    if args.template not in tmap:
        sys.exit(f"未知模板 id: {args.template!r}；用 `list` 查看 22 个模板")
    t = tmap[args.template]

    # subtemplate must also exist under the template's anchor in docs/templates.md
    subtemplate_title = None
    docs = parse_template_doc(repo)
    blocks = (docs.get(t["anchor"]) or {}).get("blocks", [])
    if args.subtemplate:
        hit = [b for b in blocks if args.subtemplate.lower() in b["title"].lower() or args.subtemplate == str(blocks.index(b) + 1)]
        if not hit:
            sys.exit(f"模板 {t['id']} 的 anchor={t['anchor']} 下没有子模板 {args.subtemplate!r}；可用: {[b['title'] for b in blocks]}")
        subtemplate_title = hit[0]["title"]

    prompt = ""
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
    elif args.prompt:
        prompt = args.prompt.strip()
    else:
        sys.exit("需要 --prompt 或 --prompt-file（按所选模板结构填好的最终生图 prompt）")
    if not prompt:
        sys.exit("prompt 为空")

    out_dir = Path(args.out).expanduser().resolve()
    raw_name = args.name if args.name is not None else f"{args.template}.jpg"
    try:
        target = resolve_safe_output_path(out_dir, raw_name, ".jpg")
        resolve_safe_sidecar_path(out_dir, target)
    except ValueError as e:
        sys.exit(str(e))
    out_dir.mkdir(parents=True, exist_ok=True)

    agy = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
    if not Path(agy).exists():
        sys.exit("找不到 agy CLI（imagine-agy 需要 ~/.local/bin/agy）")

    instruction = (
        f"Generate 1 image with generate_image and save it to exactly {target}: {prompt}\n"
        f"Then run: ls -la {target}\nDo nothing else."
    )
    cmd = [
        agy,
        "-p",
        instruction,
        "--model",
        args.model,
        "--mode",
        args.mode,
        "--add-dir",
        str(out_dir),
        "--print-timeout",
        args.print_timeout,
    ]
    started = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout)
    elapsed = round(time.time() - started, 1)
    info = _image_info(target)
    ok = proc.returncode == 0 and info["format"] in ("jpeg", "png", "webp") and info["bytes"] > 0
    meta = {
        "ok": ok,
        "template_id": t["id"],
        "template_title": t["title"].get("zh") or t["title"].get("en"),
        "template_anchor": t["anchor"],
        "subtemplate": subtemplate_title,
        "repo": str(repo),
        "prompt": prompt,
        "output": str(target),
        "model": args.model,
        "elapsed_seconds": elapsed,
        "returncode": proc.returncode,
        "image": info,
        "agy_stdout_tail": "\n".join(proc.stdout.strip().splitlines()[-10:]),
        "agy_stderr_tail": "\n".join(proc.stderr.strip().splitlines()[-10:]),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    if target.is_file():
        meta["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
    sidecar = resolve_safe_sidecar_path(out_dir, target)
    sidecar.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="模板库(内置 data/) + imagine-agy 本地生图")
    p.add_argument("--repo", help="awesome-gpt-image-2 仓库路径")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="列出 22 个模板").set_defaults(func=cmd_list)

    sp = sub.add_parser("search", help="搜索模板与案例")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=12)
    sp.set_defaults(func=cmd_search)

    sh = sub.add_parser("show", help="查看模板说明、templates.md 原文与示例案例")
    sh.add_argument("template_id")
    sh.add_argument("--case-limit", type=int, default=3)
    sh.add_argument("--max-chars", type=int, default=2200)
    sh.set_defaults(func=cmd_show)

    g = sub.add_parser("generate", help="用选中的模板 prompt 调用 imagine-agy(agy CLI) 生图")
    g.add_argument("--template", required=True, help="模板 id（必须来自 style-library.json）")
    g.add_argument("--subtemplate", help="可选：docs/templates.md 中的子模板标题或序号（校验用）")
    g.add_argument("-p", "--prompt", help="按模板填好的最终 prompt")
    g.add_argument("--prompt-file", help="从文件读取最终 prompt")
    g.add_argument("--name", help="输出文件名（默认 <template>.jpg）")
    g.add_argument("--out", default=str(SKILL_DIR.parents[1] / "outputs"), help="输出目录（绝对路径）")
    g.add_argument("--model", default=DEFAULT_MODEL, help=f"agy 驱动模型（默认 {DEFAULT_MODEL}）")
    g.add_argument("--mode", default="auto", choices=["auto", "accept-edits", "plan"], help="agy 权限模式（默认 auto；无需 --dangerously-skip-permissions）")
    g.add_argument("--print-timeout", default="8m")
    g.add_argument("--timeout", type=int, default=600, help="子进程硬超时秒数")
    g.set_defaults(func=cmd_generate)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
