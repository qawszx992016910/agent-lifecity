"""Orchestrator (plain code, not an LLM): runs an APPROVED plan, possibly over several hours.

For each action, in order: wait until its time (approval + delay_minutes) -> Operator executes ->
on failure the Operator decides a bounded recovery -> Auditor reads back and verifies.

Scheduling (user rules):
  - after approval, upcoming contests are announced right away (Discord + in game), and players get
    in-game reminders 5 min and 1 min before each start
  - give_rewards waits for ITS contest to end, the Auditor checks fairness BEFORE anything is given,
    then every reward is verified after it is given
  - progress is saved after every action (runs table), so a bot restart resumes the plan; a contest
    whose start was missed by more than LATE_LIMIT minutes is skipped instead of starting late
  - the admin can cancel a run at any time (/schedule); waiting checks for that every few seconds
"""
from __future__ import annotations

import datetime as dt
import time
from typing import Callable

from .agents.auditor import Auditor
from .agents.operator import Operator
from .models import Plan
from .store import Store

EventFn = Callable[[str, dict], None]
AskFn = Callable[[str, list[str]], str]

POLL_SECONDS = 10
WAIT_SLICE = 5          # seconds between cancel checks while waiting
LATE_LIMIT = 10         # minutes: later than this, a contest start is skipped (after a restart)
REMIND_AT = (5, 1)      # minutes before start


def hhmm(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%H:%M")


def contest_label(args: dict, fish_name: Callable[[str], str] = lambda f: f) -> str:
    t, fish = args.get("type"), args.get("fish")
    fish = fish_name(fish) if fish else fish
    return {"count": "比誰釣得多", "length": f"{fish} 比長度", "rare": "稀有度積分",
            "first": f"最快釣到 {fish}"}.get(t, str(t))


class Cancelled(Exception):
    pass


class Orchestrator:
    def __init__(self, operator: Operator, auditor: Auditor, store: Store, on_event: EventFn, ask_admin: AskFn,
                 sleep: Callable[[float], None] = time.sleep):
        self.op = operator
        self.au = auditor
        self.store = store
        self.on_event = on_event
        self.ask_admin = ask_admin
        self.sleep = sleep
        self._announced: set = set()

    # ───────────────────────── main loop ─────────────────────────
    def run(self, task_id: int, goal: str, plan: Plan, approved_at: float | None = None,
            start_index: int = 0, state: dict | None = None, thread_id: str | None = None) -> dict:
        resumed = approved_at is not None
        approved_at = approved_at or time.time()
        if not resumed:
            self.store.run_save(task_id, goal, plan.model_dump(), approved_at, thread_id)
        self.store.run_heartbeat(task_id)
        st = state or {}
        st.setdefault("k", 0)                 # contests reached so far (started or skipped)
        st.setdefault("contest_ids", {})      # "k" -> bridge contest id
        st.setdefault("skipped", {})          # "k" -> reason
        st.setdefault("verdicts", [])
        verdicts: list[dict] = st["verdicts"]
        aborted = None
        cancelled = False

        previewed = resumed
        try:
            for i in range(start_index, len(plan.actions)):
                action = plan.actions[i]
                due = approved_at + action.delay_minutes * 60
                # the timed preview goes out AFTER the plan's own immediate announcements, so it is the
                # last (most visible) line in chat and is not buried by a vaguer message
                if not previewed and not (action.action == "broadcast" and action.delay_minutes == 0):
                    previewed = True
                    self._preview(task_id, plan, approved_at)

                if action.action == "start_contest":
                    st["k"] += 1
                    k = st["k"]
                    late = (time.time() - due) / 60
                    if late > LATE_LIMIT:
                        st["skipped"][str(k)] = f"錯過預定開賽時間 {hhmm(due)}（晚了 {late:.0f} 分鐘）"
                        self.on_event("note", {"text": f"第 {k} 場：{st['skipped'][str(k)]}，這場取消"})
                        self._save(task_id, i + 1, st)
                        continue
                    self._wait_until(task_id, due, contest_args=action.args)
                elif action.action == "give_rewards":
                    k = st["k"]
                    if str(k) not in st["skipped"]:
                        v, ab = self._rewards(task_id, plan, k, st["contest_ids"].get(str(k)),
                                              self._contest_minutes(plan, k))
                        verdicts += v
                        if ab:
                            aborted = ab
                            self._save(task_id, i + 1, st)
                            break
                    self._save(task_id, i + 1, st)
                    continue
                else:
                    self._wait_until(task_id, due)

                out, d = self._execute(task_id, i, action)
                if not out.get("ok"):
                    verdicts.append({"what": action.action, "passed": False, "evidence": {"error": out, "decision": d}})
                    if action.action == "start_contest":
                        st["skipped"][str(st["k"])] = f"開賽失敗：{out.get('error')}"
                    self._save(task_id, i + 1, st)
                    if d["choice"] == "abort":
                        aborted = f"動作{i + 1} {action.action} 失敗：{d['reason']}"
                        break
                    continue

                self.on_event("action_done", {"action": action.action, "args": action.args,
                                              "result": out.get("data"), "contest": st["k"]})
                if action.action == "start_contest":
                    st["contest_ids"][str(st["k"])] = (out.get("data") or {}).get("id")
                verdicts.append(self.au.verify_action(task_id, action))
                if action.action == "end_contest":
                    self._announce_result(out.get("data") or {})
                self._save(task_id, i + 1, st)
        except Cancelled:
            cancelled = True
            aborted = "管理員取消了排程"
            self._cancel_cleanup(task_id)

        ledger = self.store.ledger_of(task_id)
        report = self.au.summarize(task_id, goal, plan.model_dump(), verdicts, ledger, stopped=aborted)
        if cancelled:
            status = "cancelled"
        elif aborted:
            status = "blocked"
        else:
            status = "done" if all(v["passed"] is not False for v in verdicts) else "partial"
        result = {"status": status, "aborted": aborted, "report": report, "verdicts": verdicts, "ledger": ledger,
                  "skipped": st["skipped"]}
        self.store.finish_task(task_id, f"executed:{status}", result)
        if not cancelled:
            self.store.run_set_status(task_id, "done")
        self.on_event("execution_end", result)
        return result

    # ───────────────────────── helpers ─────────────────────────
    def _save(self, task_id: int, next_index: int, st: dict) -> None:
        self.store.run_progress(task_id, next_index, st)

    @staticmethod
    def _contest_minutes(plan: Plan, k: int) -> int:
        starts = [a for a in plan.actions if a.action == "start_contest"]
        return int(starts[k - 1].args.get("minutes", 0)) if 0 < k <= len(starts) else 0

    def _execute(self, task_id: int, i: int, action) -> tuple[dict, dict]:
        attempts, d = 0, {"choice": "none", "reason": ""}
        while True:
            out = self.op.execute_action(task_id, action)
            if out.get("ok"):
                return out, d
            attempts += 1
            d = self.op.decide_recovery(task_id, f"動作{i + 1} {action.action} {action.args}", out, attempts)
            if d["choice"] == "retry":
                self.sleep(2)
                continue
            if d["choice"] == "ask_admin":
                ans = self.ask_admin(f"動作「{action.action}」失敗：{out.get('error')} {out.get('detail')}。要怎麼處理？",
                                     ["跳過這個動作", "停止整個計畫"])
                d = {"choice": "skip" if ans.startswith("跳過") else "abort", "reason": f"管理員選擇：{ans}"}
            return out, d

    def _preview(self, task_id: int, plan: Plan, approved_at: float) -> None:
        """Announce upcoming contests right after approval, so players have time to come online."""
        upcoming = [{"at": approved_at + a.delay_minutes * 60, "args": a.args}
                    for a in plan.actions if a.action == "start_contest"]
        if not upcoming or max(a.delay_minutes for a in plan.actions if a.action == "start_contest") < 2:
            return  # everything starts right away: the start announcement is enough
        self.on_event("contest_scheduled", {"contests": upcoming})
        parts = "、".join(f"{hhmm(c['at'])} {contest_label(c['args'], self.au.mc.fish_name)}" for c in upcoming)
        self.op.call(task_id, "broadcast", self.op.tools.broadcast,
                     message=f"⏰ 比賽時間：{parts}，前三名有獎勵，記得準時參加！")

    def _wait_until(self, task_id: int, due: float, contest_args: dict | None = None) -> None:
        """Sleep until `due`, checking for cancellation; before a contest, remind players in game."""
        if due - time.time() > 30:
            self.on_event("waiting", {"action": "開賽" if contest_args is not None else "下一個動作",
                                      "seconds": int(due - time.time()), "at": hhmm(due)})
        # reminders already in the past (short delay) are not sent late
        pending = [m for m in REMIND_AT if contest_args is not None and due - time.time() > m * 60 + 30]
        while True:
            if self.store.run_status(task_id) == "cancelled":
                raise Cancelled()
            self.store.run_heartbeat(task_id)
            left = due - time.time()
            if left <= 0:
                return
            for m in list(pending):
                if left <= m * 60:
                    pending.remove(m)
                    self.op.call(task_id, "broadcast", self.op.tools.broadcast,
                                 message=f"釣魚比賽（{contest_label(contest_args, self.au.mc.fish_name)}）將在 {m} 分鐘後開始！")
            self.sleep(min(WAIT_SLICE, left))

    def _cancel_cleanup(self, task_id: int) -> None:
        cur = (self.au.mc.get_contest_status().get("data") or {}).get("current")
        if cur:
            self.op.call(task_id, "end_contest", self.op.tools.end_contest)
        self.op.call(task_id, "broadcast", self.op.tools.broadcast, message="原本排定的釣魚比賽已取消。")
        self.on_event("cancelled", {})

    def _announce_result(self, contest: dict) -> None:
        cid = contest.get("id")
        if cid is not None and cid in self._announced:
            return
        self._announced.add(cid)
        self.on_event("contest_result", {"contest": contest})

    # ───────────────────────── rewards ─────────────────────────
    def _rewards(self, task_id: int, plan: Plan, k: int, contest_id: int | None,
                 minutes: int) -> tuple[list[dict], str | None]:
        verdicts: list[dict] = []
        contest = self._wait_contest_end(task_id, contest_id, minutes)
        if contest is None:
            return verdicts, f"第 {k} 場等不到比賽結束，未發獎"

        self._announce_result(contest)
        flagged = {f["player"]: f["reason"] for f in self.au.anomaly_check(task_id, contest)}

        # rank -> players (ties share a rank; score 0 does not count)
        by_rank: dict[int, list[str]] = {}
        for r in contest.get("ranking") or []:
            if r["score"] > 0:
                by_rank.setdefault(r["rank"], []).append(r["player"])
        if not by_rank:
            self.on_event("note", {"text": f"第 {k} 場沒有人得分，不發獎"})
            return [{"what": f"rewards:{k}", "passed": None, "evidence": {"note": "no scorers"}}], None

        for reward in plan.rewards:
            if reward.contest != k:
                continue
            for player in by_rank.get(reward.rank, []):
                self.store.ledger_add(task_id, contest_id, player, reward.rank, reward.kind, reward.value, reward.amount)

        pending = [e for e in self.store.ledger_of(task_id, status="pending") if e["contest_id"] == contest_id]
        decisions: dict[str, bool] = {}  # ask the admin ONCE per flagged player, covering all their rewards
        for player, reason in flagged.items():
            items = [self.au.mc.display_name(e["kind"], e["value"], int(e["amount"] or 1))
                     for e in pending if e["player"] == player]
            if items:
                ans = self.ask_admin(f"⚠ {player} 成績疑似異常（{reason}）。他的獎勵：{'、'.join(items)}。要發嗎？",
                                     ["照發", "暫扣"])
                decisions[player] = ans.startswith("照發")

        for entry in pending:
            player = entry["player"]
            if player in flagged and not decisions.get(player, False):
                self.store.ledger_set(entry["id"], "held", f"管理員暫扣：{flagged[player]}")
                verdicts.append({"what": f"reward:{player}", "passed": None, "evidence": {"held": flagged[player]}})
                continue

            before = self.au.snapshot(task_id, entry)
            out = self.op.give(task_id, entry)
            if not out.get("ok"):
                d = self.op.decide_recovery(task_id, f"發獎 {player} {entry['kind']} {entry['value']}", out, 1)
                status = "deferred" if d["choice"] == "defer" else "failed"
                self.store.ledger_set(entry["id"], status, f"{out.get('error')}：{d['reason']}")
                verdicts.append({"what": f"reward:{player}:{entry['kind']}", "passed": False,
                                 "evidence": {"error": out.get("error"), "ledger": status}})
                continue
            v = self.au.verify_reward(task_id, entry, before)
            status, detail = {True: ("given", "verified"), None: ("unverified", "讀回失敗，請人工確認"),
                              False: ("failed", "read-back mismatch")}[v["passed"]]
            self.store.ledger_set(entry["id"], status, detail)
            verdicts.append(v)
        self.on_event("rewards_given", {"contest": k, "ledger": [e for e in self.store.ledger_of(task_id)
                                                                   if e["contest_id"] == contest_id]})
        return verdicts, None

    def _wait_contest_end(self, task_id: int, contest_id: int | None, minutes: int) -> dict | None:
        deadline = time.time() + (minutes + 3) * 60
        announced = False
        while time.time() < deadline:
            if self.store.run_status(task_id) == "cancelled":
                raise Cancelled()
            self.store.run_heartbeat(task_id)
            st = self.au.mc.get_contest_status()
            d = st.get("data") or {}
            last = d.get("last")
            if d.get("current") is None and last and (contest_id is None or last.get("id") == contest_id):
                self.store.log_step(task_id, "auditor", "read", "get_contest_status", {}, st, True, 0)
                return last
            if not announced:
                rem = (d.get("current") or {}).get("remaining_seconds")
                self.on_event("waiting", {"action": "比賽結束", "seconds": rem})
                announced = True
            self.sleep(POLL_SECONDS)
        return None
