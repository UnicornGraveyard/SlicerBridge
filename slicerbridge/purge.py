"""Bambu directional purge volumes. A matrix is row-major per nozzle."""
from __future__ import annotations

import math


def volumes(cfg: dict, size: int, limit: int | None = None) -> list[float]:
    raw = cfg.get("flush_volumes_matrix")
    if (not size or not isinstance(raw, list) or not raw or len(raw) % (size * size)
            or (limit and len(raw) > limit * size * size)):
        raise ValueError(f"flush_volumes_matrix needs {size} x {size} values per block for this printer")
    try:
        values = [float(v) for v in raw if not isinstance(v, bool)]
    except (TypeError, ValueError, OverflowError):
        values = []
    if len(values) != len(raw) or any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError("flush_volumes_matrix needs finite, nonnegative volumes")
    return values


def capacity(tpl: dict) -> int:
    return max(1, len(tpl.get("nozzle_diameter") or []), len(tpl.get("flush_multiplier") or []))


def same_layout(src: dict, tpl: dict) -> bool:
    return bool(tpl.get("printer_settings_id") and tpl.get("nozzle_diameter")
                and src.get("printer_settings_id") == tpl["printer_settings_id"]
                and src.get("nozzle_diameter") == tpl["nozzle_diameter"]
                and src.get("nozzle_volume_type") == tpl.get("nozzle_volume_type"))


def validate(cfg: dict, tpl: dict) -> None:
    """Require purge evidence for each nozzle shared by multiple slots.

    Some Bambu versions store one common matrix. A dedicated nozzle
    doesn't switch colors. Don't infer a dedicated nozzle from a bad map.
    """
    size = len(cfg.get("filament_colour", []))
    count = capacity(tpl)
    values = volumes(cfg, size, count)
    blocks = len(values) // (size * size)
    if blocks not in (1, count):
        raise ValueError("flush_volumes_matrix has an incomplete set of nozzle blocks")
    multipliers = cfg.get("flush_multiplier", ["1"])
    if not isinstance(multipliers, list) or len(multipliers) != blocks:
        raise ValueError("flush_volumes_matrix needs one flush_multiplier per block")
    try:
        factors = [float(v) for v in multipliers if not isinstance(v, bool)]
    except (TypeError, ValueError, OverflowError):
        factors = []
    if len(factors) != blocks or any(not math.isfinite(v) or v < 0 for v in factors):
        raise ValueError("invalid flush_multiplier for flush_volumes_matrix")
    mapping = cfg.get("filament_map")
    if (not isinstance(mapping, list) or len(mapping) != size
            or any(str(v) not in {str(i+1) for i in range(count)} for v in mapping)):
        mapping = [1] * size
    for nozzle in set(map(int, mapping)):
        slots = [i for i, v in enumerate(mapping) if int(v) == nozzle]
        offset = (nozzle - 1) * size * size if blocks > 1 else 0
        if len(slots) > 1 and (not factors[nozzle - 1 if blocks > 1 else 0] or
                               not any(values[offset + i * size + j] for i in slots for j in slots if i != j)):
            raise ValueError(f"flush_volumes_matrix has no purge for shared nozzle {nozzle}")


def compare(cfg: dict, tpl: dict, src: dict, used: list[int]) -> None:
    """Independently check every retained direction against a matching source."""
    if not same_layout(src, tpl):
        return
    n, k = len(src["filament_colour"]), len(used)
    before = volumes(src, n, capacity(tpl))
    after = volumes(cfg, k, capacity(tpl))
    if len(before) // (n * n) != len(after) // (k * k):
        raise ValueError("flush_volumes_matrix block count changed")
    blocks = len(before) // (n * n)
    factors = src.get("flush_multiplier")
    if factors is not None:
        if not isinstance(factors, list) or len(factors) not in (1, blocks):
            raise ValueError("flush_volumes_matrix has inconsistent source multipliers")
        expected = factors * blocks if len(factors) == 1 else factors
        if list(map(float, expected)) != list(map(float, cfg.get("flush_multiplier", ["1"]))):
            raise ValueError("flush_multiplier changed for a matching flush_volumes_matrix")
    for b in range(blocks):
        for a, i in enumerate(used):
            for c, j in enumerate(used):
                if after[b * k * k + a * k + c] != before[b * n * n + (i-1) * n + j-1]:
                    raise ValueError(f"flush_volumes_matrix block {b+1} changed for slots {i} to {j}")
