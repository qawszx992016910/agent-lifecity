"""Steward: understands the goal, reads state, picks skills, proposes a plan or answers.

It has NO write tools. Anything that changes the game must go through propose_plan,
which is checked by Policy and then approved by the admin (spec §4).
"""
from __future__ import annotations

import datetime

import json
import time
from typing import Callable

from google.genai import types
from pydantic import ValidationError

from ..config import SETTINGS
from ..llm import LLM, AllModelsExhausted, BudgetExceeded
from ..models import Plan, TaskResult
from ..policy import check_plan
from ..skills import Skills
from ..store import Store
from ..tools.registry import Registry, Tool, obj

def inline_refs(schema: dict) -> dict:
    """Gemini's schema support is safest without $ref/$defs, so inline them."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


EventFn = Callable[[str, dict], None]          # (event type, payload) -> UI (terminal / Discord)
AskFn = Callable[[str, list[str]], str]        # (question, options) -> admin answer

_SYSTEM = """你是 Minecraft 伺服器釣魚社群的營運 Agent 中的 Steward（規劃者）。

{soul}

## 你的工作
- 理解管理員的目標，用讀取工具查伺服器實際狀態，再決定下一步。
- 你沒有任何會改變遊戲的工具。要辦比賽、開活動、公告、發獎，一律用 propose_plan 提出計畫，由程式檢查規則、管理員核准後，交給 Operator 執行。
- 單純的問題（例如「誰在線」）：查完直接用 finish 回答，不要提計畫。
- 不需要查資料就能回答的問題，不要呼叫工具，直接 finish。
- 任務需要時先用 load_skill 載入對應的 Skill 再照做。可用的 Skill：
{skills}

## 時間
- 現在時間：{now}（伺服器所在地時間）。
- 計畫裡的 delay_minutes = 管理員按「核准」後幾分鐘執行。start_contest 的 delay_minutes 就是開賽時間。
- 管理員說了時間（「30 分後」「4 小時內兩場」「晚上 8 點」）就照他的；沒說就由你決定，1–60 分鐘後開始。
- 辦比賽前用 get_schedule 看已經排好的比賽，避免撞期。

## 規則
- 每個數字和事實都要來自工具結果。沒有就說沒有。
- 魚名、條件不明確，或對到多個選項 → ask_admin。
- 隨機獎勵（藍圖、金額）一定用 pick_random_* 工具產生，計畫裡附上 pick_id 並標 source=random。
- 管理員明確說的獎勵標 source=admin。稱號只能是管理員指定的。
- propose_plan 若被規則退回，依退回原因修正後再提。
- 回覆管理員一律用繁體中文。
"""


class Steward:
    def __init__(self, registry: Registry, skills: Skills, store: Store, llm: LLM,
                 on_event: EventFn, ask_admin: AskFn, title_names: Callable[[], dict[str, str]]):
        self.registry = registry
        self.skills = skills
        self.store = store
        self.llm = llm
        self.on_event = on_event
        self.ask_admin_fn = ask_admin
        self.title_names = title_names

    # ── control tools (exist only inside a Steward run) ──
    def _control_tools(self) -> list[Tool]:
        S = {"type": "string"}
        plan_schema = inline_refs(Plan.model_json_schema())
        return [
            Tool("load_skill", "載入一份 Skill 的完整內容（做法與判斷規則）。",
                 obj({"name": S}, ["name"]), "meta", lambda name: self.skills.load(name)),
            Tool("ask_admin", "向管理員提問並等待回答。條件不明確、需要管理員決定時使用。",
                 obj({"question": S, "options": {"type": "array", "items": S}}, ["question"]), "meta",
                 lambda question, options=None: {"ok": True, "data": {"answer": self._ask(question, options or [])}}),
            Tool("propose_plan", "提出會改變遊戲的計畫（比賽、活動、公告、發獎），送去規則檢查與管理員核准。",
                 {"type": "object", "properties": {"plan": plan_schema}, "required": ["plan"]}, "meta",
                 lambda plan: {}),  # handled specially in run()
            Tool("finish", "任務結束：回答管理員的問題，或說明為什麼無法完成。",
                 obj({"message": S, "status": {"type": "string", "enum": ["done", "blocked"]}}, ["message", "status"]),
                 "meta", lambda message, status="done": {}),  # handled specially
        ]

    def _ask(self, question: str, options: list[str]) -> str:
        answer = self.ask_admin_fn(question, options)
        self._admin_texts.append(answer)  # admin answers count as admin instructions for Policy
        return answer

    def _system_prompt(self) -> str:
        soul = SETTINGS.soul_path.read_text(encoding="utf-8") if SETTINGS.soul_path.exists() else ""
        skills = "\n".join(f"  - {s['name']}：{s['description']}" for s in self.skills.index())
        now = datetime.datetime.now().strftime("%Y-%m-%d（%a）%H:%M")
        return _SYSTEM.format(soul=soul, skills=skills, now=now)

    def run(self, goal: str) -> TaskResult:
        task_id = self.store.new_task(goal)
        tools = self.registry.for_agent({"read", "meta"}) + self._control_tools()
        by_name = {t.name: t for t in tools}
        system = self._system_prompt()
        contents: list[types.Content] = [types.Content(role="user", parts=[types.Part(text=goal)])]
        revisions = 0
        self._admin_texts = [goal]
        self.on_event("task_start", {"task_id": task_id, "goal": goal})

        def done(result: TaskResult) -> TaskResult:
            result.steps, result.llm_calls = step, self.llm.calls
            self.on_event("models_used", {"models": self.llm.used_models})
            self.store.finish_task(task_id, result.status, result.model_dump())
            self.on_event("task_end", {"task_id": task_id, **result.model_dump()})
            return result

        step = 0
        while step < SETTINGS.max_steward_steps:
            step += 1
            try:
                resp = self.llm.generate(system, contents, tools)
            except AllModelsExhausted as e:
                return done(TaskResult(status="blocked", message=f"今天的 Gemini 免費額度全部用完，明天再試。（{e}）"))
            except BudgetExceeded as e:
                return done(TaskResult(status="blocked", message=f"已達 LLM 呼叫上限，停止。（{e}）"))
            except Exception as e:  # API down, key invalid ...
                return done(TaskResult(status="blocked", message=f"LLM 呼叫失敗：{e}"))

            cand = resp.candidates[0].content if resp.candidates else None
            calls = resp.function_calls or []
            if cand is None:
                return done(TaskResult(status="blocked", message="LLM 沒有回應內容"))
            contents.append(cand)

            if not calls:  # plain text answer = finish
                text = (resp.text or "").strip() or "（沒有回應）"
                self.store.log_step(task_id, "steward", "answer", "text", {}, text, True, 0)
                return done(TaskResult(status="done", message=text))

            responses: list[types.Part] = []
            for fc in calls:
                name, args = fc.name, dict(fc.args or {})
                self.on_event("tool_call", {"agent": "Steward", "name": name, "args": args})

                if name == "finish":
                    self.store.log_step(task_id, "steward", "finish", name, args, {}, True, 0)
                    return done(TaskResult(status=args.get("status", "done"), message=args.get("message", "")))

                if name == "propose_plan":
                    result = self._check_plan(task_id, goal, args)
                    if result is None:
                        plan = Plan.model_validate(args["plan"])
                        self.store.log_step(task_id, "steward", "plan", name, args, {"policy": "pass"}, True, 0)
                        return done(TaskResult(status="plan_proposed", message=plan.summary, plan=plan))
                    revisions += 1
                    self.store.log_step(task_id, "policy", "reject", name, args, result, False, 0)
                    self.on_event("policy_reject", {"violations": result["violations"]})
                    if revisions > SETTINGS.max_plan_revisions:
                        return done(TaskResult(status="blocked",
                                               message="計畫多次不符合規則，停止並交給管理員：" + "；".join(result["violations"])))
                    responses.append(types.Part.from_function_response(name=name, response=result))
                    continue

                tool = by_name.get(name)
                t0 = time.time()
                if tool is None:
                    out = {"ok": False, "error": "unknown_tool", "detail": name}
                else:
                    out = self._run_tool(tool, args)
                ms = int((time.time() - t0) * 1000)
                self.store.log_step(task_id, "steward", tool.kind if tool else "?", name, args, out, bool(out.get("ok")), ms)
                self.on_event("tool_result", {"agent": "Steward", "name": name, "ok": out.get("ok"), "result": out, "ms": ms})
                responses.append(types.Part.from_function_response(name=name, response=out))

            contents.append(types.Content(role="user", parts=responses))

        return done(TaskResult(status="blocked", message=f"已達最大步數 {SETTINGS.max_steward_steps}，停止。"))

    def _run_tool(self, tool: Tool, args: dict) -> dict:
        attempts = 1 + (SETTINGS.tool_retries if tool.retryable else 0)
        out: dict = {}
        for i in range(attempts):
            try:
                out = tool.func(**args)
            except TypeError as e:
                return {"ok": False, "error": "bad_args", "detail": str(e)}
            except Exception as e:
                out = {"ok": False, "error": "tool_exception", "detail": str(e)}
            transport_fail = out.get("error") in {"timeout", "server_unreachable", "connection_closed"}
            if not transport_fail:
                return out
            if i < attempts - 1:
                time.sleep(2)
        out["retries"] = attempts - 1
        return out

    def _check_plan(self, task_id: int, goal: str, args: dict) -> dict | None:
        try:
            plan = Plan.model_validate(args.get("plan", {}))
        except ValidationError as e:
            return {"ok": False, "error": "invalid_plan", "violations": [str(e)[:800]]}
        admin_text = "\n".join(self._admin_texts)
        violations = check_plan(plan, admin_text, self.store.get_pick, task_id, self.title_names(),
                                existing=self.store.scheduled_contests(exclude_task=task_id),
                                recent_types=[c["type"] for c in self.store.recent_contests(exclude_task=task_id)])
        if violations:
            return {"ok": False, "error": "policy_violation", "violations": violations}
        return None
