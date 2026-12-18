"""Discord front-end.

  #營運指令 (admin channel)  /agent 任務:<text>  -> a thread per task:
      Steward progress, questions as buttons, the plan with [核准][取消], execution log, Auditor report
  #活動公告 (announce channel) contest start, final ranking, rewards (player-facing, Chinese names)

Only members with DISCORD_ADMIN_ROLE_ID can start tasks, answer questions or approve plans.
The agents are synchronous (blocking LLM + RCON calls), so each task runs in a worker thread;
the thread talks to Discord through run_coroutine_threadsafe.

    python -m agent.discord_bot
"""
from __future__ import annotations

import asyncio
import concurrent.futures as cf
import json
import logging
import threading

import discord
from discord import app_commands

from .app import build_app
from .config import SETTINGS
from .models import Plan
from .orchestrator import hhmm
from .redeliver import redeliver_pass

log = logging.getLogger("mc-agent")
CONFIRM_TIMEOUT = 600  # 10 minutes, spec §5.3

app = build_app()
intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
_task_lock = threading.Lock()  # one task at a time (shared tool state)


def _is_admin(member) -> bool:
    role_id = int(SETTINGS.discord_admin_role_id or 0)
    return bool(role_id) and any(r.id == role_id for r in getattr(member, "roles", []))


def _short(obj, n=180) -> str:
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return s if len(s) <= n else s[: n - 1] + "…"


# ───────────────────────── buttons ─────────────────────────

class ChoiceView(discord.ui.View):
    """Buttons whose answer is delivered to a worker thread through a Future. Admins only."""

    def __init__(self, options: list[str], fut: cf.Future, styles: dict[str, discord.ButtonStyle] | None = None):
        super().__init__(timeout=CONFIRM_TIMEOUT)
        self.fut = fut
        for opt in options[:5]:
            btn = discord.ui.Button(label=opt[:80], style=(styles or {}).get(opt, discord.ButtonStyle.secondary))
            btn.callback = self._make_cb(opt)
            self.add_item(btn)

    def _make_cb(self, opt: str):
        async def cb(inter: discord.Interaction):
            if not _is_admin(inter.user):
                await inter.response.send_message("只有營運管理員可以操作。", ephemeral=True)
                return
            if not self.fut.done():
                self.fut.set_result(opt)
            for item in self.children:
                item.disabled = True
            await inter.response.edit_message(content=inter.message.content + f"\n➡ **{inter.user.display_name}：{opt}**",
                                              view=self)
            self.stop()
        return cb

    async def on_timeout(self):
        if not self.fut.done():
            self.fut.set_result(None)


# ───────────────────────── bridge between worker thread and Discord ─────────────────────────

class TaskRunner:
    def __init__(self, thread: discord.Thread, loop: asyncio.AbstractEventLoop):
        self.thread = thread
        self.loop = loop
        self.announce = client.get_channel(int(SETTINGS.discord_announce_channel_id or 0))

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout=30)

    def post(self, text: str, channel=None):
        ch = channel or self.thread
        if ch is None:
            return
        for i in range(0, len(text), 1900):
            self._run(ch.send(text[i:i + 1900]))

    def ask(self, question: str, options: list[str], styles=None) -> str | None:
        fut: cf.Future = cf.Future()
        options = options or ["是", "否"]

        async def send():  # discord.ui.View must be created on the event loop thread
            await self.thread.send(f"❓ **Agent 問：** {question}", view=ChoiceView(options, fut, styles))
        self._run(send())
        try:
            return fut.result(timeout=CONFIRM_TIMEOUT + 5)
        except cf.TimeoutError:
            return None

    def ask_admin(self, question: str, options: list[str]) -> str:
        ans = self.ask(question, options)
        return ans if ans is not None else "（管理員 10 分鐘內沒有回覆）"

    # condensed progress for the admin thread; player-facing messages for #活動公告
    def on_event(self, kind: str, p: dict):
        mc = app.mc
        if kind == "tool_call":
            if p["name"] == "load_skill":
                self.post(f"📖 [{p['agent']}] 載入 Skill：`{p['args'].get('name')}`")
            elif p["name"] not in {"propose_plan", "finish", "ask_admin"}:
                self.post(f"🔧 [{p['agent']}] `{p['name']}` {_short(p['args'], 120)}")
        elif kind == "tool_result" and not p.get("ok"):
            self.post(f"⚠ [{p['agent']}] `{p['name']}` 失敗：{_short(p['result'], 200)}")
        elif kind == "policy_reject":
            self.post(f"🛡 Policy 退回計畫：{_short(p, 400)}")
        elif kind == "operator_decision":
            self.post(f"🔧 [Operator] {p['what']} → **{p['choice']}**：{p['reason']}")
        elif kind == "audit":
            mark = {True: "✅", False: "❌", None: "➖"}[p["passed"]]
            self.post(f"{mark} [Auditor] {p['what']}")
        elif kind == "waiting":
            secs = p.get("seconds") or 0
            when = f"{p['at']}，約 {secs // 60} 分 {secs % 60} 秒後" if p.get("at") else f"約 {secs} 秒"
            self.post(f"⏳ 等待{p['action']}（{when}）")
        elif kind == "contest_scheduled":
            lines = [f"• **{hhmm(c['at'])}** 開始：{_contest_label(c['args'])}，{c['args'].get('minutes')} 分鐘"
                     for c in p["contests"]]
            self.post("📣 **釣魚比賽預告**\n" + "\n".join(lines) + "\n前三名有獎勵，記得準時上線！",
                      channel=self.announce)
            self.post("📅 已排程：\n" + "\n".join(lines) + "\n（可用 `/schedule` 查看或取消）")
        elif kind == "cancelled":
            self.post("🚫 排程已取消，遊戲內已公告。")
            self.post("📣 原本排定的釣魚比賽已取消，造成不便請見諒。", channel=self.announce)
        elif kind == "rewards_given":
            given = [e for e in p["ledger"] if e["status"] == "given"]
            if given:
                lines = [f"第 {e['rank']} 名 {e['player']}：{mc.display_name(e['kind'], e['value'], int(e['amount'] or 1))}"
                         for e in given]
                self.post("🎁 **獎勵已發放**\n" + "\n".join(lines), channel=self.announce)
        elif kind == "note":
            self.post(f"ℹ {p['text']}")
        elif kind == "action_done" and p["action"] == "start_contest":
            c = p.get("result") or {}
            self.post(f"🎣 **釣魚比賽開始！** 類型：{_contest_label(p['args'])}，時間 {p['args'].get('minutes')} 分鐘。"
                      f"遊戲上方有倒數條，加油！", channel=self.announce)
        elif kind == "contest_result":
            self.post(_ranking_text(p["contest"]), channel=self.announce)
        elif kind == "execution_end":
            ledger = "\n".join(f"第{e['rank']}名 {e['player']} {mc.display_name(e['kind'], e['value'], int(e['amount'] or 1))}"
                               f" → `{e['status']}` {e['detail'] or ''}" for e in p["ledger"]) or "（無）"
            self.post(f"**執行結束：{p['status']}**" + (f"（{p['aborted']}）" if p.get("aborted") else "")
                      + f"\n📒 帳本：\n{ledger}\n\n📝 **Auditor 報告**\n{p['report']}")


def _contest_label(args: dict) -> str:
    t = args.get("type")
    fish = args.get("fish")
    return {"count": "比誰釣得多", "length": f"{fish} 比長度", "rare": "稀有度積分",
            "first": f"最快釣到 {fish}"}.get(t, t)


def _ranking_text(contest: dict) -> str:
    unit = {"count": " 條", "length": " cm", "rare": " 分", "first": " 秒"}.get(contest.get("type"), "")
    rank = contest.get("ranking") or []
    if not rank:
        return "🏁 釣魚比賽結束，沒有人有成績，本場流局。"
    medal = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = [f"{medal.get(r['rank'], '▫')} {r['rank']}. {r['player']}  {r['score']:g}{unit}" for r in rank[:10]]
    more = f"\n…共 {len(rank)} 人參賽" if len(rank) > 10 else ""
    return "🏁 **釣魚比賽結果**\n" +"\n".join(lines) + more


def run_task(goal: str, runner: TaskRunner) -> None:
    if not _task_lock.acquire(blocking=False):
        runner.post("⛔ 目前有其他任務在執行，請等它結束再下指令。")
        return
    try:
        result = app.steward(runner.on_event, runner.ask_admin).run(goal)
        runner.post(f"**Steward：{result.status}**（{result.steps} 步，LLM {result.llm_calls} 次）\n{result.message}")
        if result.status != "plan_proposed" or result.plan is None:
            return
        plan = result.plan
        acts = "\n".join(f"{i}. `{a.action}` {_short(a.args, 120)}" + (f"（{a.delay_minutes} 分鐘後）" if a.delay_minutes else "")
                         for i, a in enumerate(plan.actions, 1))
        rewards = "\n".join(f"第 {r.rank} 名：{app.mc.display_name(r.kind, r.value, r.amount)}"
                            f"（{'隨機' if r.source == 'random' else '管理員指定'}）" for r in plan.rewards) or "（無）"
        runner.post(f"📋 **計畫**：{plan.summary}\n**理由**：{plan.reasoning}\n**動作**：\n{acts}\n**獎勵**：\n{rewards}"
                    + (f"\n**風險**：{'；'.join(plan.risks)}" if plan.risks else ""))
        ans = runner.ask("要核准這個計畫嗎？（一次核准涵蓋全部動作與獎勵）", ["核准", "取消"],
                         {"核准": discord.ButtonStyle.success, "取消": discord.ButtonStyle.danger})
        if ans != "核准":
            app.store.finish_task(app.current_task["id"], "rejected", {"answer": ans})
            runner.post("已取消，沒有執行任何動作。" if ans else "10 分鐘內沒有核准，計畫已作廢。")
            return
        task_id = app.current_task["id"]
        # long waits must not block new tasks: the approved plan runs in its own thread
        threading.Thread(target=run_plan, args=(task_id, goal, plan, runner), daemon=True,
                         name=f"run-{task_id}").start()
    except Exception as e:  # report instead of dying silently
        log.exception("task failed")
        runner.post(f"💥 任務中斷：{type(e).__name__}: {e}")
    finally:
        _task_lock.release()


def run_plan(task_id: int, goal: str, plan: Plan, runner: "TaskRunner", resume: dict | None = None) -> None:
    try:
        orch = app.orchestrator(runner.on_event, runner.ask_admin)
        if resume:
            orch.run(task_id, goal, plan, approved_at=resume["approved_at"], start_index=resume["next_index"],
                     state=resume["state"])
        else:
            orch.run(task_id, goal, plan, thread_id=str(runner.thread.id))
    except Exception as e:
        log.exception("run failed")
        runner.post(f"💥 執行中斷：{type(e).__name__}: {e}")


# ───────────────────────── commands ─────────────────────────

@tree.command(name="agent", description="交代釣魚營運任務給 Agent（例：辦一場比誰釣得多的比賽）")
@app_commands.describe(任務="想要 Agent 做的事")
async def agent_cmd(inter: discord.Interaction, 任務: str):
    if inter.channel_id != int(SETTINGS.discord_admin_channel_id or 0):
        await inter.response.send_message("請在 #營運指令 頻道使用。", ephemeral=True)
        return
    if not _is_admin(inter.user):
        await inter.response.send_message("只有營運管理員可以下指令。", ephemeral=True)
        return
    await inter.response.send_message(f"📝 收到任務：**{任務}**")
    msg = await inter.original_response()
    thread = await msg.create_thread(name=任務[:90], auto_archive_duration=1440)
    runner = TaskRunner(thread, asyncio.get_running_loop())
    asyncio.get_running_loop().run_in_executor(None, run_task, 任務, runner)


@tree.command(name="pending", description="查看待補發／暫扣的獎勵")
async def pending_cmd(inter: discord.Interaction):
    if not _is_admin(inter.user):
        await inter.response.send_message("只有營運管理員可以查看。", ephemeral=True)
        return
    rows = app.store.ledger_of(status="deferred") + app.store.ledger_of(status="held")
    text = "\n".join(f"第{e['rank']}名 {e['player']} "
                     f"{app.mc.display_name(e['kind'], e['value'], int(e['amount'] or 1))} → `{e['status']}` {e['detail'] or ''}"
                     for e in rows) or "沒有待補發或暫扣的獎勵。"
    await inter.response.send_message(text[:1900], ephemeral=True)


class CancelView(discord.ui.View):
    def __init__(self, runs: list[dict]):
        super().__init__(timeout=600)
        for r in runs[:5]:
            btn = discord.ui.Button(label=f"取消：{r['goal'][:60]}", style=discord.ButtonStyle.danger)
            btn.callback = self._make_cb(r["task_id"], r["goal"])
            self.add_item(btn)

    @staticmethod
    def _make_cb(task_id: int, goal: str):
        async def cb(inter: discord.Interaction):
            if not _is_admin(inter.user):
                await inter.response.send_message("只有營運管理員可以操作。", ephemeral=True)
                return
            app.store.run_set_status(task_id, "cancelled")  # the running thread notices within seconds
            await inter.response.send_message(f"🚫 已取消：{goal}", ephemeral=True)
        return cb


@tree.command(name="schedule", description="查看已排程的釣魚比賽，可以取消")
async def schedule_cmd(inter: discord.Interaction):
    if not _is_admin(inter.user):
        await inter.response.send_message("只有營運管理員可以查看。", ephemeral=True)
        return
    contests = app.store.scheduled_contests()
    runs = app.store.runs_active()
    if not runs:
        await inter.response.send_message("目前沒有排程中的比賽。", ephemeral=True)
        return
    lines = []
    for r in runs:
        mine = [c for c in contests if c["task_id"] == r["task_id"]]
        when = "、".join(f"{hhmm(c['start'])}–{hhmm(c['end'])}" for c in mine) or "進行中／發獎中"
        lines.append(f"• {r['goal']}：{when}")
    await inter.response.send_message("📅 **排程中**\n" + "\n".join(lines), view=CancelView(runs), ephemeral=True)


# ───────────────────────── background re-delivery ─────────────────────────

async def redeliver_loop():
    await client.wait_until_ready()
    admin = client.get_channel(int(SETTINGS.discord_admin_channel_id or 0))
    orch = app.orchestrator(lambda k, p: None, lambda q, o: o[-1])

    def note(kind, p):
        if kind == "note" and admin is not None:
            asyncio.run_coroutine_threadsafe(admin.send(f"🔁 {p['text']}"), client.loop)

    while not client.is_closed():
        if _task_lock.acquire(blocking=False):  # never overlap with a running task
            try:
                await asyncio.to_thread(redeliver_pass, app.store, orch.op, orch.au,
                                        lambda pl, m: app.mc_write.tell(pl, m), note)
            except Exception:
                log.exception("redeliver failed")
            finally:
                _task_lock.release()
        await asyncio.sleep(30)


@client.event
async def on_ready():
    guild_ch = client.get_channel(int(SETTINGS.discord_admin_channel_id or 0))
    if guild_ch is not None:
        tree.copy_global_to(guild=guild_ch.guild)
        await tree.sync(guild=guild_ch.guild)  # guild sync = commands appear immediately
    log.info("logged in as %s; admin channel=%s announce=%s", client.user, guild_ch,
             client.get_channel(int(SETTINGS.discord_announce_channel_id or 0)))
    if not getattr(client, "_redeliver_started", False):
        client._redeliver_started = True
        client.loop.create_task(redeliver_loop())
        client.loop.create_task(resume_loop())


_resuming: set[int] = set()


async def resume_loop():
    while not client.is_closed():
        try:
            await resume_runs()
        except Exception:
            log.exception("resume failed")
        await asyncio.sleep(30)


async def resume_runs():
    """After a bot restart, continue approved plans from where they stopped (once their old process is gone)."""
    for r in app.store.runs_orphaned():
        if r["task_id"] in _resuming:
            continue
        _resuming.add(r["task_id"])
        try:
            thread = client.get_channel(int(r["thread_id"])) or await client.fetch_channel(int(r["thread_id"]))
        except Exception:
            thread = client.get_channel(int(SETTINGS.discord_admin_channel_id or 0))
        runner = TaskRunner(thread, asyncio.get_running_loop())
        await thread.send(f"🔄 Bot 重新啟動，繼續執行排程：{r['goal']}")
        threading.Thread(target=run_plan, args=(r["task_id"], r["goal"], Plan.model_validate(r["plan"]), runner, r),
                         daemon=True, name=f"run-{r['task_id']}").start()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not SETTINGS.discord_token:
        raise SystemExit("DISCORD_TOKEN is empty in .env")
    client.run(SETTINGS.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
