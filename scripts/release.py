#!/usr/bin/env python3
"""Stdlib-only release validation and deterministic packaging script.

Validates `.claude-plugin/marketplace.json` (and `pyproject.toml` if present)
against a SemVer release tag, confirms every declared skill directory contains
`SKILL.md`, packages distinct per-plugin and combined marketplace `.tar.gz`
archives, and writes + verifies `SHA256SUMS.txt`.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import tarfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_REL_PATH = Path(".claude-plugin/marketplace.json")
SEMVER_RE = re.compile(r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
TAG_RE = re.compile(r"^v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PYPROJECT_VERSION_RE = re.compile(r'^version\s*=\s*["\']([^"\']+)["\']\s*$')

EXCLUDED_DIR_NAMES = frozenset({"__pycache__", ".git", ".mypy_cache", ".ruff_cache"})
EXCLUDED_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})
EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo"})

COMMON_DOC_FILES = ("README.md", "LICENSE", "ATTRIBUTION.md")
COMBINED_EXTRA_FILES = ("README.md", "LICENSE", "ATTRIBUTION.md", "pyproject.toml")


class ReleaseValidationError(ValueError):
    """Raised when release manifest, tag, or skill structure validation fails."""


def _parse_pyproject_version(pyproject_path: Path) -> str | None:
    if not pyproject_path.is_file():
        return None
    in_project_section = False
    for raw_line in pyproject_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_project_section = line == "[project]"
            continue
        if in_project_section:
            match = PYPROJECT_VERSION_RE.match(line)
            if match:
                return match.group(1)
    return None


def _resolve_within_repo(repo_root: Path, rel_path: str) -> Path:
    root_resolved = repo_root.resolve()
    candidate = (root_resolved / rel_path).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise ReleaseValidationError(f"Skill path escapes repository root: {rel_path!r}") from exc
    return candidate


def load_and_validate_manifest(
    repo_root: Path,
    tag: str | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Validate marketplace manifest, optional release tag, and skill paths.

    Returns ``(manifest_data, release_tag, release_version)``.
    """
    manifest_path = repo_root / MANIFEST_REL_PATH
    if not manifest_path.is_file():
        raise ReleaseValidationError(f"Missing manifest: {MANIFEST_REL_PATH}")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseValidationError(f"Failed to parse {MANIFEST_REL_PATH}: {exc}") from exc

    if not isinstance(manifest, dict):
        raise ReleaseValidationError(f"{MANIFEST_REL_PATH} must contain a JSON object")

    marketplace_name = manifest.get("name")
    if not isinstance(marketplace_name, str) or not SAFE_NAME_RE.match(marketplace_name):
        raise ReleaseValidationError(
            f"Invalid marketplace name in {MANIFEST_REL_PATH}: {marketplace_name!r}"
        )

    metadata = manifest.get("metadata")
    if not isinstance(metadata, dict):
        raise ReleaseValidationError(f"Missing 'metadata' object in {MANIFEST_REL_PATH}")

    version = metadata.get("version")
    if not isinstance(version, str) or not SEMVER_RE.match(version):
        raise ReleaseValidationError(
            f"metadata.version must be strict SemVer X.Y.Z, got {version!r}"
        )

    expected_tag = f"v{version}"
    if tag is not None:
        if not TAG_RE.match(tag):
            raise ReleaseValidationError(
                f"Release tag must match vX.Y.Z (SemVer without leading zeros), got {tag!r}"
            )
        if tag != expected_tag:
            raise ReleaseValidationError(
                f"Release tag {tag!r} does not match metadata.version {version!r} "
                f"(expected {expected_tag!r})"
            )
        release_tag = tag
    else:
        release_tag = expected_tag

    pyproject_version = _parse_pyproject_version(repo_root / "pyproject.toml")
    if pyproject_version is not None and pyproject_version != version:
        raise ReleaseValidationError(
            f"pyproject.toml version {pyproject_version!r} does not match "
            f"marketplace.json metadata.version {version!r}"
        )

    plugins = manifest.get("plugins")
    if not isinstance(plugins, list) or not plugins:
        raise ReleaseValidationError(f"Expected non-empty 'plugins' list in {MANIFEST_REL_PATH}")

    seen_names: set[str] = {marketplace_name}
    for idx, plugin in enumerate(plugins):
        if not isinstance(plugin, dict):
            raise ReleaseValidationError(f"Plugin entry at index {idx} must be a JSON object")

        plugin_name = plugin.get("name")
        if not isinstance(plugin_name, str) or not SAFE_NAME_RE.match(plugin_name):
            raise ReleaseValidationError(f"Invalid plugin name at index {idx}: {plugin_name!r}")
        if plugin_name in seen_names:
            raise ReleaseValidationError(
                f"Duplicate archive name {plugin_name!r} in {MANIFEST_REL_PATH}"
            )
        seen_names.add(plugin_name)

        skills = plugin.get("skills")
        if not isinstance(skills, list) or not skills:
            raise ReleaseValidationError(
                f"Plugin {plugin_name!r} must declare a non-empty 'skills' list"
            )

        for rel_skill in skills:
            if not isinstance(rel_skill, str) or not rel_skill.strip():
                raise ReleaseValidationError(
                    f"Plugin {plugin_name!r} contains invalid skill path: {rel_skill!r}"
                )
            skill_dir = _resolve_within_repo(repo_root, rel_skill)
            if not skill_dir.is_dir():
                raise ReleaseValidationError(
                    f"Plugin {plugin_name!r} skill directory does not exist: {rel_skill}"
                )
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.is_file():
                raise ReleaseValidationError(
                    f"Plugin {plugin_name!r} skill directory missing SKILL.md: {rel_skill}"
                )

    return manifest, release_tag, version


def _should_exclude(rel_path: Path) -> bool:
    if any(part in EXCLUDED_DIR_NAMES for part in rel_path.parts):
        return True
    if rel_path.name in EXCLUDED_FILE_NAMES:
        return True
    if rel_path.suffix in EXCLUDED_SUFFIXES:
        return True
    return False


def _collect_files(repo_root: Path, entries: list[Path]) -> list[Path]:
    """Collect sorted unique relative file paths under ``repo_root``."""
    root_resolved = repo_root.resolve()
    collected: set[Path] = set()

    for entry in entries:
        resolved = entry.resolve()
        if not resolved.exists() or resolved.is_symlink():
            continue
        resolved.relative_to(root_resolved)
        if resolved.is_file():
            rel = resolved.relative_to(root_resolved)
            if not _should_exclude(rel):
                collected.add(rel)
        elif resolved.is_dir():
            for path in sorted(resolved.rglob("*")):
                if path.is_symlink() or not path.is_file():
                    continue
                rel = path.resolve().relative_to(root_resolved)
                if not _should_exclude(rel):
                    collected.add(rel)

    return sorted(collected, key=lambda p: p.as_posix())


def _write_deterministic_tar_gz(
    repo_root: Path,
    rel_files: list[Path],
    archive_path: Path,
    top_dir: str,
) -> None:
    """Create a reproducible gzip-compressed tar archive."""
    with archive_path.open("wb") as raw_out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz_out:
            with tarfile.open(fileobj=gz_out, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for rel_file in rel_files:
                    src = repo_root / rel_file
                    arcname = f"{top_dir}/{rel_file.as_posix()}"
                    info = tar.gettarinfo(str(src), arcname=arcname)
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mtime = 0
                    info.mode = 0o755 if (info.mode & 0o111) else 0o644
                    with src.open("rb") as fh:
                        tar.addfile(info, fh)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def verify_checksums(output_dir: Path, checksum_file: Path) -> None:
    """Verify every entry in ``SHA256SUMS.txt`` matches the file on disk."""
    lines = checksum_file.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ReleaseValidationError(f"Checksum file is empty: {checksum_file}")

    for line in lines:
        parts = line.split("  ", 1)
        if len(parts) != 2:
            raise ReleaseValidationError(f"Malformed checksum line: {line!r}")
        expected_hash, filename = parts
        target = output_dir / filename
        if not target.is_file():
            raise ReleaseValidationError(f"Missing artifact listed in checksums: {filename}")
        actual_hash = _sha256_file(target)
        if actual_hash != expected_hash:
            raise ReleaseValidationError(
                f"SHA-256 mismatch for {filename}: expected {expected_hash}, got {actual_hash}"
            )


def build_release_artifacts(
    repo_root: Path,
    output_dir: Path,
    tag: str | None = None,
) -> dict[str, Any]:
    """Validate manifest and build per-plugin + marketplace tarballs and SHA256SUMS.txt."""
    manifest, release_tag, version = load_and_validate_manifest(repo_root, tag=tag)

    output_dir.mkdir(parents=True, exist_ok=True)
    for stale in list(output_dir.glob("*.tar.gz")) + [output_dir / "SHA256SUMS.txt"]:
        if stale.is_file():
            stale.unlink()

    shared_dir = repo_root / "skills/_shared"
    data_dir = repo_root / "data"
    docs_dir = repo_root / "docs"
    common_docs = [repo_root / name for name in COMMON_DOC_FILES if (repo_root / name).is_file()]
    combined_docs = [
        repo_root / name for name in COMBINED_EXTRA_FILES if (repo_root / name).is_file()
    ]

    archive_paths: list[Path] = []
    all_skill_dirs: list[Path] = []

    for plugin in manifest["plugins"]:
        plugin_name: str = plugin["name"]
        skill_dirs = [_resolve_within_repo(repo_root, rel) for rel in plugin["skills"]]
        all_skill_dirs.extend(skill_dirs)

        entries: list[Path] = list(skill_dirs)
        if shared_dir.is_dir():
            entries.append(shared_dir)
        if data_dir.is_dir():
            entries.append(data_dir)
        if docs_dir.is_dir():
            entries.append(docs_dir)
        entries.extend(common_docs)

        rel_files = _collect_files(repo_root, entries)
        top_dir = f"{plugin_name}-{release_tag}"
        archive_path = output_dir / f"{top_dir}.tar.gz"
        _write_deterministic_tar_gz(repo_root, rel_files, archive_path, top_dir=top_dir)
        archive_paths.append(archive_path)

    marketplace_name: str = manifest["name"]
    combined_entries: list[Path] = [repo_root / MANIFEST_REL_PATH, *all_skill_dirs]
    if shared_dir.is_dir():
        combined_entries.append(shared_dir)
    if data_dir.is_dir():
        combined_entries.append(data_dir)
    if docs_dir.is_dir():
        combined_entries.append(docs_dir)
    combined_entries.extend(combined_docs)

    combined_files = _collect_files(repo_root, combined_entries)
    combined_top_dir = f"{marketplace_name}-{release_tag}"
    combined_archive = output_dir / f"{combined_top_dir}.tar.gz"
    _write_deterministic_tar_gz(
        repo_root, combined_files, combined_archive, top_dir=combined_top_dir
    )
    archive_paths.append(combined_archive)

    archive_paths.sort(key=lambda p: p.name)
    checksum_lines = [f"{_sha256_file(path)}  {path.name}" for path in archive_paths]
    checksum_path = output_dir / "SHA256SUMS.txt"
    checksum_path.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

    verify_checksums(output_dir, checksum_path)

    return {
        "release_tag": release_tag,
        "release_version": version,
        "archives": [p.name for p in archive_paths],
        "checksum_file": checksum_path.name,
    }


def _write_github_output(output_file: Path, release_tag: str, release_version: str) -> None:
    with output_file.open("a", encoding="utf-8") as fh:
        fh.write(f"release_tag={release_tag}\n")
        fh.write(f"release_version={release_version}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Validate .claude-plugin/marketplace.json against a SemVer release tag "
            "and package deterministic release archives with SHA256SUMS.txt."
        )
    )
    parser.add_argument(
        "--tag",
        default=None,
        help="SemVer release tag to validate (e.g. v1.0.0). Defaults to v<metadata.version>.",
    )
    parser.add_argument(
        "--output-dir",
        default="dist/release",
        help="Directory where release archives and SHA256SUMS.txt will be written.",
    )
    parser.add_argument(
        "--repo-root",
        default=str(REPO_ROOT),
        help="Repository root directory (defaults to this repository).",
    )
    parser.add_argument(
        "--write-github-output",
        action="store_true",
        help="Append release_tag and release_version outputs to $GITHUB_OUTPUT if set.",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = (Path.cwd() / output_dir).resolve()

    try:
        result = build_release_artifacts(repo_root=repo_root, output_dir=output_dir, tag=args.tag)
    except ReleaseValidationError as exc:
        print(f"[FAIL] Release validation failed: {exc}", file=sys.stderr)
        return 1

    if args.write_github_output:
        gh_output = os.environ.get("GITHUB_OUTPUT")
        if gh_output:
            _write_github_output(
                Path(gh_output),
                release_tag=result["release_tag"],
                release_version=result["release_version"],
            )

    print(
        f"[PASS] Validated manifest for {result['release_tag']} (version {result['release_version']})"
    )
    for archive_name in result["archives"]:
        print(f"  - {output_dir / archive_name}")
    print(f"  - {output_dir / result['checksum_file']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
