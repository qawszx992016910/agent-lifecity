"""Operator: the ONLY agent with write tools. Executes approved plan actions one at a time.

Normal path is deterministic code (no LLM call). When an action fails, the Operator asks the
LLM to choose a recovery (retry / skip / defer / abort / ask_admin) — bounded, logged, and it can
never add a new action that was not in the approved plan.
"""
from __future__ import annotations

import json
import time
from typing import Callable

from google.genai import types

from ..llm import LLM, AllModelsExhausted, BudgetExceeded
from ..models import PlanAction
from ..store import Store
from ..tools.mc_tools import McWriteTools
from ..tools.registry import Tool, obj

EventFn = Callable[[str, dict], None]

_RECOVERY_SYSTEM = """你是釣魚營運系統中的 Operator（執行者）。你只能執行已核准計畫中的動作，不能新增動作。
一個動作執行失敗了。根據錯誤原因選擇處理方式，並用 decide 工具回覆：
- retry：暫時性問題（逾時、連線中斷），重試一次可能成功
- skip：這個動作失敗不影響其他動作，跳過並在報告中說明
- defer：獎勵類失敗（玩家離線、背包滿），記入待發帳本稍後補發
- abort：後續動作都依賴它（例如比賽沒開成），停止整個計畫
- ask_admin：需要管理員判斷
理由要具體引用錯誤內容。用繁體中文。"""


class Operator:
    def __init__(self, tools: McWriteTools, store: Store, llm: LLM, on_event: EventFn):
        self.tools = tools
        self.store = store
        self.llm = llm
        self.on_event = on_event

    # ── single write call, logged ──
    def call(self, task_id: int, name: str, fn, **kwargs) -> dict:
        t0 = time.time()
        self.on_event("tool_call", {"agent": "Operator", "name": name, "args": kwargs})
        try:
            out = fn(**kwargs)
        except Exception as e:  # never let a tool crash the run
            out = {"ok": False, "error": "tool_exception", "detail": str(e)}
        ms = int((time.time() - t0) * 1000)
        self.store.log_step(task_id, "operator", "write", name, kwargs, out, bool(out.get("ok")), ms)
        self.on_event("tool_result", {"agent": "Operator", "name": name, "ok": out.get("ok"), "result": out, "ms": ms})
        return out

    def execute_action(self, task_id: int, action: PlanAction) -> dict:
        a = action.args or {}
        if action.action == "broadcast":
            return self.call(task_id, "broadcast", self.tools.broadcast, message=str(a["message"]))
        if action.action == "start_contest":
            return self.call(task_id, "start_contest", self.tools.start_contest,
                             type=a["type"], minutes=int(a["minutes"]), fish=a.get("fish"))
        if action.action == "end_contest":
            return self.call(task_id, "end_contest", self.tools.end_contest)
        if action.action == "start_boost":
            return self.call(task_id, "start_boost", self.tools.start_boost,
                             kind=a["kind"], multiplier=float(a["multiplier"]), minutes=int(a["minutes"]))
        return {"ok": False, "error": "unknown_action", "detail": action.action}

    def give(self, task_id: int, entry: dict) -> dict:
        kind, player = entry["kind"], entry["player"]
        if kind == "money":
            return self.call(task_id, "give_money", self.tools.give_money, player=player, amount=int(float(entry["value"])))
        if kind == "title":
            return self.call(task_id, "give_title", self.tools.give_title, player=player, title_id=entry["value"])
        return self.call(task_id, "give_item", self.tools.give_item, player=player, item=entry["value"],
                         amount=int(entry["amount"] or 1))

    # ── LLM only on failure ──
    def decide_recovery(self, task_id: int, what: str, error: dict, attempts: int) -> dict:
        if error.get("error") in {"player_offline", "inventory_full"}:
            # Rule-based, no LLM needed: reward-rules says these are deferred.
            choice = {"choice": "defer", "reason": f"{error.get('error')}：依 reward-rules 記入待發"}
            self.store.log_step(task_id, "operator", "recovery", "rule", {"what": what, "error": error}, choice, True, 0)
            return choice
        if attempts >= 2:
            choice = {"choice": "abort", "reason": "已重試 2 次仍失敗"}
            self.store.log_step(task_id, "operator", "recovery", "limit", {"what": what, "error": error}, choice, True, 0)
            return choice
        decided: dict = {}
        tool = Tool("decide", "回覆處理方式",
                    obj({"choice": {"type": "string", "enum": ["retry", "skip", "defer", "abort", "ask_admin"]},
                         "reason": {"type": "string"}}, ["choice", "reason"]), "meta", lambda **k: k)
        prompt = json.dumps({"failed_action": what, "error": error, "attempts_so_far": attempts}, ensure_ascii=False)
        try:
            resp = self.llm.generate(_RECOVERY_SYSTEM, [types.Content(role="user", parts=[types.Part(text=prompt)])], [tool])
            for fc in resp.function_calls or []:
                if fc.name == "decide":
                    decided = dict(fc.args or {})
        except (AllModelsExhausted, BudgetExceeded, Exception) as e:
            decided = {"choice": "abort", "reason": f"無法取得 LLM 判斷（{e}），保守起見停止"}
        if decided.get("choice") not in {"retry", "skip", "defer", "abort", "ask_admin"}:
            decided = {"choice": "abort", "reason": "LLM 回覆格式不正確，保守起見停止"}
        self.store.log_step(task_id, "operator", "recovery", "llm", {"what": what, "error": error}, decided, True, 0)
        self.on_event("operator_decision", {"what": what, **decided})
        return decided
