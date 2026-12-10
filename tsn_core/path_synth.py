"""合成校园环线。

新账号没有历史跑步记录，或学校没下发打卡点时，用校园中心坐标合成一条环线：
  oval —— 带低频摆动的椭圆环（操场/湖边）
  rect —— 圆角矩形环（绕楼）
两者都叠加了逐点 GPS 抖动，避免出现完美圆弧这种一眼假的数据。
"""
from __future__ import annotations

import math
import random
from typing import List, Optional, Sequence, Tuple

from .track import EARTH_RADIUS_M, point_list_distance


def _meters_per_degree(lat: float) -> Tuple[float, float]:
    rad = math.radians(1.0)
    return rad * EARTH_RADIUS_M * math.cos(math.radians(lat)), rad * EARTH_RADIUS_M


def offset_point(lon: float, lat: float, dx_m: float, dy_m: float) -> List[float]:
    per_lon, per_lat = _meters_per_degree(lat)
    return [lon + dx_m / per_lon, lat + dy_m / per_lat]


def _oval(radius_m: float, count: int, wobble: float, rng: random.Random) -> List[Tuple[float, float]]:
    harmonics = [
        (rng.uniform(1.5, 3.0), rng.uniform(0, math.tau), rng.uniform(0.45, 1.0)),
        (rng.uniform(4.0, 6.0), rng.uniform(0, math.tau), rng.uniform(0.15, 0.4)),
    ]
    squash = rng.uniform(0.72, 0.95)
    ring = []
    for i in range(count):
        t = math.tau * i / count
        mod = 1.0 + sum(wobble * w * math.sin(f * t + p) for f, p, w in harmonics)
        r = radius_m * mod
        ring.append((r * math.cos(t), r * squash * math.sin(t)))
    return ring


def _rect(radius_m: float, count: int, wobble: float, rng: random.Random) -> List[Tuple[float, float]]:
    half_w = radius_m * rng.uniform(1.05, 1.35)
    half_h = radius_m * rng.uniform(0.65, 0.9)
    corner = min(half_w, half_h) * 0.35
    sx = max(0.0, 2 * (half_w - corner))
    sy = max(0.0, 2 * (half_h - corner))
    arc = math.pi * corner / 2
    perimeter = 2 * sx + 2 * sy + 4 * arc
    ring = []
    for i in range(count):
        s = perimeter * i / count
        if s < sx:
            x, y = -half_w + corner + s, half_h
        elif s < sx + arc:
            a = (s - sx) / arc * (math.pi / 2)
            x, y = half_w - corner + math.cos(a - math.pi / 2) * corner, half_h - corner + math.sin(a - math.pi / 2) * corner
        elif s < sx + arc + sy:
            x, y = half_w, half_h - corner - (s - sx - arc)
        elif s < sx + 2 * arc + sy:
            a = (s - sx - arc - sy) / arc * (math.pi / 2)
            x, y = half_w - corner + math.cos(a) * corner, -half_h + corner + math.sin(a) * corner
        elif s < 2 * sx + 2 * arc + sy:
            x, y = half_w - corner - (s - sx - 2 * arc - sy), -half_h
        elif s < 2 * sx + 3 * arc + sy:
            a = (s - 2 * sx - 2 * arc - sy) / arc * (math.pi / 2)
            x, y = -half_w + corner + math.cos(a + math.pi / 2) * corner, -half_h + corner + math.sin(a + math.pi / 2) * corner
        elif s < 2 * sx + 3 * arc + 2 * sy:
            x, y = -half_w, -half_h + corner + (s - 2 * sx - 3 * arc - sy)
        else:
            a = (s - 2 * sx - 3 * arc - 2 * sy) / arc * (math.pi / 2)
            x, y = -half_w + corner + math.cos(a + math.pi) * corner, half_h - corner + math.sin(a + math.pi) * corner
        phase = math.atan2(y, x)
        mod = 1.0 + wobble * math.sin(3 * phase + rng.uniform(-0.15, 0.15))
        ring.append((x * mod, y * mod))
    return ring


def synth_loop(
    center_lon: float,
    center_lat: float,
    *,
    radius_m: float = 130.0,
    target_length_m: Optional[float] = None,
    shape: str = "oval",
    point_spacing_m: float = 9.0,
    wobble: float = 0.06,
    noise_m: float = 1.1,
    seed: Optional[int] = None,
) -> List[List[float]]:
    if shape not in ("oval", "rect"):
        raise ValueError("shape 只能是 oval 或 rect")
    if radius_m <= 0:
        raise ValueError("radius_m 必须为正")
    builder = _oval if shape == "oval" else _rect

    geo: List[List[float]] = []
    for _ in range(3):
        count = max(48, int(2 * math.pi * radius_m / max(1.0, point_spacing_m)))
        ring = builder(radius_m, count, wobble, random.Random(seed))
        geo = [offset_point(center_lon, center_lat, x, y) for x, y in ring]
        geo.append(geo[0])
        actual = point_list_distance(geo)
        if not target_length_m or actual <= 0:
            break
        radius_m = max(20.0, radius_m * target_length_m / actual)

    rng = random.Random(seed)
    noisy: List[List[float]] = []
    for i, (lon, lat) in enumerate(geo):
        if noise_m > 0 and 0 < i < len(geo) - 1:
            noisy.append(offset_point(lon, lat, rng.gauss(0, noise_m), rng.gauss(0, noise_m)))
        else:
            noisy.append([lon, lat])
    return noisy


def describe(points: Sequence[Sequence[float]]) -> dict:
    lons = [p[0] for p in points]
    lats = [p[1] for p in points]
    return {
        "points": len(points),
        "length_m": round(point_list_distance(points), 1),
        "bbox": [round(min(lons), 6), round(min(lats), 6), round(max(lons), 6), round(max(lats), 6)],
    }
