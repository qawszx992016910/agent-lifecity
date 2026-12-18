"""Terminal runner (P2): python -m agent.cli "目標"   — no Discord needed."""
from __future__ import annotations

import json
import sys

from .app import build_app


def _short(obj, n: int = 300) -> str:
    s = json.dumps(obj, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


def on_event(kind: str, p: dict) -> None:
    if kind == "task_start":
        print(f"\n=== 任務 #{p['task_id']}：{p['goal']}")
    elif kind == "tool_call":
        print(f"  → [{p['agent']}] {p['name']}({_short(p['args'], 200)})")
    elif kind == "tool_result":
        mark = "✓" if p["ok"] else "✗"
        print(f"    {mark} {p['ms']}ms {_short(p['result'])}")
    elif kind == "policy_reject":
        print("  ⛔ Policy 退回：")
        for v in p["violations"]:
            print("     -", v)
    elif kind == "models_used":
        print(f"  （使用模型：{' → '.join(p['models']) or '無'}）")
    elif kind == "waiting":
        print(f"  ⏳ 等待 {p['action']}（約 {p['seconds']} 秒）")
    elif kind == "audit":
        mark = {True: "✅", False: "❌", None: "➖"}[p["passed"]]
        print(f"  {mark} [Auditor] {p['what']} {_short(p['evidence'], 250)}")
    elif kind == "operator_decision":
        print(f"  🔧 [Operator] {p['what']} → {p['choice']}：{p['reason']}")
    elif kind == "note":
        print(f"  ℹ {p['text']}")
    elif kind == "execution_end":
        print(f"\n=== 執行結束：{p['status']}" + (f"（{p['aborted']}）" if p.get("aborted") else ""))
        print("📒 帳本：")
        for e in p["ledger"]:
            print(f"   第{e['rank']}名 {e['player']} {e['kind']} {e['value']} → {e['status']} {e['detail'] or ''}")
        print("\n📝 Auditor 報告：\n" + p["report"])
    elif kind == "task_end":
        print(f"\n=== 結束：{p['status']}（{p['steps']} 步，LLM {p['llm_calls']} 次）")
        print(p["message"])
        if p.get("plan"):
            print("\n📋 計畫：")
            print(json.dumps(p["plan"], ensure_ascii=False, indent=2))


def ask_admin(question: str, options: list[str]) -> str:
    print(f"\n❓ Agent 問：{question}")
    for i, o in enumerate(options, 1):
        print(f"   {i}. {o}")
    ans = input("你的回答> ").strip()
    if ans.isdigit() and options and 1 <= int(ans) <= len(options):
        return options[int(ans) - 1]
    return ans


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    goal = " ".join(sys.argv[1:]) or input("任務> ")
    app = build_app()
    result = app.steward(on_event, ask_admin).run(goal)
    if result.status != "plan_proposed" or result.plan is None:
        return
    ans = input("\n要核准這個計畫嗎？(y = 核准 / 其他 = 取消)> ").strip().lower()
    if ans != "y":
        print("已取消，沒有執行任何動作。")
        return
    task_id = app.current_task["id"]
    app.orchestrator(on_event, ask_admin).run(task_id, goal, result.plan)


if __name__ == "__main__":
    main()
