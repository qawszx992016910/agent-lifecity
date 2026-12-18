"""Auditor: read-only. Verifies what actually happened on the server — it never sees the
Operator's own claims, only the expected outcome from the plan — and checks fairness.

Code does the comparisons (cheap, deterministic). The LLM is called once at the end to write
the verdict with evidence for the admin.
"""
from __future__ import annotations

import json
import re
import time
from typing import Callable

from google.genai import types

from ..llm import LLM, AllModelsExhausted, BudgetExceeded
from ..models import PlanAction
from ..store import Store
from ..tools.mc_tools import McTools

EventFn = Callable[[str, dict], None]

_SUMMARY_SYSTEM = """你是釣魚營運系統中的 Auditor（驗證者）。你只看伺服器讀回的實際結果，不採信執行者的自述。
根據提供的資料，寫一份給管理員的驗證報告（繁體中文，條列，150 字內）：
1. 目標是否達成（是／部分／否）
2. 每項動作與獎勵的驗證結果，附關鍵數字
3. 待處理事項（待發、異常、無法驗證的項目）
只能使用資料中的數字，不可推測。若 stopped_early_because 有值，照實寫出停止原因（例如管理員取消），不要寫成系統異常。不要提比賽編號、ID 或帳本編號。"""


class Auditor:
    def __init__(self, mc: McTools, store: Store, llm: LLM, on_event: EventFn, skills_dir=None):
        self.skills_dir = skills_dir
        self.mc = mc
        self.store = store
        self.llm = llm
        self.on_event = on_event

    def _read(self, task_id: int, name: str, fn, **kwargs) -> dict:
        t0 = time.time()
        out = fn(**kwargs)
        ms = int((time.time() - t0) * 1000)
        self.store.log_step(task_id, "auditor", "read", name, kwargs, out, bool(out.get("ok")), ms)
        self.on_event("tool_result", {"agent": "Auditor", "name": name, "ok": out.get("ok"), "result": out, "ms": ms})
        return out

    def _verdict(self, task_id: int, what: str, passed: bool | None, evidence: dict) -> dict:
        v = {"what": what, "passed": passed, "evidence": evidence}
        self.store.log_step(task_id, "auditor", "verdict", what, {}, v, passed is not False, 0)
        self.on_event("audit", v)
        return v

    # ── per-action verification ──
    def verify_action(self, task_id: int, action: PlanAction) -> dict:
        a = action.args or {}
        if action.action == "broadcast":
            st = self._read(task_id, "get_server_status", self.mc.get_server_status)
            return self._verdict(task_id, "broadcast", None,
                                 {"note": "聊天訊息無法讀回；只能確認伺服器在線",
                                  "online_count": st.get("data", {}).get("online_count")})
        if action.action == "start_contest":
            st = self._read(task_id, "get_contest_status", self.mc.get_contest_status)
            cur = (st.get("data") or {}).get("current")
            ok = bool(cur and cur.get("active") and cur.get("type") == a.get("type")
                      and (not a.get("fish") or cur.get("fish") == a.get("fish")))
            return self._verdict(task_id, "start_contest", ok, {"expected": a, "actual": cur})
        if action.action == "end_contest":
            st = self._read(task_id, "get_contest_status", self.mc.get_contest_status)
            d = st.get("data") or {}
            return self._verdict(task_id, "end_contest", d.get("current") is None, {"last": d.get("last")})
        if action.action == "start_boost":
            ev = self._read(task_id, "get_active_events", self.mc.get_active_events)
            want = {"exp": "EXP_GLOBAL", "sell": "SELL_GLOBAL"}.get(a.get("kind"))
            ok = any(e.get("type") == want and abs(e.get("multiplier", 0) - float(a.get("multiplier", 0))) < 1e-6
                     for e in ev.get("data") or [])
            return self._verdict(task_id, "start_boost", ok, {"expected": a, "events": ev.get("data")})
        return self._verdict(task_id, action.action, None, {"note": "no read-back for this action"})

    # ── fairness check (skills/anomaly-check.md) ──
    DEFAULT_THRESHOLDS = {"self_multiplier": 3.0, "min_catches": 10, "min_baseline_samples": 10,
                          "absolute_max_per_minute": 15.0, "first_min_seconds": 10}

    def thresholds(self) -> dict:
        """Read the numbers from the skill file every time, so the admin can tune them without code."""
        th = dict(self.DEFAULT_THRESHOLDS)
        if self.skills_dir is None:
            return th
        try:
            text = (self.skills_dir / "anomaly-check.md").read_text(encoding="utf-8")
            block = re.search(r"```thresholds\n(.*?)```", text, re.S)
            for line in (block.group(1).splitlines() if block else []):
                m = re.match(r"\s*(\w+)\s*:\s*([\d.]+)", line)
                if m and m.group(1) in th:
                    th[m.group(1)] = float(m.group(2))
        except OSError:
            pass
        return th

    def anomaly_check(self, task_id: int, contest: dict) -> list[dict]:
        th = self.thresholds()
        ranking = contest.get("ranking") or []
        minutes = max((contest["end_ts"] - contest["start_ts"]) / 60000.0, 1 / 60)
        flagged, details = [], []
        if contest.get("type") == "first":
            for r in ranking[:1]:
                if r["score"] < th["first_min_seconds"]:
                    flagged.append({"player": r["player"], "reason": f"開賽 {r['score']} 秒就釣到"})
        else:
            for r in ranking:
                rate = r["count"] / minutes
                pace = self._read(task_id, "get_player_pace", self.mc.get_player_pace, player=r["player"],
                                  exclude_from_ms=contest["start_ts"], exclude_to_ms=contest["end_ts"])
                pd = pace.get("data") or {}
                base = pd.get("per_minute") if (pd.get("samples") or 0) >= th["min_baseline_samples"] else None
                d = {"player": r["player"], "contest_per_minute": round(rate, 2), "normal_per_minute": base,
                     "baseline_samples": pd.get("samples")}
                details.append(d)
                if rate > th["absolute_max_per_minute"]:
                    flagged.append({"player": r["player"], "reason":
                                    f"每分鐘 {rate:.1f} 條，超過絕對上限 {th['absolute_max_per_minute']:g}"})
                elif base and r["count"] >= th["min_catches"] and rate > th["self_multiplier"] * base:
                    flagged.append({"player": r["player"], "reason":
                                    f"比賽中每分鐘 {rate:.1f} 條，是他自己平常（{base:.1f}）的 {rate / base:.1f} 倍"})
        self._verdict(task_id, "anomaly_check", not flagged,
                      {"minutes": round(minutes, 1), "thresholds": th, "players": details, "flagged": flagged})
        return flagged

    # ── reward read-back ──
    def snapshot(self, task_id: int, entry: dict) -> float | int | bool | None:
        """Value before giving, so the after-value proves the delivery."""
        kind, player = entry["kind"], entry["player"]
        if kind == "money":
            r = self._read(task_id, "get_balance", self.mc.get_balance, player=player)
            return (r.get("data") or {}).get("balance")
        if kind == "title":
            r = self._read(task_id, "has_title", self.mc.has_title, player=player, title_id=entry["value"])
            return (r.get("data") or {}).get("has")
        r = self._read(task_id, "check_inventory", self.mc.check_inventory, player=player, item=entry["value"])
        return (r.get("data") or {}).get("count") if r.get("ok") else None

    def verify_reward(self, task_id: int, entry: dict, before) -> dict:
        after = self.snapshot(task_id, entry)
        kind = entry["kind"]
        if before is None or after is None:
            # could not read the state -> neither pass nor fail; flag for the admin
            return self._verdict(task_id, f"reward:{entry['player']}:{kind}:{entry['value']}", None,
                                 {"before": before, "after": after, "note": "讀回失敗，無法驗證，請人工確認"})
        if kind == "money":
            ok = before is not None and after is not None and abs((after - before) - float(entry["value"])) < 0.01
        elif kind == "title":
            ok = after is True
        else:
            ok = before is not None and after is not None and after - before >= int(entry["amount"] or 1)
        return self._verdict(task_id, f"reward:{entry['player']}:{kind}:{entry['value']}", ok,
                             {"before": before, "after": after, "expected_delta": entry["value"] if kind == "money" else entry["amount"]})

    # ── final report (one LLM call) ──
    def summarize(self, task_id: int, goal: str, plan: dict, verdicts: list[dict], ledger: list[dict],
                  stopped: str | None = None) -> str:
        data = _drop_ids({"goal": goal, "plan_summary": plan.get("summary"), "verdicts": verdicts, "ledger": ledger,
                          "stopped_early_because": stopped})
        try:
            resp = self.llm.generate(_SUMMARY_SYSTEM, [types.Content(role="user", parts=[
                types.Part(text=json.dumps(data, ensure_ascii=False)[:12000])])], [])
            text = (resp.text or "").strip()
        except (AllModelsExhausted, BudgetExceeded, Exception) as e:
            text = ""
            self.store.log_step(task_id, "auditor", "summary_error", "llm", {}, str(e), False, 0)
        if not text:  # fall back to a code-written summary
            passed = sum(1 for v in verdicts if v["passed"] is True)
            failed = [v["what"] for v in verdicts if v["passed"] is False]
            text = f"驗證：{passed} 項通過，{len(failed)} 項失敗{('：' + '、'.join(failed)) if failed else ''}。"
        self.store.log_step(task_id, "auditor", "summary", "report", {}, text, True, 0)
        return text


def _drop_ids(obj):
    """Internal ids (contest id, ledger id, task id) mean nothing to the admin: keep them out of the report."""
    if isinstance(obj, dict):
        return {k: _drop_ids(v) for k, v in obj.items() if k not in {"id", "contest_id", "task_id", "pick_id"}}
    if isinstance(obj, list):
        return [_drop_ids(x) for x in obj]
    return obj
