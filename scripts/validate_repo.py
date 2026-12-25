#!/usr/bin/env python3
"""Zero-dependency offline validation for JustinIanAI/gemini-image-skills.

Checks:
1. py_compile across all Python files under skills/ (including skills/_shared/) and scripts/.
2. JSON syntax for data/style-library.json, data/cases.json, data/example-cases.json,
   skills/agx-gemini-image/aspect_defaults.json, and .claude-plugin/marketplace.json.
3. Cross-file catalog integrity across the 22 templates, aspect_defaults.json,
   docs/templates.md anchors, and .claude-plugin/marketplace.json skill paths.
4. Offline CLI smoke checks for agximg.py and gptimg.py.
"""

from __future__ import annotations

import importlib
import json
import py_compile
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from _shared import catalog as _catalog
else:
    _skills_dir = str(Path(__file__).resolve().parents[1] / "skills")
    if _skills_dir not in sys.path:
        sys.path.insert(0, _skills_dir)
    _catalog = importlib.import_module("_shared.catalog")

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / "skills"
build_example_cases_data = _catalog.build_example_cases_data
parse_template_doc = _catalog.parse_template_doc


def _check_py_compile() -> list[str]:
    errors: list[str] = []
    targets = sorted(SKILLS_DIR.rglob("*.py")) + sorted((REPO_ROOT / "scripts").glob("*.py"))
    if not targets:
        return ["No Python files found under skills/ or scripts/"]
    for path in targets:
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append(f"py_compile failed for {path.relative_to(REPO_ROOT)}: {exc}")
    return errors


def _load_json(rel_path: str, errors: list[str]) -> Any:
    path = REPO_ROOT / rel_path
    if not path.is_file():
        errors.append(f"Missing required JSON file: {rel_path}")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"Invalid JSON in {rel_path}: {exc}")
        return None


def _check_json_and_catalog() -> list[str]:
    errors: list[str] = []
    style_lib = _load_json("data/style-library.json", errors)
    cases_data = _load_json("data/cases.json", errors)
    example_cases_data = _load_json("data/example-cases.json", errors)
    aspect_defaults = _load_json("skills/agx-gemini-image/aspect_defaults.json", errors)
    marketplace = _load_json(".claude-plugin/marketplace.json", errors)

    if errors:
        return errors

    templates = style_lib.get("templates") if isinstance(style_lib, dict) else None
    if not isinstance(templates, list) or len(templates) != 22:
        count = len(templates) if isinstance(templates, list) else "invalid"
        errors.append(f"Expected 22 templates in data/style-library.json, found {count}")
        return errors

    cases = cases_data.get("cases") if isinstance(cases_data, dict) else None
    if not isinstance(cases, list) or not cases:
        errors.append("Expected non-empty 'cases' list in data/cases.json")

    expected_example_cases = build_example_cases_data(REPO_ROOT / "data")
    if example_cases_data != expected_example_cases:
        errors.append(
            "data/example-cases.json does not match style-library.json and cases.json; "
            "run python3 scripts/build_example_cases.py"
        )

    supported_codes = set(aspect_defaults.get("supported_codes") or []) - {"auto"}
    template_defaults = aspect_defaults.get("template_defaults") or {}
    docs = parse_template_doc(REPO_ROOT / "data")

    for t in templates:
        tid = t.get("id")
        anchor = t.get("anchor")
        if tid not in template_defaults:
            errors.append(
                f"Template {tid!r} missing from skills/agx-gemini-image/aspect_defaults.json"
            )
        elif template_defaults[tid] not in supported_codes:
            errors.append(
                f"Template {tid!r} maps to unsupported aspect code {template_defaults[tid]!r}"
            )
        if not anchor or anchor not in docs:
            errors.append(f"Template {tid!r} anchor {anchor!r} not found in docs/templates.md")
        elif not docs[anchor].get("blocks"):
            errors.append(
                f"Template {tid!r} anchor {anchor!r} has 0 parsed blocks in docs/templates.md"
            )

    plugins = marketplace.get("plugins") if isinstance(marketplace, dict) else None
    if not isinstance(plugins, list) or not plugins:
        errors.append("Expected non-empty 'plugins' list in .claude-plugin/marketplace.json")
    else:
        for plugin in plugins:
            for rel_skill in plugin.get("skills") or []:
                skill_dir = (REPO_ROOT / rel_skill).resolve()
                if not skill_dir.is_dir():
                    errors.append(f"Marketplace skill directory does not exist: {rel_skill}")
                elif not (skill_dir / "SKILL.md").is_file():
                    errors.append(f"Marketplace skill directory missing SKILL.md: {rel_skill}")

    return errors


def _check_cli_smoke() -> list[str]:
    errors: list[str] = []
    agx = str(REPO_ROOT / "skills/agx-gemini-image/scripts/agximg.py")
    gpt = str(REPO_ROOT / "skills/imagine-agy/scripts/gptimg.py")

    commands: list[tuple[str, list[str]]] = [
        ("agximg list", [sys.executable, agx, "list"]),
        (
            "agximg recommend",
            [sys.executable, agx, "recommend", "生成一张城市生态系统图谱信息图"],
        ),
        ("agximg search", [sys.executable, agx, "search", "海报 字体"]),
        ("agximg show", [sys.executable, agx, "show", "infographic-engine"]),
        (
            "agximg generate --dry-run",
            [
                sys.executable,
                agx,
                "generate",
                "--template",
                "infographic-engine",
                "--prompt",
                "offline smoke test diagram",
                "--aspect",
                "9:16",
                "--dry-run",
            ],
        ),
        ("gptimg list", [sys.executable, gpt, "list"]),
        ("gptimg search", [sys.executable, gpt, "search", "海报 字体"]),
        ("gptimg show", [sys.executable, gpt, "show", "poster-layout-system"]),
    ]

    for label, cmd in commands:
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            errors.append(
                f"CLI smoke check '{label}' failed (rc={proc.returncode}): "
                f"{proc.stderr.strip() or proc.stdout.strip()[:200]}"
            )
    return errors


def main() -> int:
    checks = [
        ("py_compile", _check_py_compile),
        ("json & catalog integrity", _check_json_and_catalog),
        ("offline CLI smoke tests", _check_cli_smoke),
    ]
    all_errors: list[str] = []
    for name, fn in checks:
        errs = fn()
        if errs:
            print(f"[FAIL] {name}:", file=sys.stderr)
            for err in errs:
                print(f"  - {err}", file=sys.stderr)
            all_errors.extend(errs)
        else:
            print(f"[PASS] {name}")

    if all_errors:
        print(f"\nValidation failed with {len(all_errors)} error(s).", file=sys.stderr)
        return 1
    print("\nAll repository validation checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
