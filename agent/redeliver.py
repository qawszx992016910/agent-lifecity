"""Re-delivery of deferred rewards (ledger status = deferred).

Runs as a loop (later inside the Discord bot). Every pass:
  - player still offline           -> stays deferred, nothing happens
  - player online, room in bag     -> Operator gives, Auditor reads back -> given
  - player online, bag still full  -> stays deferred; player gets ONE private reminder per reward
                                      (no spam), and is retried every pass until there is room
No LLM calls: these are rule cases from skills/reward-rules.md.

    python -m agent.redeliver          # one pass
    python -m agent.redeliver --watch  # every 30 s until Ctrl+C
"""
from __future__ import annotations

import sys
import time

from .agents.auditor import Auditor
from .agents.operator import Operator

INTERVAL = 30
_reminded: set[int] = set()  # ledger ids already told "inventory full" (per process)


def redeliver_pass(store, operator: Operator, auditor: Auditor, tell, on_event) -> list[dict]:
    done = []
    res = auditor.mc.get_online_players()
    if not res.get("ok"):
        return done  # server unreachable: try again next pass
    online = {p["player"].lower() for p in res.get("data") or []}
    for entry in store.ledger_of(status="deferred"):
        task_id, player = entry["task_id"], entry["player"]
        label = auditor.mc.display_name(entry["kind"], entry["value"], int(entry["amount"] or 1))
        if player.lower() not in online:
            continue  # wait for the player to come back
        before = auditor.snapshot(task_id, entry)
        out = operator.give(task_id, entry)
        if out.get("ok"):
            v = auditor.verify_reward(task_id, entry, before)
            status = {True: "given", None: "unverified", False: "failed"}[v["passed"]]
            store.ledger_set(entry["id"], status, "補發" + ("成功並驗證" if v["passed"] else "：讀回不符或無法讀回"))
            if v["passed"]:
                tell(player, f"已補發你的第 {entry['rank']} 名比賽獎勵：{label}")
            done.append({**entry, "status": status})
            on_event("note", {"text": f"補發給 {player}：{label}，" + {
                "given": "已送達並確認", "unverified": "已送出，但無法確認"}.get(status, "檢查後發現不符，請人工確認")})
        elif out.get("error") == "inventory_full":
            if entry["id"] not in _reminded:
                r = tell(player, f"你有第 {entry['rank']} 名比賽獎勵（{label}）待領，但背包已滿。"
                                 f"請清出空位，系統會自動補發。")
                if r.get("ok"):
                    _reminded.add(entry["id"])
                    on_event("note", {"text": f"{player} 背包仍滿，已私訊提醒，稍後再試"})
            store.ledger_set(entry["id"], "deferred", "inventory_full：等待玩家清出空位")
        elif out.get("error") == "player_offline":
            pass  # wait for the player to come back
        else:
            store.ledger_set(entry["id"], "deferred", f"補發失敗：{out.get('error')}，稍後再試")
    return done


def main() -> None:
    from .app import build_app
    from .cli import on_event
    sys.stdout.reconfigure(encoding="utf-8")
    app = build_app()
    orch = app.orchestrator(on_event, lambda q, o: o[-1])
    tell = lambda p, m: app.mc_write.tell(p, m)
    watch = "--watch" in sys.argv
    while True:
        pending = app.store.ledger_of(status="deferred")
        if pending:
            redeliver_pass(app.store, orch.op, orch.au, tell, on_event)
        elif not watch:
            print("沒有待補發的獎勵。")
        if not watch:
            break
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
