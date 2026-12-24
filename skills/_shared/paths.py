"""Shared output path and filename containment validation helpers (stdlib only)."""

from __future__ import annotations

import re
from pathlib import Path, PureWindowsPath

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_STRICT_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def resolve_safe_output_path(
    out_dir: Path,
    raw_name: str,
    default_ext: str,
    *,
    strict_chars: bool = False,
) -> Path:
    """Validate an output filename and resolve it strictly inside ``out_dir``.

    Rejects empty names, whitespace padding, control/null characters, ``.``/``..``,
    path separators (``/`` and ``\\``), Windows drive prefixes, absolute paths,
    multi-segment names, and symlinks resolving outside ``out_dir``.
    """
    if not isinstance(raw_name, str) or not raw_name:
        raise ValueError("无效输出文件名: 不能为空")
    if raw_name != raw_name.strip():
        raise ValueError(f"无效输出文件名 {raw_name!r}: 不允许首尾空白字符")
    if "\x00" in raw_name or any(ord(ch) < 32 for ch in raw_name):
        raise ValueError(f"无效输出文件名 {raw_name!r}: 包含非法控制字符或空字节")
    if "/" in raw_name or "\\" in raw_name:
        raise ValueError(f"无效输出文件名 {raw_name!r}: 不允许包含路径分隔符")
    if raw_name in (".", ".."):
        raise ValueError(f"无效输出文件名 {raw_name!r}: 不允许使用 '.' 或 '..'")
    if _DRIVE_PREFIX_RE.match(raw_name) or PureWindowsPath(raw_name).drive:
        raise ValueError(f"无效输出文件名 {raw_name!r}: 不允许包含盘符前缀")

    raw_path = Path(raw_name)
    if raw_path.is_absolute() or raw_path.name != raw_name or len(raw_path.parts) != 1:
        raise ValueError(f"无效输出文件名 {raw_name!r}: 必须是单个文件名")
    if strict_chars and not _STRICT_FILENAME_RE.fullmatch(raw_name):
        raise ValueError(f"无效输出文件名 {raw_name!r}: 仅允许字母、数字、点、下划线和连字符")

    ext = default_ext if default_ext.startswith(".") else f".{default_ext}"
    name = raw_name if raw_path.suffix else f"{raw_name}{ext}"

    resolved_out = out_dir.expanduser().resolve()
    candidate = resolved_out / name
    target = candidate.resolve()
    if not target.is_relative_to(resolved_out) or target.parent != resolved_out:
        raise ValueError(
            f"无效输出文件名 {raw_name!r}: 解析路径 {target} 超出输出目录 {resolved_out}"
        )
    return target


def ensure_safe_sidecar_path(out_dir: Path, target: Path) -> Path:
    """Compute and validate the ``.meta.json`` sidecar path inside ``out_dir``."""
    resolved_out = out_dir.expanduser().resolve()
    resolved_target = target.resolve()
    if not resolved_target.is_relative_to(resolved_out) or resolved_target.parent != resolved_out:
        raise ValueError(f"输出文件路径 {resolved_target} 超出允许的输出目录 {resolved_out}")
    sidecar_candidate = resolved_target.with_suffix(resolved_target.suffix + ".meta.json")
    resolved_sidecar = sidecar_candidate.resolve()
    if not resolved_sidecar.is_relative_to(resolved_out) or resolved_sidecar.parent != resolved_out:
        raise ValueError(f"sidecar 路径 {resolved_sidecar} 超出允许的输出目录 {resolved_out}")
    return resolved_sidecar
