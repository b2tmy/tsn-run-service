"""任务执行器：从队列取任务，调用核心服务真跑一次。"""
from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Any, Dict, Optional

from tsn_core import swun
from tsn_core.sdk import TsnError
from tsn_core.service import RunError, TsnService

from . import db, secretbox


def device_id_for(account_id: str) -> str:
    """每个账号一个稳定的设备号。"""
    digest = hashlib.md5(f"tsn-service:{account_id}".encode()).hexdigest()
    return str(uuid.UUID(digest))


def build_account(row: Dict[str, Any], settings: Dict[str, Any]) -> Dict[str, Any]:
    """把数据库行转成核心服务要的账号字典。"""
    password = ""
    if row.get("secret"):
        try:
            password = secretbox.decrypt(row["secret"])
        except Exception:
            password = ""
    return {
        "name": row["alias"],
        "school_code": row["school_code"],
        "school_name": swun.SCHOOL_NAME,
        "cloud_url": swun.CLOUD_URL,
        "open_id": swun.OPEN_ID,
        "device_id": device_id_for(row["id"]),
        "uid": row.get("uid") or "",
        "username": row["username"],
        "password": password,
        "run_type": row.get("run_type") or settings.get("run_type", "sun"),
        "run_km": float(row.get("run_km") or settings.get("run_km", 2.0)),
        "use_history_path": bool(row.get("use_history_path", True)),
        "campus_lon": settings.get("campus_lon", swun.CAMPUS_LON),
        "campus_lat": settings.get("campus_lat", swun.CAMPUS_LAT),
    }


class Runner:
    def __init__(self):
        self._wake = asyncio.Event()

    def notify(self) -> None:
        self._wake.set()

    def _service(self, settings: Dict[str, Any]) -> TsnService:
        return TsnService(settings, self_data_dir(), token_updater=None)

    async def run_job(self, job: Dict[str, Any]) -> None:
        """执行一个任务。任何异常都必须落库，否则任务会永远停在 running。"""
        try:
            row = db.get_account(job["account_id"])
            if not row:
                db.finish_job(job["id"], ok=False, error="账号已被删除")
                return
            settings = db.get_settings()
            account = build_account(row, settings)
            service = TsnService(settings, self_data_dir())
            result = await service.execute(account, trigger=job["trigger"])
            db.finish_job(job["id"], ok=True, result=result)
            if not row.get("uid") and account.get("uid"):
                db.update_account(row["id"], {"uid": account["uid"]})
        except (RunError, TsnError) as exc:
            db.finish_job(job["id"], ok=False, error=str(exc))
        except Exception as exc:
            db.finish_job(job["id"], ok=False, error=f"{type(exc).__name__}: {exc}")

    async def worker_loop(self, poll_seconds: float = 3.0) -> None:
        while True:
            try:
                job = db.claim_next_job()
            except Exception as exc:
                print(f"[worker] 取任务失败: {exc}")
                job = None
            if job is None:
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=poll_seconds)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
                continue
            try:
                await self.run_job(job)
            except Exception as exc:  # run_job 内部已兜底，这里双保险
                print(f"[worker] 执行异常: {exc}")
                try:
                    db.finish_job(job["id"], ok=False, error=str(exc))
                except Exception:
                    pass


def self_data_dir():
    from . import config

    return config.DATA_DIR


async def fetch_records(account_id: str, limit: int = 10) -> Dict[str, Any]:
    row = db.get_account(account_id)
    if not row:
        return {"ok": False, "error": "账号不存在", "records": []}
    settings = db.get_settings()
    account = build_account(row, settings)
    service = TsnService(settings, self_data_dir())
    try:
        client = await service.client_for(account)
        try:
            base = await client.list_exercise_record(1, "", 1)
            records = []
            for date_info in (base.get("dates") or [])[:5]:
                page = await client.list_exercise_record(1, str(date_info.get("date") or ""), 1)
                for rec in page.get("records") or []:
                    records.append({
                        "id": rec.get("id"),
                        "date": date_info.get("date"),
                        "sportType": rec.get("sportType"),
                        "sportRange": rec.get("sportRange"),
                        "sportTime": rec.get("sportTime"),
                        "status": rec.get("status"),
                        "remark": rec.get("remark"),
                    })
                    if len(records) >= limit:
                        break
                if len(records) >= limit:
                    break
            return {"ok": True, "records": records}
        finally:
            await client.close()
    except (RunError, TsnError) as exc:
        return {"ok": False, "error": str(exc), "records": []}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "records": []}
