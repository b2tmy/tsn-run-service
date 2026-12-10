"""合格性判定与参数规划。

学校下发的 exerciseSetting 里有三条硬指标，全中才判有效（isValid=1）：
  时长 ∈ [startQualifiedTime, endQualifiedTime]（分钟，-1 表示不限）
  距离 >= totalRange（公里）
  步数 >= step（开启 isStepRecursion 时按超出距离等比放大）
"""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping, Optional


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def total_range_meters(setting: Mapping[str, Any]) -> float:
    return _as_float(setting.get("totalRange"), 0.0) * 1000.0


def required_steps(setting: Mapping[str, Any], distance_m: float) -> int:
    step = _as_int(setting.get("step"), 0)
    if _as_int(setting.get("isStepRecursion"), 0):
        total = total_range_meters(setting)
        if total > 0 and distance_m > total:
            try:
                return int(math.ceil(step * (distance_m / total)))
            except (OverflowError, ValueError):
                return step
    return step


def adaptive_end_qualified_time(setting: Mapping[str, Any], distance_m: float) -> int:
    end_q = _as_int(setting.get("endQualifiedTime"), -1)
    total = total_range_meters(setting)
    if end_q != -1 and total > 0 and distance_m > total:
        try:
            return int(math.ceil(end_q * (distance_m / total)))
        except (OverflowError, ValueError):
            return end_q
    return end_q


def is_valid(setting: Mapping[str, Any], elapsed_s: float, distance_m: float, steps: int) -> bool:
    start_q = _as_int(setting.get("startQualifiedTime"), 0)
    end_q = adaptive_end_qualified_time(setting, distance_m)
    ok_time = elapsed_s >= start_q * 60
    if not ok_time and end_q != -1:
        ok_time = elapsed_s <= end_q * 60
    return bool(
        ok_time
        and distance_m >= total_range_meters(setting)
        and steps >= required_steps(setting, distance_m)
    )


def qualification_detail(setting: Mapping[str, Any], elapsed_s: float, distance_m: float, steps: int) -> Dict[str, Any]:
    return {
        "endQualifiedTime_min": adaptive_end_qualified_time(setting, distance_m),
        "elapsed_s": round(elapsed_s, 1),
        "totalRange_m": total_range_meters(setting),
        "distance_m": round(distance_m, 1),
        "required_steps": required_steps(setting, distance_m),
        "steps": steps,
        "isValid": 1 if is_valid(setting, elapsed_s, distance_m, steps) else 0,
    }


def plan_time_bounds(setting: Mapping[str, Any], distance_m: float, headroom_s: float = 20.0) -> Dict[str, Any]:
    """把计划用时夹进合格区间，避免踩边界被判无效。"""
    start_q = _as_int(setting.get("startQualifiedTime"), 0)
    end_q = adaptive_end_qualified_time(setting, distance_m)
    min_s = start_q * 60 + headroom_s if start_q > 0 else headroom_s
    max_s = end_q * 60 - headroom_s if end_q != -1 else None
    return {"min_s": round(min_s, 1), "max_s": None if max_s is None else round(max_s, 1),
            "feasible": max_s is None or max_s > min_s}


def plan_step_stride(setting: Mapping[str, Any], distance_m: float,
                     min_stride_m: float = 0.55, max_stride_m: float = 1.50) -> Dict[str, Any]:
    """反推步幅，让总步数刚好覆盖学校的 step 要求。"""
    required = required_steps(setting, distance_m)
    if required <= 0 or distance_m <= 0:
        return {"stride_m": None, "required_steps": required, "achievable": True, "steps_at_stride": None}
    stride = min(max_stride_m, max(min_stride_m, distance_m / required))
    steps = int(distance_m / stride)
    return {"stride_m": round(stride, 4), "required_steps": required,
            "achievable": steps >= required, "steps_at_stride": steps}


def build_submit_extras(setting: Mapping[str, Any], *, elapsed_s: float, distance_m: float,
                        steps: int, user_open_develop: Any = False, offline: int = 0) -> Dict[str, Any]:
    extras: Dict[str, Any] = {
        "d": (1 if user_open_develop else 0) + int(offline or 0),
        "f": 0, "m": 0, "h": 0,
        "isValid": 1 if is_valid(setting, elapsed_s, distance_m, steps) else 0,
    }
    rid = setting.get("remarkId")
    if rid not in (None, "", 0, "0"):
        extras["remarkId"] = str(rid)
    return extras
