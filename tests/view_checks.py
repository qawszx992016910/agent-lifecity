"""Replays a task through the Discord view with a fake thread.  python -m tests.view_checks

Needs neither Discord, Gemini nor the Minecraft server. Prints what the admin would read.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time
from types import SimpleNamespace

from agent import discord_bot as bot, views
from agent.models import Plan

BLUEPRINTS = {"blueprint:sunflower": "向日葵釣竿藍圖"}
bot.app.mc = SimpleNamespace(
    display_name=lambda kind, value, amount=1: f"{int(float(value)):,} 元" if kind == "money" else BLUEPRINTS.get(value, value),
    fish_name=lambda f: {"trout": "鱒魚"}.get(f, f))
bot.LiveCard.MIN_INTERVAL = 0.05
RAW = ("args", "{", "violations", "pick_id", "gap_rules", "blueprint:", "delay_minutes", "count")
failures: list[str] = []


class FakeMessage:
    def __init__(self, content=None, embed=None):
        self.content, self.embed, self.edits = content, embed, 0

    async def edit(self, embed=None):
        self.embed, self.edits = embed, self.edits + 1


class FakeChannel:
    def __init__(self):
        self.messages: list[FakeMessage] = []

    async def send(self, content=None, embed=None, view=None):
        self.messages.append(FakeMessage(content, embed))
        if view is not None:
            view.fut.set_result("核准")
        return self.messages[-1]

    def text(self) -> str:
        out = []
        for m in self.messages:
            e = m.embed
            out.append("\n".join(filter(None, [m.content, e and e.title, e and e.description]
                                        + [f"[{f.name}]\n{f.value}" for f in (e.fields if e else [])])))
        return "\n\n---- 下一則訊息 ----\n".join(out)


def check(what: str, ok: bool) -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {what}")
    if not ok:
        failures.append(what)


def sample_plan() -> Plan:
    rewards = [{"rank": 1, "kind": "blueprint", "value": "blueprint:sunflower", "source": "random", "pick_id": "a"}] + \
              [{"rank": r, "kind": "money", "value": v, "source": "random", "pick_id": v}
               for r, v in ((1, "1901"), (2, "1701"), (3, "1680"))]
    return Plan(summary="2 分鐘後舉辦 2 分鐘的長度賽 (length)", reasoning="目前 4 人在線，最近都是 count，所以換一種。",
                actions=[{"action": "start_contest", "args": {"type": "length", "fish": "trout", "minutes": 2},
                          "delay_minutes": 2, "expected": "x"},
                         {"action": "give_rewards", "delay_minutes": 4, "expected": "x"}],
                rewards=rewards, risks=["高等玩家可能佔優勢"])


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    thread, announce = FakeChannel(), FakeChannel()
    r = bot.TaskRunner(thread, loop)
    r.announce = announce
    ev = r.on_event

    def read(name, /, **args):
        ev("tool_call", {"agent": "Steward", "name": name, "args": args})
        ev("tool_result", {"agent": "Steward", "name": name, "ok": True, "result": {"ok": True}, "ms": 1})

    def write(name, what, passed, /, ok=True, **args):
        ev("tool_call", {"agent": "Operator", "name": name, "args": args})
        ev("tool_result", {"agent": "Operator", "name": name, "ok": ok, "ms": 1,
                           "result": {"ok": ok, "error": None if ok else "player_offline"}})
        if ok:
            ev("audit", {"what": what, "passed": passed, "evidence": {}})

    r.status(r.THINKING)
    time.sleep(0.3)
    check("收到任務就馬上顯示思考中", len(thread.messages) == 1 and "思考中" in thread.text())
    read("get_server_status"), read("get_recent_contests"), read("load_skill", name="contest-design")
    for _ in range(3):
        read("pick_random_money")
    ev("policy_reject", {"violations": [
        "動作1: 公告內容要放在 args.message（1–120 字）",
        "動作2: args.type 必須是 ['count', 'first', 'length', 'rare'] 其中之一（收到 ''）",
        "動作2: 比賽時長要放在 args.minutes（整數 1–60），收到的 args 是 {}",
        "第 1 場會變成連續第 7 場 count（上限 3 場，見 get_recent_contests）。請換一種類型，並在 reasoning 說明怎麼選的"]})
    r.close_card("🧠 Steward 規劃完成")
    plan = sample_plan()
    check("核准按鈕的答案有傳回", r.ask("要核准這個計畫嗎？", ["核准", "取消"], embed=bot._plan_embed(plan)) == "核准")

    r.phase = bot.TaskRunner.RUNNING
    now = time.time()
    ev("contest_scheduled", {"contests": [{"at": now + 120, "args": plan.actions[0].args}]})
    ev("waiting", {"action": "開賽", "seconds": 120, "at": "20:00"})
    write("start_contest", "start_contest", True, type="length", fish="trout", minutes=2)
    ev("action_done", {"action": "start_contest", "args": plan.actions[0].args})
    ev("contest_result", {"contest": {"type": "length", "ranking": [{"rank": 1, "player": "Bot_A", "score": 41.5}]}})
    ev("audit", {"what": "anomaly_check", "passed": True, "evidence": {"flagged": []}})
    write("give_item", "reward:Bot_A", True, player="Bot_A", item="blueprint:sunflower", amount=1)
    write("give_money", "reward:Bot_B", None, player="Bot_B", amount=1701)
    write("give_money", "reward:Bot_C", True, ok=False, player="Bot_C", amount=1680)
    ledger = [dict(contest_id=1, rank=k, player=p, kind=kd, value=v, amount=1, status=s, detail="") for k, p, kd, v, s in (
        (1, "Bot_A", "blueprint", "blueprint:sunflower", "given"), (1, "Bot_A", "money", "1901", "given"),
        (2, "Bot_B", "money", "1701", "unverified"), (3, "Bot_C", "money", "1680", "deferred"))]
    ev("execution_end", {"status": "partial", "aborted": None, "ledger": ledger,
                         "report": "* 目標達成：部分\n* 比賽型態 count，Bot_A 獲得 blueprint:sunflower"})
    time.sleep(0.3)

    text = thread.text()
    print(text, "\n\n==== 公告頻道 ====\n" + announce.text(), "\n")
    check("討論串只有 4 則訊息（規劃、計畫、執行、結果）", len(thread.messages) == 4)
    left = [w for w in RAW if w in text]
    check(f"沒有 JSON 或內部代號 {left or ''}", not left)
    check("同一個工具重複使用會合併計數", "×3" in text)
    check("魚種顯示中文名稱", "鱒魚" in text and "trout" not in text + announce.text())
    check("執行結果寫回同一行，沒有殘留的等待符號", "⏳" not in text and "思考中" not in text)
    sizes = [len(e) for m in thread.messages if (e := m.embed)]
    check(f"卡片長度在 Discord 上限內 {sizes}", all(s <= 6000 for s in sizes))

    # every rule text that Policy can produce must be readable, including ones without a translation
    check("沒有對照的規則會保留原文", views.violation_text("第1名的rod: 沒看過的原因") == "第1名的rod: 沒看過的原因")
    many = bot.TaskRunner(FakeChannel(), loop)
    for i in range(200):
        many.add(f"ℹ️ 第 {i} 行，用來測試很長的紀錄會不會被切掉")
    many.close_card()
    body = "\n".join(m.embed.description for m in many.thread.messages)
    check("很長的紀錄會換新卡片，不會漏行", len(many.thread.messages) > 1 and all(f"第 {i} 行" in body for i in range(200)))
    print(f"\n{'全部通過' if not failures else '失敗：' + '、'.join(failures)}")
    sys.exit(bool(failures))


if __name__ == "__main__":
    main()
