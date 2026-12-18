"""Two scheduled 1-minute contests (start at +1 and +4 minutes) through the Orchestrator. No LLM for planning."""
import sys
from agent.app import build_app
from agent.cli import on_event
from agent.models import Plan

sys.stdout.reconfigure(encoding="utf-8")
app = build_app()
task_id = app.store.new_task("[manual test] 排程兩場")
rw = lambda k, a, b, c: [
    {"rank": 1, "kind": "blueprint", "value": "blueprint:sunflower", "source": "admin", "contest": k},
    {"rank": 1, "kind": "money", "value": a, "source": "admin", "contest": k},
    {"rank": 2, "kind": "money", "value": b, "source": "admin", "contest": k},
    {"rank": 3, "kind": "money", "value": c, "source": "admin", "contest": k}]
plan = Plan.model_validate({
    "summary": "排程兩場 1 分鐘數量賽（手動測試）", "reasoning": "test",
    "actions": [
        {"action": "start_contest", "args": {"type": "count", "minutes": 1}, "delay_minutes": 1, "expected": "active"},
        {"action": "give_rewards", "args": {}, "delay_minutes": 2, "expected": "given"},
        {"action": "start_contest", "args": {"type": "count", "minutes": 1}, "delay_minutes": 4, "expected": "active"},
        {"action": "give_rewards", "args": {}, "delay_minutes": 5, "expected": "given"},
    ],
    "rewards": rw(1, "1500", "1200", "1000") + rw(2, "1400", "1100", "900"),
})
app.orchestrator(on_event, lambda q, o: (print("❓", q), o[0])[1]).run(task_id, plan.summary, plan)
