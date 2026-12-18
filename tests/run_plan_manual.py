"""Run a hand-written plan through Operator/Auditor/Orchestrator (no Steward, saves LLM quota)."""
import sys
from agent.app import build_app
from agent.cli import on_event
from agent.models import Plan

sys.stdout.reconfigure(encoding="utf-8")
minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 2
app = build_app()
task_id = app.store.new_task(f"[manual test] {minutes} 分鐘數量賽")
plan = Plan.model_validate({
    "summary": f"{minutes} 分鐘數量賽（手動測試）", "reasoning": "test",
    "actions": [
        {"action": "broadcast", "args": {"message": f"測試比賽：{minutes} 分鐘比誰釣得多，現在開始！"}, "expected": "sent"},
        {"action": "start_contest", "args": {"type": "count", "minutes": minutes}, "expected": "contest active"},
        {"action": "give_rewards", "args": {}, "expected": "rewards delivered"},
    ],
    "rewards": [
        {"rank": 1, "kind": "blueprint", "value": "blueprint:sunflower", "amount": 1, "source": "admin"},
        {"rank": 1, "kind": "money", "value": "1500", "source": "admin"},
        {"rank": 2, "kind": "money", "value": "1200", "source": "admin"},
        {"rank": 3, "kind": "money", "value": "1000", "source": "admin"},
    ],
})
answers = lambda q, opts: (lambda a: (print("❓", q, "→ 自動回答:", a), a)[1])(("暫扣" if "異常" in q else (opts[0] if opts else "y")))
app.orchestrator(on_event, answers).run(task_id, plan.summary, plan)
