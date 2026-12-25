# Repository Guidelines for Contributors & Coding Agents

## Runtime Contract
- **Zero third-party Python runtime dependencies**: All scripts under `skills/` and `scripts/` must run on Python 3.9+ using the standard library only.
- **Offline CLI parity**: `list`, `recommend`, `search`, `show`, and `generate --dry-run` must run completely offline without `agx`, `agy`, Chrome, or network access.
- **Shared modules**: Shared helpers live under `skills/_shared/` without a `SKILL.md` so skill discovery does not treat `_shared` as a skill.

## Local Validation & Test Commands

Run these commands from the repository root before committing or opening a pull request:

```bash
# 1. Offline repository validation (matches .github/workflows/ci.yml)
python3 scripts/validate_repo.py

# 2. Standard-library unit test suite (matches .github/workflows/ci.yml)
python3 -m unittest discover -s tests -v

# 3. Strict Ruff lint & format checks (configured in pyproject.toml)
ruff check skills/ scripts/ tests/
ruff format --check skills/ scripts/ tests/

# 4. Static type checking (configured in pyproject.toml)
mypy skills/ scripts/
```

## Pre-commit Hooks

Install and run the pinned pre-commit hooks locally:

```bash
pre-commit install
pre-commit run --all-files
```

## Release Verification & Packaging

Before creating and pushing a SemVer release tag (`vX.Y.Z`), update `metadata.version` in `.claude-plugin/marketplace.json` (and `version` in `pyproject.toml`), then run the exact release validation, packaging, and checksum verification commands invoked by `.github/workflows/release.yml`:

```bash
# 1. Validate .claude-plugin/marketplace.json against the target tag and build release archives
python3 scripts/release.py --tag v1.0.0 --output-dir dist/release

# 2. Verify SHA-256 checksums for all packaged release archives
(cd dist/release && sha256sum -c SHA256SUMS.txt)
```

Replace `v1.0.0` with your target SemVer tag (`vX.Y.Z`). Pushing the matching git tag triggers `.github/workflows/release.yml` to run the read-only `validate-and-package` job followed by the `publish` job, which generates SLSA build provenance attestations and publishes the GitHub Release.
