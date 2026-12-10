"""调度器：每天按时间点给账号排任务，失败按间隔重试。"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from tsn_core.scheduler import build_slots, daily_offset

from . import db


def today_jobs(account_id: str) -> List[Dict[str, Any]]:
    today = date.today().isoformat()
    return [j for j in db.list_jobs(limit=100, account_id=account_id)
            if str(j.get("created_at") or "").startswith(today)]


def slots_for(account: Dict[str, Any], settings: Dict[str, Any], for_date: date) -> List[datetime]:
    base_time = str(account.get("schedule_time") or settings.get("initial_time") or "06:30")
    slots = build_slots(
        for_date,
        initial_time=base_time,
        retry_interval_minutes=int(settings.get("retry_interval_minutes", 10)),
        retry_count=int(settings.get("retry_count", 3)),
        fallback_times=[t.strip() for t in str(settings.get("fallback_times_csv") or "").split(",") if t.strip()],
    )
    offset = daily_offset(account, for_date, int(settings.get("random_offset_minutes", 0)))
    if offset:
        slots = [slot + timedelta(minutes=offset) for slot in slots]
    return sorted(slots)


def due_accounts(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """返回现在该排任务、但今天这个时间点还没排过的账号。"""
    now = now or datetime.now()
    settings = db.get_settings()
    if not settings.get("scheduler_enabled", True):
        return []
    due = []
    for account in db.list_accounts():
        if not account.get("enabled"):
            continue
        slots = slots_for(account, settings, now.date())
        if not slots:
            continue
        done = today_jobs(account["id"])
        index = len(done)
        if index >= len(slots):
            continue
        if any(j["status"] in ("pending", "running") for j in done):
            continue
        if now >= slots[index]:
            due.append({"account": account, "slot": slots[index], "attempt": index + 1})
    return due


async def scheduler_loop(poll_seconds: float = 30.0) -> None:
    while True:
        try:
            for item in due_accounts():
                job = db.create_job(item["account"]["id"], trigger="schedule")
                print(f"[schedule] {item['account']['alias']} 第 {item['attempt']} 次排任务 {job['id']}"
                      f"（计划 {item['slot'].strftime('%H:%M')}）")
        except Exception as exc:
            print(f"[schedule] 排任务出错: {exc}")
        await asyncio.sleep(poll_seconds)
