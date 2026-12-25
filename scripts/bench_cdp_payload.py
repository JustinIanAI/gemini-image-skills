#!/usr/bin/env python3
"""Before-and-after stdlib benchmark for cdp-proxy blob payload decoding.

Compares:
  1. Baseline: RGBA canvas buffer + zlib PNG re-encoding + JSON.stringify +
     double json.loads + base64.b64decode.
  2. Optimized: direct blob data URL (no canvas RGBA / PNG re-encode) +
     single json.loads(raw_bytes) + _decode_data_url_image (with early
     release of intermediate strings).

Measures 1024x1024 and 1530x2720 payloads using only the Python 3.9+ stdlib.
"""

from __future__ import annotations

import base64
import gc
import importlib.util
import json
import struct
import time
import tracemalloc
import zlib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
AGX_SCRIPT = REPO_ROOT / "skills/agx-gemini-image/scripts/agximg.py"


def _load_agximg() -> Any:
    spec = importlib.util.spec_from_file_location("agximg_bench_mod", AGX_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _encode_rgba_to_png(width: int, height: int, rgba: bytes) -> bytes:
    """Encode a raw RGBA buffer to PNG using stdlib zlib (simulates canvas.toDataURL)."""
    stride = width * 4
    rows = bytearray((stride + 1) * height)
    for y in range(height):
        dst = y * (stride + 1)
        src = y * stride
        rows[dst] = 0  # filter type None
        rows[dst + 1 : dst + 1 + stride] = rgba[src : src + stride]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _make_synthetic_rgba(width: int, height: int) -> bytes:
    """Build a non-trivial RGBA image buffer with gradients and variation."""
    row = bytearray(width * 4)
    for x in range(width):
        base = x * 4
        row[base] = (x * 7) & 0xFF
        row[base + 1] = (x * 13 + 31) & 0xFF
        row[base + 2] = (x * 19 + 73) & 0xFF
        row[base + 3] = 255
    out = bytearray(width * height * 4)
    stride = width * 4
    for y in range(height):
        shift = (y * 3) % stride
        dst = y * stride
        out[dst : dst + stride - shift] = row[shift:]
        if shift:
            out[dst + stride - shift : dst + stride] = row[:shift]
    return bytes(out)


def _bench_baseline_decode(http_wire_bytes: bytes) -> tuple[float, int, bytes]:
    """Baseline Python decode: decode UTF-8 -> json.loads -> json.loads -> b64decode."""
    gc.collect()
    tracemalloc.start()
    t0 = time.perf_counter()
    raw_text = http_wire_bytes.decode("utf-8", "replace")
    outer = json.loads(raw_text)
    inner = json.loads(outer["value"])
    b64 = inner.get("base64") or ""
    raw = base64.b64decode(b64, validate=True)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return elapsed_ms, peak, raw


def _bench_optimized_decode(agximg: Any, http_wire_bytes: bytes) -> tuple[float, int, bytes]:
    """Optimized Python decode: single json.loads(bytes) -> _decode_data_url_image."""
    gc.collect()
    tracemalloc.start()
    t0 = time.perf_counter()
    outer = json.loads(http_wire_bytes)
    holder = [outer.pop("value")]
    del outer
    raw, info, err = agximg._decode_data_url_image(holder)
    assert err is None and raw is not None and info is not None
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return elapsed_ms, peak, raw


def run_benchmark() -> dict[str, Any]:
    agximg = _load_agximg()
    results: dict[str, Any] = {}
    for width, height in ((1024, 1024), (1530, 2720)):
        label = f"{width}x{height}"
        rgba = _make_synthetic_rgba(width, height)
        rgba_mib = len(rgba) / (1024 * 1024)

        t_enc = time.perf_counter()
        png_bytes = _encode_rgba_to_png(width, height, rgba)
        png_encode_ms = (time.perf_counter() - t_enc) * 1000.0
        del rgba

        b64_payload = base64.b64encode(png_bytes).decode("ascii")
        baseline_inner = json.dumps(
            {
                "width": width,
                "height": height,
                "mime": "image/png",
                "base64": b64_payload,
            }
        )
        baseline_wire = json.dumps({"value": baseline_inner}).encode("utf-8")
        optimized_wire = json.dumps({"value": f"data:image/png;base64,{b64_payload}"}).encode(
            "utf-8"
        )
        del baseline_inner, b64_payload

        base_ms, base_peak, base_raw = _bench_baseline_decode(baseline_wire)
        opt_ms, opt_peak, opt_raw = _bench_optimized_decode(agximg, optimized_wire)
        assert base_raw == png_bytes
        assert opt_raw == png_bytes

        png_len = len(png_bytes)
        base_amp = base_peak / png_len
        opt_amp = opt_peak / png_len

        results[label] = {
            "rgba_mib_eliminated": round(rgba_mib, 2),
            "png_bytes": png_len,
            "png_encode_ms_eliminated": round(png_encode_ms, 2),
            "baseline_decode_ms": round(base_ms, 2),
            "optimized_decode_ms": round(opt_ms, 2),
            "baseline_peak_heap_x": round(base_amp, 2),
            "optimized_peak_heap_x": round(opt_amp, 2),
        }
    return results


def main() -> int:
    results = run_benchmark()
    print(json.dumps(results, indent=2))
    for label, row in results.items():
        if row["optimized_peak_heap_x"] >= 4.0:
            raise SystemExit(
                f"Peak heap amplification for {label} exceeded 4.0x: {row['optimized_peak_heap_x']}x"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
