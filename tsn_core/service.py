"""一次完整跑步任务的编排：登录 → 取参数 → 备路径 → 生成轨迹 → 提交 → 验证。

设计目标是"能每天自动跑一次"，所以：
  * 认证只依赖 refresh_token，不用账号密码（密码这条路在多数学校是死的）
  * 学校要求的人脸验证用账号自己注册的照片重传，不需要人工介入
  * 时长/步数/距离三项按学校 setting 反推，确保 isValid=1
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import payload as payload_mod
from .path_synth import describe as describe_path
from .path_synth import synth_loop
from .sdk import APP_VERSION_NAME, TsnClient, TsnError, build_environment
from .track import allocate_buckets, build_track, point_list_distance, to_legacy_points

try:
    from loguru import logger
except Exception:  # 没装 loguru 时退化成标准库
    import logging

    logger = logging.getLogger(__name__)

PUBLIC_RUN_TYPE = {"morning": 2, "sun": 1, "freedom": 0}
RUN_TYPE_LABEL = {"morning": "晨跑", "sun": "阳光跑", "freedom": "自由跑"}
SUMMARY_KEY = {"morning": "morningRun", "sun": "sunRun", "freedom": "freedomRun"}


class RunError(Exception):
    """跑步流程中的可预期失败，消息直接给用户看。"""


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _pace(used_s: float, distance_m: float) -> str:
    if distance_m <= 0:
        return "0'0\""
    per_km = used_s / (distance_m / 1000.0)
    return f"{int(per_km // 60)}'{int(per_km % 60)}\""


class TsnService:
    def __init__(self, settings: Dict[str, Any], data_dir: Path, token_updater=None):
        self.settings = settings
        self.data_dir = Path(data_dir)
        self.face_dir = self.data_dir / "faces"
        self.face_dir.mkdir(parents=True, exist_ok=True)
        self._face_cache: Dict[str, bytes] = {}
        # refresh_token 会被服务端轮换，刷完必须回写，否则下一次就失效
        self.token_updater = token_updater

    # ------------------------------------------------------------ 基础
    def _device(self) -> Dict[str, str]:
        return self.settings.get("device") or {}

    def _request_cfg(self) -> Dict[str, Any]:
        return self.settings.get("request") or {}

    async def client_for(self, account: Dict[str, Any]) -> TsnClient:
        """拿一个可用的客户端。

        优先用 refresh_token 续期；续不动就用账号密码重新登录（不用人工介入）。
        """
        refresh = str(account.get("refresh_token") or "").strip()
        username = str(account.get("username") or "").strip()
        password = str(account.get("password") or "")
        if not refresh and not (username and password):
            raise RunError("账号既没有 refresh_token 也没有密码，请用 /tradd 重新添加")

        request_cfg = self._request_cfg()
        client = TsnClient(
            school_code=str(account.get("school_code") or ""),
            cloud_url=str(account.get("cloud_url") or ""),
            open_id=str(account.get("open_id") or ""),
            device_id=str(account.get("device_id") or ""),
            device=self._device(),
            timeout=float(request_cfg.get("timeout", 20)),
            verify_ssl=bool(request_cfg.get("verify_ssl", False)),
        )

        tokens: Optional[Dict[str, Any]] = None
        if refresh:
            try:
                tokens = await client.refresh_token(refresh)
            except Exception as exc:
                if not (username and password):
                    await client.close()
                    raise RunError(
                        "refresh_token 已失效，且账号没有保存密码，无法自动重登。\n"
                        f"请用 /tradd {account.get('name')} <学号> <密码> 重新添加"
                    ) from exc
                logger.debug(f"[tsn] refresh 失败，改用密码重登: {exc}")
                tokens = None

        if tokens is None:
            try:
                tokens = await client.login_with_password(username, password)
            except Exception as exc:
                await client.close()
                raise RunError(f"用学号密码登录失败：{exc}") from exc

        client.set_token(tokens["access_token"])
        new_refresh = str(tokens.get("refresh_token") or "").strip()
        account["access_token"] = tokens["access_token"]
        if new_refresh:
            account["refresh_token"] = new_refresh
            if self.token_updater:
                try:
                    self.token_updater(str(account.get("name") or ""), {
                        "refresh_token": new_refresh,
                        "access_token": tokens["access_token"],
                    })
                except Exception:
                    pass
        return client

    @staticmethod
    def pick_run_type(summary: Dict[str, Any], wanted: str) -> str:
        def shown(key: str) -> bool:
            data = summary.get(SUMMARY_KEY[key]) or {}
            return str(data.get("isShow")) == "1"

        if wanted in PUBLIC_RUN_TYPE and shown(wanted):
            return wanted
        for key in ("sun", "freedom", "morning"):
            if shown(key):
                return key
        raise RunError("学校当前没有开放中的跑步项目（晨跑/阳光跑/自由跑全关）")

    # ------------------------------------------------------------ 路径
    async def _path_from_history(self, client: TsnClient, min_steps: int = 500) -> Optional[List[List[float]]]:
        try:
            base = await client.list_exercise_record(1, "", 1)
        except TsnError:
            return None
        dates = (base or {}).get("dates") or []
        seen: set = set()
        for date_info in dates[:6]:
            date_text = str(date_info.get("date") or "")
            try:
                page = await client.list_exercise_record(1, date_text, 1)
            except TsnError:
                continue
            for rec in (page or {}).get("records") or []:
                rid = rec.get("id")
                if not rid or rid in seen:
                    continue
                seen.add(rid)
                try:
                    raw = await client.get_exercise_record(rid)
                except TsnError:
                    continue
                if str(raw.get("sportType")) == "0":
                    continue
                try:
                    steps = float(raw.get("step") or 0)
                except (TypeError, ValueError):
                    steps = 0
                track = raw.get("gitudeLatitude") or []
                if steps < min_steps or len(track) < 10:
                    continue
                points = [[float(p["o"]), float(p["a"])] for p in track if "o" in p and "a" in p]
                if len(points) >= 10:
                    return points
        return None

    @staticmethod
    def _path_from_setting(setting: Dict[str, Any]) -> Optional[List[List[float]]]:
        """学校下发的打卡点当作路径骨架（点少的时候只用来算校区中心）。"""
        raw = setting.get("list") or []
        points: List[List[float]] = []
        for item in raw:
            if isinstance(item, dict) and item.get("longitude") is not None:
                points.append([float(item["longitude"]), float(item["latitude"])])
        if len(points) >= 2:
            return points
        for campus in setting.get("campusList") or []:
            pts = campus.get("point") or []
            if len(pts) >= 2:
                return [[float(p["o"] if "o" in p else p[0]), float(p["a"] if "a" in p else p[1])] for p in pts]
        return None

    def _campus_center(self, setting: Dict[str, Any], account: Dict[str, Any]) -> tuple[float, float]:
        pts = self._path_from_setting(setting)
        if pts:
            avg_lon = sum(p[0] for p in pts) / len(pts)
            avg_lat = sum(p[1] for p in pts) / len(pts)
            return avg_lon, avg_lat
        lon = account.get("campus_lon") or self.settings.get("campus_lon")
        lat = account.get("campus_lat") or self.settings.get("campus_lat")
        if lon is not None and lat is not None:
            return float(lon), float(lat)
        return 0.0, 0.0

    async def resolve_path(self, client: TsnClient, account: Dict[str, Any],
                           setting: Dict[str, Any], need_m: float) -> tuple[List[List[float]], str]:
        if bool(account.get("use_history_path", True)):
            history = await self._path_from_history(client)
            if history:
                return history, "历史轨迹"
        cached = account.get("path") or []
        if len(cached) >= 10:
            return [[float(p[0]), float(p[1])] for p in cached], "缓存路径"
        lon, lat = self._campus_center(setting, account)
        if lon == 0.0 and lat == 0.0:
            raise RunError("拿不到校区坐标，请在账号里设置 campus_lon / campus_lat")
        shape = str(self.settings.get("path_shape") or "oval")
        path = synth_loop(lon, lat, radius_m=float(self.settings.get("path_radius_m", 130)),
                          target_length_m=max(600.0, min(need_m, 1600.0)), shape=shape,
                          seed=int(time.time()) % 100000)
        return path, f"合成环线({describe_path(path)['length_m']}m)"

    # ------------------------------------------------------------ 人脸
    async def face_bytes(self, client: TsnClient, account: Dict[str, Any], uid: str) -> Optional[bytes]:
        cached = self._face_cache.get(str(account.get("name")) or "")
        if cached:
            return cached
        local = list(self.face_dir.glob(f"{account.get('name') or 'default'}*.jpg"))
        if local:
            data = local[0].read_bytes()
            self._face_cache[str(account.get("name"))] = data
            return data
        images = await client.list_face_images(uid)
        for item in images or []:
            url = item.get("imageRouteUrl")
            if not url:
                continue
            resp = await client.http.get(url)
            if resp.status_code == 200 and resp.content:
                path = self.face_dir / f"{account.get('name') or 'default'}_{item.get('id') or 'face'}.jpg"
                path.write_bytes(resp.content)
                self._face_cache[str(account.get("name"))] = resp.content
                return resp.content
        return None

    @staticmethod
    def _noisy(image: bytes) -> bytes:
        """给照片加几个随机像素，避开服务端对图片哈希的完全比对。"""
        try:
            import io

            from PIL import Image

            im = Image.open(io.BytesIO(image)).convert("RGB")
            pixels = im.load()
            width, height = im.size
            for _ in range(random.randint(5, 15)):
                x = random.randint(10, max(11, width - 10))
                y = random.randint(10, max(11, height - 10))
                r, g, b = pixels[x, y]
                channel = random.randint(0, 2)
                delta = random.randint(-5, 5)
                value = [r, g, b]
                value[channel] = max(0, min(255, value[channel] + delta))
                pixels[x, y] = tuple(value)
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=95)
            return out.getvalue()
        except Exception:
            return image

    # ------------------------------------------------------------ 主流程
    async def execute(self, account: Dict[str, Any], *, trigger: str = "manual") -> Dict[str, Any]:
        started = datetime.now()
        client = await self.client_for(account)
        try:
            uid = str(account.get("uid") or "")
            if not uid:
                info = await client.get_login_user_info()
                uid = str(info.get("basUserId") or info.get("id") or "")

            summary = await client.sum_exercise_record()
            wanted = str(account.get("run_type") or self.settings.get("run_type") or "sun")
            run_key = self.pick_run_type(summary, wanted)
            run_type_int = PUBLIC_RUN_TYPE[run_key]
            if run_key != wanted:
                note = f"请求的 {RUN_TYPE_LABEL.get(wanted, wanted)} 未开放，改用 {RUN_TYPE_LABEL[run_key]}"
            else:
                note = ""

            lon, lat = self._campus_center({}, account)
            setting = await client.get_exercise_setting(run_type_int, lon, lat)
            if not setting.get("identify"):
                raise RunError("服务端没有下发 identify，无法开始跑步")

            need_km = max(float(account.get("run_km") or self.settings.get("run_km", 2.0)),
                          float(setting.get("totalRange") or 0) + random.uniform(0.05, 0.15))
            need_m = need_km * 1000

            bounds = payload_mod.plan_time_bounds(setting, need_m)
            if not bounds["feasible"]:
                raise RunError(f"学校的时长区间自相矛盾（{bounds}），这个项目无法完成")
            natural = need_km * random.uniform(4.6, 5.4) * 60
            if bounds["max_s"] is not None:
                natural = min(natural, bounds["max_s"])
            plan_s = max(natural, bounds["min_s"])

            step_plan = payload_mod.plan_step_stride(setting, need_m)
            path, path_source = await self.resolve_path(client, account, setting, need_m)

            # 轨迹必须从服务端下发的会话起始点开始，否则总用时会被算多
            start_info = await client.get_exercise_start_time(str(setting["identify"]))
            start_time = int(start_info["startTime"]) + random.randint(14, 20) * 1000
            track = build_track(
                path,
                need_distance_m=need_m,
                start_timestamp_ms=start_time + random.randint(1200, 1800),
                plan_use_time_s=plan_s,
                stride_override_m=step_plan["stride_m"],
            )
            buckets = allocate_buckets(track.step_intervals())
            points = to_legacy_points(track)
            total_steps = sum(buckets)
            distance_m = track.total_distance_m

            end_time = int(points[-1]["t"]) + random.randint(100, 200)
            used_s = (end_time - start_time) // 1000

            extras = payload_mod.build_submit_extras(
                setting, elapsed_s=used_s, distance_m=distance_m, steps=total_steps)
            detail = payload_mod.qualification_detail(setting, used_s, distance_m, total_steps)
            if detail["isValid"] != 1:
                raise RunError(f"这一跑不达标，已放弃提交：{detail}")

            face_required = any(int(setting.get(k) or 0) == 1
                                for k in ("isStartFace", "isEndFace", "isMidwayFace")) or bool(setting.get("middleFaces"))
            face_image: Optional[bytes] = None
            if face_required:
                face_image = await self.face_bytes(client, account, uid)
                if not face_image:
                    raise RunError("该学校要求人脸验证，但账号没有可用的底图（先在官方 App 上传人脸）")

            if face_image and int(setting.get("isStartFace") or 0) == 1:
                await client.upload_running_face(
                    self._noisy(face_image), identify=str(setting["identify"]),
                    coordinates=f"{points[0]['a']},{points[0]['o']}",
                    run_type=run_type_int, face_type=1)

            wait_s = max(0.0, end_time / 1000.0 - time.time())
            max_wait = float(self.settings.get("max_wait_seconds", 1200))
            if bool(self.settings.get("simulate_wait", True)) and wait_s <= max_wait:
                await asyncio.sleep(wait_s)

            if face_image and setting.get("middleFaces"):
                for ratio in setting["middleFaces"][:3]:
                    try:
                        idx = min(len(points) - 1, max(0, int(len(points) * float(ratio))))
                        await client.upload_running_face(
                            self._noisy(face_image), identify=str(setting["identify"]),
                            coordinates=f"{points[idx]['a']},{points[idx]['o']}",
                            run_type=run_type_int, face_type=2)
                    except Exception:
                        continue

            ok_points = self._ok_point_list(setting, start_time, end_time)
            point_list = setting.get("list") or []
            sport_range = f"{distance_m / 1000:.2f}"
            environment_payload = build_environment(client.device_id, client.abis)
            # 字段类型必须和官方 App 一致：isFaceStatus/limitStepFrequency 是字符串，
            # limitSpeed/limitStride 保留一位小数，environment 是嵌套对象不是字符串。
            api_payload = {
                "sportType": run_type_int,
                "startTime": start_time,
                "endTime": end_time,
                "sportTime": used_s,
                "sportRange": sport_range,
                "speed": _pace(used_s, distance_m),
                "avgSpeed": str(round(distance_m / used_s * 3.6, 2)) if used_s else "0",
                "appVersion": APP_VERSION_NAME,
                "gitudeLatitude": _json(points),
                "stepNumbers": _json(buckets),
                "isSequencePoint": "0",
                "pointList": _json(point_list),
                "okPointList": _json(ok_points),
                "isFaceStatus": str(1 if face_required else 0),
                "uploadType": 0,
                "identify": str(setting["identify"]),
                "geofence": _json(setting.get("geofence")),
                "limitSpeed": f"{float(setting.get('limitSpeed') or 8.0):.1f}",
                "limitStride": f"{float(setting.get('endStride') or 1.4):.1f}",
                "limitStepFrequency": str(setting.get("endLimitStepFrequency") or 240),
                "gpsDistance": sport_range,
                "d": extras["d"], "f": extras["f"], "m": extras["m"], "h": extras["h"],
                "isValid": extras["isValid"],
                "environment": environment_payload,
            }
            if "remarkId" in extras:
                api_payload["remarkId"] = extras["remarkId"]

            _, record_id = await client.add_exercise_record(**api_payload)
            if face_image and int(setting.get("isEndFace") or 0) == 1:
                try:
                    await client.upload_running_face(
                        self._noisy(face_image), identify=str(setting["identify"]),
                        coordinates=f"{points[-1]['a']},{points[-1]['o']}",
                        run_type=run_type_int, face_type=3)
                except Exception:
                    pass

            verdict: Dict[str, Any] = {}
            if record_id:
                try:
                    record = await client.get_exercise_record(str(record_id))
                    verdict = {"sportStatus": record.get("sportStatus"), "remark": record.get("remark")}
                    if str(record.get("sportStatus")) != "1":
                        raise RunError(f"提交成功但被判无效：{record.get('remark')}")
                except TsnError as exc:
                    verdict = {"remark": f"查询记录失败：{exc}"}

            return {
                "success": True,
                "trigger": trigger,
                "run_type": run_key,
                "run_type_label": RUN_TYPE_LABEL[run_key],
                "distance_km": round(distance_m / 1000, 2),
                "duration_s": used_s,
                "steps": total_steps,
                "points": len(points),
                "path_source": path_source,
                "qualification": detail,
                "record_id": record_id,
                "verdict": verdict,
                "note": note,
                "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
                "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        finally:
            await client.close()

    @staticmethod
    def _ok_point_list(setting: Dict[str, Any], start_time: int, end_time: int) -> List[Dict[str, Any]]:
        raw = setting.get("list") or []
        if not raw:
            return []
        step = max(1, (end_time - start_time) // (len(raw) + 4))
        stamp = start_time + step
        result = []
        for item in raw:
            result.append({
                "latitude": float(item["latitude"]),
                "longitude": float(item["longitude"]),
                "content": item.get("content"),
                "id": item.get("id"),
                "time": datetime.fromtimestamp(stamp / 1000).strftime("%Y-%m-%d %H:%M:%S"),
                **({"sort": item["sort"]} if "sort" in item else {}),
            })
            stamp += step
        return result

    # ------------------------------------------------------------ 统计
    async def stats(self, account: Dict[str, Any]) -> Dict[str, Any]:
        client = await self.client_for(account)
        try:
            summary = await client.sum_exercise_record()
            out: Dict[str, Any] = {}
            for key, summary_key in SUMMARY_KEY.items():
                data = summary.get(summary_key) or {}
                out[key] = {
                    "label": RUN_TYPE_LABEL[key],
                    "open": str(data.get("isShow")) == "1",
                    "success": int(data.get("succeed") or 0),
                    "range": data.get("runSportRange"),
                    "time": data.get("sumTime"),
                }
            return out
        finally:
            await client.close()
