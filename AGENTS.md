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

# 3. Strict Ruff lint & format checks (configured in pyproject.toml; matches .github/workflows/ci.yml)
ruff check skills/ scripts/ tests/
ruff format --check skills/ scripts/ tests/

# 4. Static type checking (configured in pyproject.toml; matches .github/workflows/ci.yml)
mypy skills/ scripts/
```

## Pre-commit Hooks

Install and run the pinned pre-commit hooks locally:

```bash
pre-commit install
pre-commit run --all-files
```
