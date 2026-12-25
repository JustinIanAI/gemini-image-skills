"""Unit tests for scripts/release.py and .github/workflows/release.yml guardrails."""

from __future__ import annotations

import importlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import scripts.release as _release
else:
    _repo_root_str = str(Path(__file__).resolve().parents[1])
    if _repo_root_str not in sys.path:
        sys.path.insert(0, _repo_root_str)
    _release = importlib.import_module("scripts.release")

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github/workflows/release.yml"
AGENTS_PATH = REPO_ROOT / "AGENTS.md"

ReleaseValidationError = _release.ReleaseValidationError
build_release_artifacts = _release.build_release_artifacts
load_and_validate_manifest = _release.load_and_validate_manifest
verify_checksums = _release.verify_checksums


def _create_minimal_repo(
    root: Path, *, version: str = "1.0.0", include_pyproject: bool = True
) -> None:
    (root / ".claude-plugin").mkdir(parents=True)
    manifest = {
        "name": "gemini-image-skills",
        "owner": {"name": "JustinIanAI"},
        "metadata": {"description": "Test marketplace", "version": version},
        "plugins": [
            {
                "name": "agx-gemini-image",
                "description": "agx plugin",
                "source": "./",
                "strict": False,
                "skills": ["./skills/agx-gemini-image"],
            },
            {
                "name": "imagine-agy",
                "description": "agy plugin",
                "source": "./",
                "strict": False,
                "skills": ["./skills/imagine-agy"],
            },
        ],
    }
    (root / ".claude-plugin/marketplace.json").write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )
    for skill in ("agx-gemini-image", "imagine-agy"):
        skill_dir = root / "skills" / skill
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(f"# {skill}\n", encoding="utf-8")
    shared = root / "skills/_shared"
    shared.mkdir(parents=True)
    (shared / "__init__.py").write_text("", encoding="utf-8")
    (root / "data").mkdir(parents=True)
    (root / "data/style-library.json").write_text("{}", encoding="utf-8")
    (root / "docs").mkdir(parents=True)
    (root / "docs/templates.md").write_text("# templates\n", encoding="utf-8")
    (root / "README.md").write_text("# readme\n", encoding="utf-8")
    (root / "LICENSE").write_text("MIT\n", encoding="utf-8")
    if include_pyproject:
        (root / "pyproject.toml").write_text(
            f'[project]\nname = "gemini-image-skills"\nversion = "{version}"\n',
            encoding="utf-8",
        )


class TestReleaseScript(unittest.TestCase):
    def test_build_release_artifacts_real_repo_v1_0_0(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            out1 = Path(tmp1) / "release"
            out2 = Path(tmp2) / "release"

            result1 = build_release_artifacts(REPO_ROOT, out1, tag="v1.0.0")
            result2 = build_release_artifacts(REPO_ROOT, out2, tag="v1.0.0")

            expected_archives = [
                "agx-gemini-image-v1.0.0.tar.gz",
                "gemini-image-skills-v1.0.0.tar.gz",
                "imagine-agy-v1.0.0.tar.gz",
            ]
            self.assertEqual(result1["release_tag"], "v1.0.0")
            self.assertEqual(result1["release_version"], "1.0.0")
            self.assertEqual(result1["archives"], expected_archives)
            self.assertEqual(result1["checksum_file"], "SHA256SUMS.txt")

            # Deterministic builds produce identical SHA256SUMS.txt
            sums1 = (out1 / "SHA256SUMS.txt").read_text(encoding="utf-8")
            sums2 = (out2 / "SHA256SUMS.txt").read_text(encoding="utf-8")
            self.assertEqual(sums1, sums2)
            self.assertEqual(result2["archives"], expected_archives)

            # Inspect archive contents
            with tarfile.open(out1 / "agx-gemini-image-v1.0.0.tar.gz", "r:gz") as tf:
                names = set(tf.getnames())
                self.assertIn("agx-gemini-image-v1.0.0/skills/agx-gemini-image/SKILL.md", names)
                self.assertIn("agx-gemini-image-v1.0.0/skills/_shared/catalog.py", names)
                self.assertIn("agx-gemini-image-v1.0.0/data/style-library.json", names)
                self.assertNotIn("agx-gemini-image-v1.0.0/skills/imagine-agy/SKILL.md", names)

            with tarfile.open(out1 / "imagine-agy-v1.0.0.tar.gz", "r:gz") as tf:
                names = set(tf.getnames())
                self.assertIn("imagine-agy-v1.0.0/skills/imagine-agy/SKILL.md", names)
                self.assertIn("imagine-agy-v1.0.0/skills/_shared/catalog.py", names)
                self.assertNotIn("imagine-agy-v1.0.0/skills/agx-gemini-image/SKILL.md", names)

            with tarfile.open(out1 / "gemini-image-skills-v1.0.0.tar.gz", "r:gz") as tf:
                names = set(tf.getnames())
                self.assertIn("gemini-image-skills-v1.0.0/.claude-plugin/marketplace.json", names)
                self.assertIn("gemini-image-skills-v1.0.0/skills/agx-gemini-image/SKILL.md", names)
                self.assertIn("gemini-image-skills-v1.0.0/skills/imagine-agy/SKILL.md", names)

    def test_rejects_mismatched_and_malformed_tags(self) -> None:
        for bad_tag in ("v1.0.1", "1.0.0", "v1.0", "v01.0.0", "v1.0.0-rc1", "v1.0.0;id"):
            with self.subTest(bad_tag=bad_tag):
                with self.assertRaises(ReleaseValidationError):
                    load_and_validate_manifest(REPO_ROOT, tag=bad_tag)

    def test_cli_fails_on_mismatched_tag_and_creates_no_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "release"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts/release.py"),
                    "--tag",
                    "v1.0.1",
                    "--output-dir",
                    str(out_dir),
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("does not match metadata.version", proc.stderr)
            self.assertFalse(out_dir.exists())

    def test_rejects_missing_skill_md_and_missing_skill_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_minimal_repo(root)
            (root / "skills/imagine-agy/SKILL.md").unlink()
            with self.assertRaisesRegex(ReleaseValidationError, "missing SKILL.md"):
                load_and_validate_manifest(root, tag="v1.0.0")

            shutil.rmtree(root / "skills/imagine-agy")
            with self.assertRaisesRegex(ReleaseValidationError, "does not exist"):
                load_and_validate_manifest(root, tag="v1.0.0")

    def test_rejects_skill_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_minimal_repo(root)
            manifest_path = root / ".claude-plugin/marketplace.json"
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            data["plugins"][0]["skills"] = ["../outside"]
            manifest_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ReleaseValidationError, "escapes repository root"):
                load_and_validate_manifest(root, tag="v1.0.0")

    def test_works_without_pyproject_and_rejects_mismatched_pyproject(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_minimal_repo(root, version="1.0.0", include_pyproject=False)
            out_dir = root / "dist/release"
            result = build_release_artifacts(root, out_dir, tag="v1.0.0")
            self.assertEqual(result["release_tag"], "v1.0.0")

            (root / "pyproject.toml").write_text(
                '[project]\nname = "gemini-image-skills"\nversion = "2.0.0"\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ReleaseValidationError, "pyproject.toml version"):
                load_and_validate_manifest(root, tag="v1.0.0")

    def test_verify_checksums_detects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _create_minimal_repo(root)
            out_dir = root / "dist/release"
            build_release_artifacts(root, out_dir, tag="v1.0.0")

            archive = out_dir / "imagine-agy-v1.0.0.tar.gz"
            archive.write_bytes(archive.read_bytes() + b"tampered")
            with self.assertRaisesRegex(ReleaseValidationError, "SHA-256 mismatch"):
                verify_checksums(out_dir, out_dir / "SHA256SUMS.txt")


class TestReleaseWorkflowSecurityAndDocs(unittest.TestCase):
    def test_workflow_permissions_structure_and_no_run_interpolation(self) -> None:
        text = WORKFLOW_PATH.read_text(encoding="utf-8")

        # Top-level permissions are read-only
        self.assertRegex(text, r"(?m)^permissions:\n  contents: read\n")

        # Separate validate-and-package and publish jobs with dependency
        self.assertRegex(text, r"(?m)^  validate-and-package:\n")
        self.assertRegex(text, r"(?m)^  publish:\n")
        self.assertIn("needs: validate-and-package", text)

        # Write permissions appear only inside publish job
        publish_idx = text.index("\n  publish:\n")
        before_publish = text[:publish_idx]
        publish_section = text[publish_idx:]

        for perm in ("contents: write", "id-token: write", "attestations: write"):
            self.assertNotIn(perm, before_publish)
            self.assertIn(perm, publish_section)

        # Provenance attestation step is present for archives and checksums
        self.assertIn("actions/attest-build-provenance@", publish_section)
        self.assertIn("dist/release/*.tar.gz", publish_section)
        self.assertIn("dist/release/SHA256SUMS.txt", publish_section)

        # Ensure no run: block contains inline ${{ ... }} interpolation
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            match = re.match(r"^(\s*)run:\s*(.*)$", line)
            if match:
                indent = len(match.group(1))
                rest = match.group(2)
                self.assertNotIn(
                    "${{",
                    rest,
                    f"Inline expression found in run: line {i + 1}: {line}",
                )
                if rest.strip() in ("|", ">", "|-", ">-"):
                    i += 1
                    while i < len(lines):
                        body_line = lines[i]
                        if (
                            body_line.strip()
                            and (len(body_line) - len(body_line.lstrip(" "))) <= indent
                        ):
                            break
                        self.assertNotIn(
                            "${{",
                            body_line,
                            f"Inline expression found in run block at line {i + 1}: {body_line}",
                        )
                        i += 1
                    continue
            i += 1

    def test_agents_md_documents_exact_release_commands(self) -> None:
        agents_text = AGENTS_PATH.read_text(encoding="utf-8")
        workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")

        self.assertIn(
            "python3 scripts/release.py --tag v1.0.0 --output-dir dist/release", agents_text
        )
        self.assertIn("(cd dist/release && sha256sum -c SHA256SUMS.txt)", agents_text)
        self.assertIn("python3 scripts/release.py", workflow_text)
        self.assertIn("(cd dist/release && sha256sum -c SHA256SUMS.txt)", workflow_text)


if __name__ == "__main__":
    unittest.main()
