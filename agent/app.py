"""Wires everything together. Used by the terminal CLI now and the Discord bot later."""
from __future__ import annotations

from dataclasses import dataclass

from .agents.steward import AskFn, EventFn, Steward
from .config import SETTINGS
from .llm import LLM
from .rcon import BridgeClient
from .skills import Skills
from .store import Store
from .agents.auditor import Auditor
from .agents.operator import Operator
from .orchestrator import Orchestrator
from .tools.mc_tools import McTools, McWriteTools, register_mc_read_tools
from .tools.registry import Registry, Tool, obj


@dataclass
class App:
    store: Store
    registry: Registry
    mc: McTools
    mc_write: McWriteTools
    skills: Skills
    current_task: dict

    def title_names(self) -> dict[str, str]:
        res = self.mc.get_reward_catalog("titles")
        return res.get("data", {}) if res.get("ok") else {}

    def steward(self, on_event: EventFn, ask_admin: AskFn) -> Steward:
        llm = LLM(SETTINGS.gemini_api_key, list(SETTINGS.gemini_models), SETTINGS.max_llm_calls_per_task,
                  SETTINGS.quota_path)

        def events(kind: str, payload: dict) -> None:
            if kind == "task_start":
                self.current_task["id"] = payload["task_id"]
            on_event(kind, payload)

        return Steward(self.registry, self.skills, self.store, llm, events, ask_admin, self.title_names)

    def _llm(self, max_calls: int) -> LLM:
        return LLM(SETTINGS.gemini_api_key, list(SETTINGS.gemini_models), max_calls, SETTINGS.quota_path)

    def orchestrator(self, on_event: EventFn, ask_admin: AskFn) -> Orchestrator:
        # Each agent gets its own LLM budget; Operator/Auditor only call the LLM at decision points.
        operator = Operator(self.mc_write, self.store, self._llm(4), on_event)
        auditor = Auditor(self.mc, self.store, self._llm(2), on_event, SETTINGS.skills_dir)
        return Orchestrator(operator, auditor, self.store, on_event, ask_admin)


def build_app() -> App:
    store = Store(SETTINGS.db_path)
    bridge = BridgeClient(SETTINGS.rcon_host, SETTINGS.rcon_port, SETTINGS.rcon_password)
    current_task: dict = {"id": None}
    # random picks are tied to the running task so Policy can check them
    mc = McTools(bridge, lambda pick_id, kind, value: store.save_pick(pick_id, current_task["id"], kind, value))
    registry = Registry()
    register_mc_read_tools(registry, mc)
    registry.add(Tool("get_schedule",
                      "查已經核准、還沒結束的比賽排程（開始／結束時間、類型）。排新比賽前先查，避免撞期；"
                      "任兩場之間（前一場結束到下一場開始）至少要隔 10 分鐘。",
                      obj({}, []), "read", lambda: _schedule(store)))
    registry.add(Tool("get_recent_contests",
                      "最近辦過的比賽（由舊到新）：類型、指定的魚、時長、冠軍、得獎人數，以及已排程但還沒開始的比賽。"
                      "決定比賽類型前一定要先查，避免一直重複同一種。",
                      obj({}, []), "read", lambda: _recent(store)))
    return App(store, registry, mc, McWriteTools(bridge), Skills(SETTINGS.skills_dir), current_task)


def _schedule(store: Store) -> dict:
    import datetime as _dt
    import time as _t
    now = _t.time()
    rows = [{"goal": c["goal"], "type": c["type"],
             "start": _dt.datetime.fromtimestamp(c["start"]).strftime("%H:%M"),
             "end": _dt.datetime.fromtimestamp(c["end"]).strftime("%H:%M"),
             "starts_in_minutes": round((c["start"] - now) / 60), "ends_in_minutes": round((c["end"] - now) / 60)}
            for c in store.scheduled_contests()]
    return {"ok": True, "data": {"now": _dt.datetime.fromtimestamp(now).strftime("%H:%M"), "contests": rows}}


def _recent(store: Store) -> dict:
    import datetime as _dt
    from .policy import type_rules
    rows = [{**c, "when": _dt.datetime.fromtimestamp(c["when"]).strftime("%m-%d %H:%M")} for c in store.recent_contests()]
    types = [c["type"] for c in rows]
    streak = 0
    for t in reversed(types):
        if t != (types[-1] if types else None):
            break
        streak += 1
    return {"ok": True, "data": {"contests": rows, "latest_type": types[-1] if types else None,
                                 "same_type_streak": streak, "max_same_in_row": type_rules()["max_same_in_row"]}}
