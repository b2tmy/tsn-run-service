"""每日定时调度：每个账号一天跑一次，失败按间隔重试，成功即停。"""
from __future__ import annotations

import asyncio
import random
from copy import deepcopy
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any, Dict, List, Optional

def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def parse_clock_time(value: str) -> dt_time:
    text = str(value or "").strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"时间格式应为 HH:MM，收到 {value!r}")


def build_slots(for_date: date, *, initial_time: str, retry_interval_minutes: int,
                retry_count: int, fallback_times: List[str]) -> List[datetime]:
    base = datetime.combine(for_date, parse_clock_time(initial_time))
    moments = [base]
    for idx in range(1, max(0, retry_count) + 1):
        moments.append(base + timedelta(minutes=retry_interval_minutes * idx))
    for text in fallback_times:
        moments.append(datetime.combine(for_date, parse_clock_time(text)))
    unique: Dict[str, datetime] = {}
    for moment in sorted(moments):
        unique.setdefault(moment.strftime("%Y-%m-%d %H:%M"), moment)
    return list(unique.values())


def daily_offset(account: Dict[str, Any], for_date: date, max_minutes: int) -> int:
    bound = max(0, int(max_minutes))
    if bound <= 0:
        return 0
    seed_text = f"{for_date.isoformat()}::{account.get('name')}::{account.get('school_code')}"
    seed = int(__import__("hashlib").sha256(seed_text.encode()).hexdigest()[:16], 16)
    return random.Random(seed).randint(-bound, bound)


def fresh_state(for_date: date) -> Dict[str, Any]:
    return {"date": for_date.isoformat(), "last_slot": -1, "succeeded": False,
            "notified": False, "last_result": None, "updated_at": now_iso()}


class RunScheduler:
    def __init__(self, store, service, settings: Dict[str, Any]):
        self.store = store
        self.service = service
        self.settings = settings
        self._running = False
        self._task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------ 时间表
    def slots_for(self, account: Dict[str, Any], for_date: date) -> List[datetime]:
        cfg = self.settings
        base_time = str(account.get("schedule_time") or cfg.get("initial_time") or "06:30")
        slots = build_slots(
            for_date,
            initial_time=base_time,
            retry_interval_minutes=int(cfg.get("retry_interval_minutes", 10)),
            retry_count=int(cfg.get("retry_count", 3)),
            fallback_times=[t for t in str(cfg.get("fallback_times_csv") or "").split(",") if t.strip()],
        )
        offset = daily_offset(account, for_date, int(cfg.get("random_offset_minutes", 0)))
        if offset:
            slots = [s + timedelta(minutes=offset) for s in slots]
        return sorted(slots)

    # ------------------------------------------------------------ 轮询
    async def poll_once(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        now = now or datetime.now()
        today = now.date()
        events: List[Dict[str, Any]] = []
        for account in self.store.list_accounts():
            if not bool(account.get("enabled", True)):
                continue
            slots = self.slots_for(account, today)
            if not slots:
                continue
            state = deepcopy(account.get("scheduler_state") or {})
            if state.get("date") != today.isoformat():
                state = fresh_state(today)
            if state.get("succeeded"):
                continue
            due = [s for s in slots if now >= s and slots.index(s) > int(state.get("last_slot", -1))]
            if not due:
                continue
            slot = due[0]
            slot_index = slots.index(slot)
            try:
                result = await self.service.execute(account, trigger="scheduled")
                state["succeeded"] = True
            except Exception as exc:  # 单次失败不影响下个时间点
                result = {"success": False, "message": str(exc)}
            state["last_slot"] = slot_index
            state["last_result"] = result
            state["updated_at"] = now_iso()
            self.store.update(account["name"], lambda acc, s=deepcopy(state), r=deepcopy(result): (
                acc.__setitem__("scheduler_state", s),
                acc.__setitem__("last_result", r),
            ))
            events.append({
                "event": "success" if result.get("success") else "failure",
                "account": account,
                "slot": slot.strftime("%H:%M"),
                "result": result,
                "final": slot_index == len(slots) - 1,
            })
            if result.get("success"):
                break
        return events

    # ------------------------------------------------------------ 后台循环
    async def _loop(self) -> None:
        interval = max(20, int(self.settings.get("poll_interval_seconds", 60)))
        while self._running:
            try:
                events = await self.poll_once()
                if events and self._on_events:
                    await self._on_events(events)
            except Exception:
                pass
            await asyncio.sleep(interval)

    _on_events = None

    def set_event_handler(self, handler) -> None:
        self._on_events = handler

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except Exception:
                pass
            self._task = None
