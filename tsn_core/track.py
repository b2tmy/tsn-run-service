"""轨迹合成与重采样。

输入一条真实或合成的环线，按目标距离和计划用时生成逐秒 GPS 点：
  * 速度带高斯抖动，模拟真实配速波动
  * 步幅可被反推值覆盖，用来对齐学校的步数要求
  * 输出 60 秒步数分桶（服务端靠它算步频）
  * 输出公版提交格式 [{a,c,e,i,l,o,s,t}, ...]
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

EARTH_RADIUS_M = 6371008.8
BUCKET_SECONDS = 60.0


# --------------------------------------------------------------------- 几何
def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1r, lon1r, lat2r, lon2r = map(math.radians, (lat1, lon1, lat2, lon2))
    d_lat, d_lon = lat2r - lat1r, lon2r - lon1r
    a = math.sin(d_lat / 2) ** 2 + math.cos(lat1r) * math.cos(lat2r) * math.sin(d_lon / 2) ** 2
    return EARTH_RADIUS_M * 2 * math.atan2(math.sqrt(min(1.0, a)), math.sqrt(max(0.0, 1 - a)))


class LocalProjection:
    def __init__(self, origin_lon: float, origin_lat: float):
        self.lon0, self.lat0 = origin_lon, origin_lat
        self.m_per_lon = math.radians(1.0) * EARTH_RADIUS_M * math.cos(math.radians(origin_lat))
        self.m_per_lat = math.radians(1.0) * EARTH_RADIUS_M

    def to_xy(self, lon: float, lat: float) -> Tuple[float, float]:
        return (lon - self.lon0) * self.m_per_lon, (lat - self.lat0) * self.m_per_lat

    def to_lonlat(self, x: float, y: float) -> Tuple[float, float]:
        return self.lon0 + x / self.m_per_lon, self.lat0 + y / self.m_per_lat

    def interpolate(self, lon1: float, lat1: float, lon2: float, lat2: float, ratio: float) -> Tuple[float, float]:
        x1, y1 = self.to_xy(lon1, lat1)
        x2, y2 = self.to_xy(lon2, lat2)
        return self.to_lonlat(x1 + (x2 - x1) * ratio, y1 + (y2 - y1) * ratio)


def point_list_distance(points: Sequence[Sequence[float]]) -> float:
    return sum(haversine(points[i - 1][1], points[i - 1][0], points[i][1], points[i][0])
               for i in range(1, len(points)))


def clean_path(points: Sequence[Sequence[float]], min_segment_m: float = 0.5) -> List[List[float]]:
    """去掉重复点和尖刺，避免出现瞬移。"""
    cleaned: List[List[float]] = []
    for p in points:
        lon, lat = float(p[0]), float(p[1])
        if not cleaned:
            cleaned.append([lon, lat])
            continue
        prev = cleaned[-1]
        if haversine(prev[1], prev[0], lat, lon) >= min_segment_m:
            cleaned.append([lon, lat])
    return cleaned


# --------------------------------------------------------------------- 采样
@dataclass
class Sample:
    lon: float
    lat: float
    t_ms: int
    dt_ms: float
    offset_s: float
    distance_m: float
    cumulative_m: float
    speed_mps: float
    paused: bool = False


@dataclass
class Track:
    samples: List[Sample]
    target_distance_m: float
    plan_use_time_s: float
    stride_override_m: Optional[float] = None
    notes: List[str] = field(default_factory=list)

    @property
    def total_distance_m(self) -> float:
        return self.samples[-1].cumulative_m if self.samples else 0.0

    @property
    def elapsed_s(self) -> float:
        return self.samples[-1].offset_s if self.samples else 0.0

    def step_intervals(self) -> List[Tuple[float, float, float]]:
        rows = []
        for i, s in enumerate(self.samples):
            start = 0.0 if i == 0 else self.samples[i - 1].offset_s
            stride = self.stride_override_m or stride_for_speed(s.speed_mps)
            rows.append((start, s.offset_s - start, s.distance_m / stride))
        return rows


def stride_for_speed(speed_mps: float) -> float:
    return min(1.55, max(0.55, 0.6 + 0.14 * max(0.0, speed_mps)))


class _Walker:
    """沿折线走，走到头就按 pingpong 折返或 repeat 绕圈。"""

    def __init__(self, points: Sequence[Sequence[float]], loop_mode: str = "pingpong"):
        self.points = [[float(p[0]), float(p[1])] for p in points]
        self.loop_mode = loop_mode
        if loop_mode == "repeat":
            if haversine(self.points[-1][1], self.points[-1][0], self.points[0][1], self.points[0][0]) > 1e-9:
                self.points.append(list(self.points[0]))
        self.seg_lengths = [haversine(self.points[i][1], self.points[i][0],
                                      self.points[i + 1][1], self.points[i + 1][0])
                            for i in range(len(self.points) - 1)]
        self.seg = 0
        self.offset = 0.0
        self.proj = LocalProjection(self.points[0][0], self.points[0][1])

    def current(self) -> List[float]:
        if self.seg >= len(self.seg_lengths):
            return list(self.points[-1])
        a, b = self.points[self.seg], self.points[self.seg + 1]
        seg_len = self.seg_lengths[self.seg]
        if seg_len <= 0:
            return list(a)
        ratio = min(1.0, max(0.0, self.offset / seg_len))
        lon, lat = self.proj.interpolate(a[0], a[1], b[0], b[1], ratio)
        return [lon, lat]

    def _wrap(self) -> None:
        if self.loop_mode == "pingpong":
            self.points = list(reversed(self.points))
            self.seg_lengths = list(reversed(self.seg_lengths))
        self.seg = 0
        self.offset = 0.0
        self.proj = LocalProjection(self.points[0][0], self.points[0][1])

    def advance(self, distance_m: float) -> None:
        remaining = distance_m
        while remaining > 1e-9:
            if self.seg >= len(self.seg_lengths):
                self._wrap()
                continue
            seg_len = self.seg_lengths[self.seg]
            if seg_len <= 0:
                self.seg += 1
                continue
            available = seg_len - self.offset
            if available > remaining:
                self.offset += remaining
                remaining = 0.0
            else:
                remaining -= available
                self.seg += 1
                self.offset = 0.0


def build_track(
    points: Sequence[Sequence[float]],
    *,
    need_distance_m: float,
    start_timestamp_ms: int,
    plan_use_time_s: float,
    stride_override_m: Optional[float] = None,
    speed_jitter: float = 0.08,
    sample_interval_s: float = 1.0,
    loop_mode: str = "pingpong",
    rng: Optional[random.Random] = None,
) -> Track:
    rng = rng or random.Random()
    path = clean_path(points)
    if len(path) < 2:
        raise ValueError("路径点不足，无法生成轨迹")
    if need_distance_m <= 0 or plan_use_time_s <= 0:
        raise ValueError("目标距离和计划用时必须为正")

    walker = _Walker(path, loop_mode)
    base_speed = need_distance_m / plan_use_time_s
    samples: List[Sample] = []
    traveled = 0.0
    offset_s = 0.0
    while traveled < need_distance_m - 1e-9:
        factor = 1.0
        if speed_jitter > 0:
            factor = min(1.0 + 3 * speed_jitter, max(1.0 - 3 * speed_jitter, rng.gauss(1.0, speed_jitter)))
        speed = base_speed * factor
        if speed <= 0:
            raise ValueError("采样速度非正")
        dt_s = sample_interval_s
        remaining = need_distance_m - traveled
        nominal = speed * dt_s
        if nominal >= remaining:
            distance = remaining
            dt_s = distance / speed
        else:
            distance = nominal
        walker.advance(distance)
        offset_s += dt_s
        traveled += distance
        lon, lat = walker.current()
        samples.append(Sample(lon=lon, lat=lat, t_ms=int(start_timestamp_ms + offset_s * 1000),
                              dt_ms=dt_s * 1000, offset_s=offset_s, distance_m=distance,
                              cumulative_m=traveled, speed_mps=speed))
    # 末尾两点标记暂停，和真实轨迹一致
    for s in samples[-2:]:
        s.paused = True
    return Track(samples=samples, target_distance_m=need_distance_m,
                 plan_use_time_s=plan_use_time_s, stride_override_m=stride_override_m)


# --------------------------------------------------------------------- 分桶
def allocate_buckets(intervals: Sequence[Tuple[float, float, float]],
                     bucket_seconds: float = BUCKET_SECONDS) -> List[int]:
    """把逐段步数摊到 60 秒桶里，用最大余数法保证整数合计不变。"""
    if not intervals:
        return []
    count = 1
    for start, duration, _ in intervals:
        end = start + duration
        touched = max(1, int(math.ceil(end / bucket_seconds))) if duration > 0 else int(start // bucket_seconds) + 1
        count = max(count, touched)
    acc = [0.0] * count
    for start, duration, steps in intervals:
        if duration <= 0 or steps <= 0:
            if steps > 0:
                acc[min(int(start // bucket_seconds), count - 1)] += steps
            continue
        t, left = max(0.0, start), duration
        while left > 1e-9:
            idx = min(int(t // bucket_seconds), count - 1)
            boundary = (idx + 1) * bucket_seconds
            seg = min(left, boundary - t) or left
            acc[idx] += steps * (seg / duration)
            t += seg
            left -= seg
    target = int(round(sum(iv[2] for iv in intervals)))
    floors = [int(v) for v in acc]
    remainder = target - sum(floors)
    if remainder > 0:
        order = sorted(range(len(acc)), key=lambda i: acc[i] - floors[i], reverse=True)
        for i in order[:remainder]:
            floors[i] += 1
    elif remainder < 0:
        order = sorted(range(len(acc)), key=lambda i: acc[i] - floors[i])
        need = -remainder
        for i in order:
            if need == 0:
                break
            if floors[i] > 0:
                floors[i] -= 1
                need -= 1
    return floors


def to_legacy_points(track: Track, coord_decimals: int = 7, speed_decimals: int = 6) -> List[dict]:
    """公版提交格式：a=纬度 o=经度 s=速度 t=毫秒 e=累计步数 i=暂停 c=偏移秒 l=定位类型。"""
    result: List[dict] = []
    cumulative_steps = 0.0
    for sample in track.samples:
        stride = track.stride_override_m or stride_for_speed(sample.speed_mps)
        cumulative_steps += sample.distance_m / stride
        result.append({
            "a": round(sample.lat, coord_decimals),
            "c": int(sample.offset_s),
            "e": int(round(cumulative_steps)),
            "i": bool(sample.paused),
            "l": 1,
            "o": round(sample.lon, coord_decimals),
            "s": round(sample.speed_mps, speed_decimals),
            "t": int(sample.t_ms),
        })
    if len(result) >= 2:
        result[-1]["c"] = result[-2]["c"]
        result[-1]["e"] = result[-2]["e"]
        result[-1]["i"] = True
        result[-2]["i"] = True
    return result
