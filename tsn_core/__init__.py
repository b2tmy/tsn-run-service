"""体适能校园跑核心模块。"""
from .track import build_track, allocate_buckets, to_legacy_points
from .path_synth import synth_loop
from .payload import (
    qualification_detail,
    plan_step_stride,
    plan_time_bounds,
    build_submit_extras,
)

__all__ = [
    "build_track",
    "allocate_buckets",
    "to_legacy_points",
    "synth_loop",
    "qualification_detail",
    "plan_step_stride",
    "plan_time_bounds",
    "build_submit_extras",
]
