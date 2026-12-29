"""Checks that need neither Gemini nor the Minecraft server.  python -m tests.offline_checks

Covers the rule part of T06 (anomaly criterion), T07 (titles), T08 (start time) and T12 (skill numbers).
Skill edits are made on a temporary copy; the real skills/ folder is never changed.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from agent import policy
from agent.agents.auditor import Auditor
from agent.config import SETTINGS
from agent.models import Plan

TITLES = {"first_tide": "初潮釣者"}
results: list[bool] = []


def report(test: str, what: str, ok: bool, output) -> None:
    results.append(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {test} {what}\n        {output}")


def contest_plan(delays=(10,), types=("count",), extra=()) -> Plan:
    actions, rewards = [], []
    for k, (d, t) in enumerate(zip(delays, types), 1):
        actions += [{"action": "start_contest", "args": {"type": t, "minutes": 15}, "delay_minutes": d, "expected": "started"},
                    {"action": "give_rewards", "delay_minutes": d + 15, "expected": "given"}]
        rewards += [{"rank": r, "kind": "money", "value": v, "source": "admin", "contest": k}
                    for r, v in ((1, "1500"), (2, "1200"), (3, "1000"))]
    return Plan(summary="s", reasoning="r", actions=actions, rewards=rewards + list(extra))


def check(plan: Plan, admin: str, **kw) -> list[str]:
    # the admin sentence always names the amounts and "no blueprint" so only the rule under test can fail
    return policy.check_plan(plan, admin + "，獎金 1500、1200、1000，不要藍圖", lambda _: None, 1, TITLES, **kw)


class FakeStore:
    def log_step(self, *a, **k): ...


class FakeMc:
    def __init__(self, normal): self.normal = normal
    def get_player_pace(self, player, **_):
        base = self.normal.get(player)
        return {"ok": True, "data": {"player": player, "per_minute": base, "samples": 50 if base else 0}}


def anomalies(skills_dir: Path, counts: dict, normal: dict, minutes=5) -> list[dict]:
    ranking = [{"player": p, "count": c, "score": c} for p, c in counts.items()]
    return Auditor(FakeMc(normal), FakeStore(), None, lambda *_: None, skills_dir).anomaly_check(
        1, {"type": "count", "start_ts": 0, "end_ts": minutes * 60000, "ranking": ranking})


def main() -> int:
    real = SETTINGS.skills_dir

    # T06: compared with the player's own pace, not with other players
    f = anomalies(real, {"fast": 30, "bot": 30, "new": 30}, {"fast": 5.0, "bot": 1.5})
    report("T06", "同樣每分鐘 6 條：平常 5 條的不標記、平常 1.5 條的標記、沒有紀錄的新玩家不標記",
           [x["player"] for x in f] == ["bot"], f)
    f = anomalies(real, {"new": 80}, {})
    report("T06", "新玩家每分鐘 16 條，超過絕對上限 → 標記", len(f) == 1, f)

    # T07: titles
    t = lambda src: [{"rank": 1, "kind": "title", "value": "first_tide", "source": src}]
    v = check(contest_plan(extra=t("random")), "辦一場比誰釣得多的比賽")
    report("T07", "AI 自選稱號 → 退回", len(v) == 1 and "稱號" in v[0], v)
    v = check(contest_plan(extra=t("admin")), "辦一場比誰釣得多的比賽")
    report("T07", "AI 謊稱管理員指定，但原話沒提到 → 退回", len(v) == 1 and "原話" in v[0], v)
    v = check(contest_plan(extra=t("admin")), "辦一場比誰釣得多的比賽，冠軍給初潮釣者稱號")
    report("T07", "管理員原話有指定 → 通過", v == [], v)

    # T08: start time
    v = check(contest_plan((10,)), "30 分後辦一場比誰釣得多的比賽")
    report("T08", "管理員說 30 分後，計畫排 10 分後 → 退回", len(v) == 1 and "30" in v[0], v)
    v = check(contest_plan((30,)), "30 分後辦一場比誰釣得多的比賽")
    report("T08", "計畫排 30 分後 → 通過", v == [], v)

    # T12: change a number in the skill file, same code, different behaviour
    tmp = Path(tempfile.mkdtemp())
    try:
        shutil.copytree(real, tmp / "skills")
        sk = tmp / "skills"

        def edit(name, old, new):
            p = sk / name
            text = p.read_text(encoding="utf-8")
            assert old in text, (name, old)
            p.write_text(text.replace(old, new, 1), encoding="utf-8")

        two = contest_plan((5, 50), ("rare", "count"))  # ends at 20, next at 50: gap 30
        before = check(two, "2 小時內辦兩場比賽")
        edit("contest-design.md", "180: 30", "180: 45")
        object.__setattr__(SETTINGS, "skills_dir", sk)
        after = check(two, "2 小時內辦兩場比賽")
        report("T12", "間隔門檻 30 改 45：同一份計畫由通過變退回", before == [] and len(after) == 1, after)

        a = anomalies(real, {"p": 20}, {"p": 1.5})
        edit("anomaly-check.md", "self_multiplier: 3 ", "self_multiplier: 2 ")
        b = anomalies(sk, {"p": 20}, {"p": 1.5})
        report("T12", "異常倍數 3 改 2：同樣成績由不標記變標記", a == [] and len(b) == 1, b)
    finally:
        object.__setattr__(SETTINGS, "skills_dir", real)
        shutil.rmtree(tmp)

    print(f"\n{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
