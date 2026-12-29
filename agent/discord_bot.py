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
import logging
import threading
import time

import discord
from discord import app_commands

from . import views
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
            await inter.response.edit_message(content=inter.message.content + f"\n➡️ {inter.user.display_name} 選擇了 **{opt}**",
                                              view=self)
            self.stop()
        return cb

    async def on_timeout(self):
        if not self.fut.done():
            self.fut.set_result(None)


# ───────────────────────── bridge between worker thread and Discord ─────────────────────────

class LiveCard:
    """One Discord message that is edited in place, so a phase does not flood the thread.

    Changes that arrive close together are merged into one edit (Discord limits edits per channel).
    A failed edit is logged and never stops the task: the card is only a view.
    """
    MIN_INTERVAL = 1.2
    MAX_CHARS = 3500

    def __init__(self, runner: "TaskRunner", title: str, color: discord.Color):
        self.runner, self.title, self.color = runner, title, color
        self.lines: list[str] = []
        self.counts: dict[str, int] = {}
        self.status = ""
        self.msg = None
        self._lock = asyncio.Lock()
        self._scheduled = False
        self._last = 0.0

    def embed(self) -> discord.Embed:
        body = [ln + (f"　×{self.counts[ln]}" if self.counts.get(ln, 1) > 1 else "") for ln in list(self.lines)]
        text = "\n".join(body + ([self.status] if self.status else []))
        return discord.Embed(title=self.title, description=views.clip(text or "準備中…", 4000), color=self.color)

    def size(self) -> int:
        return sum(len(ln) + 1 for ln in self.lines)

    def refresh(self) -> None:
        asyncio.run_coroutine_threadsafe(self._later(), self.runner.loop)

    def flush(self) -> None:
        """Wait until the card shows everything; used before another message is posted below it."""
        try:
            self.runner._run(self._push())
        except Exception:
            log.exception("card flush failed")

    async def _later(self) -> None:
        if self._scheduled:
            return
        self._scheduled = True
        try:
            await asyncio.sleep(max(0.0, self._last + self.MIN_INTERVAL - time.monotonic()))
        finally:
            self._scheduled = False
        await self._push()

    async def _push(self) -> None:
        async with self._lock:
            try:
                if self.msg is None:
                    self.msg = await self.runner.thread.send(embed=self.embed())
                else:
                    await self.msg.edit(embed=self.embed())
            except discord.HTTPException:
                log.exception("card update failed")
            self._last = time.monotonic()


class TaskRunner:
    PLANNING = ("🧠 Steward 規劃中", discord.Color.blurple())
    THINKING = "🤔 AI 思考中…（Gemini 忙碌時可能要等 1–2 分鐘）"
    RUNNING = ("⚙️ 執行中：Operator 動手，Auditor 檢查", discord.Color.gold())

    def __init__(self, thread: discord.Thread, loop: asyncio.AbstractEventLoop):
        self.thread = thread
        self.loop = loop
        self.announce = client.get_channel(int(SETTINGS.discord_announce_channel_id or 0))
        self.card: LiveCard | None = None
        self.phase = self.PLANNING
        self.rejects = 0
        self.action: str | None = None   # the Operator line that is waiting for its result

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout=30)

    def post(self, text: str, channel=None):
        ch = channel or self.thread
        if ch is None:
            return
        if ch is self.thread:
            self.close_card()
        for i in range(0, len(text), 1900):
            self._run(ch.send(text[i:i + 1900]))

    def post_embed(self, embed: discord.Embed):
        self.close_card()
        self._run(self.thread.send(embed=embed))

    def ask(self, question: str, options: list[str], styles=None, embed: discord.Embed | None = None) -> str | None:
        fut: cf.Future = cf.Future()
        options = options or ["是", "否"]
        self.close_card()

        async def send():  # discord.ui.View must be created on the event loop thread
            extra = {"embed": embed} if embed else {}
            await self.thread.send(f"❓ **{views.clip(question, 1800)}**", view=ChoiceView(options, fut, styles), **extra)
        self._run(send())
        try:
            return fut.result(timeout=CONFIRM_TIMEOUT + 5)
        except cf.TimeoutError:
            return None

    def ask_admin(self, question: str, options: list[str]) -> str:
        ans = self.ask(question, options)
        return ans if ans is not None else "（管理員 10 分鐘內沒有回覆）"

    # ── live card ──
    def close_card(self, title: str | None = None):
        """Finish the current card; the next step opens a new one below whatever is posted now."""
        if self.card:
            self.card.status = ""
            if title:
                self.card.title = title
            self.card.flush()
        self.card, self.action = None, None

    def _card(self, room: int = 0) -> LiveCard:
        if self.card and self.card.size() + room > LiveCard.MAX_CHARS:
            self.close_card()
        if self.card is None:
            self.card = LiveCard(self, *self.phase)
        return self.card

    def add(self, line: str, count: bool = False):
        card = self._card(len(line))
        if count and line in card.lines:
            card.counts[line] = card.counts.get(line, 1) + 1
        else:
            card.lines.append(line)
        card.status = ""
        card.refresh()

    def status(self, text: str):
        card = self._card(len(text))
        card.status = text
        card.refresh()

    def mark(self, mark: str, note: str):
        """Put the result on the action line instead of posting another message."""
        if self.action is None:
            return
        done = f"{mark} {self.action}" + (f"\n　└ {note}" if note else "")
        card = self._card()
        for i in range(len(card.lines) - 1, -1, -1):
            if self.action in card.lines[i]:
                card.lines[i] = done
                break
        card.refresh()

    # condensed progress for the admin thread; player-facing messages for #活動公告
    def on_event(self, kind: str, p: dict):
        mc = app.mc
        if kind == "tool_call":
            if p["agent"] == "Operator":
                self.action = views.write_line(p["name"], p["args"], mc.display_name, mc.fish_name)
                self.add(f"⏳ {self.action}")
            else:
                line = views.step_line(p["name"], p["args"])
                if line:
                    self.add(line, count=True)
        elif kind == "tool_result":
            if p["agent"] == "Operator":
                self.mark("☑️" if p.get("ok") else "❌", "已送出" if p.get("ok") else views.error_text(p["result"]))
            elif not p.get("ok"):
                label = views.TOOL_LABELS.get(p["name"], p["name"])
                self.add(f"⚠️ {label}失敗：{views.error_text(p['result'])}", count=True)
            if p["agent"] == "Steward":
                self.status(self.THINKING)   # the next LLM call starts now
        elif kind == "policy_reject":
            self.rejects += 1
            self.add(views.reject_lines(p["violations"], self.rejects))
            self.status(self.THINKING)
        elif kind == "operator_decision":
            self.add(views.decision_text(p["choice"], p["reason"]))
        elif kind == "audit":
            if p["what"] == "anomaly_check":
                self.add(views.anomaly_text(p["evidence"]))
            else:
                self.mark(*views.audit_mark(p["what"], p["passed"]))
        elif kind == "waiting":
            # <t:..:R> is a countdown that Discord updates by itself
            self.status(f"⏳ 等待{p['action']}（<t:{int(time.time() + (p.get('seconds') or 0))}:R>）")
        elif kind == "contest_scheduled":
            lines = [f"• **{hhmm(c['at'])}** 開始：{_contest_label(c['args'])}，{c['args'].get('minutes')} 分鐘"
                     for c in p["contests"]]
            self.post("📣 **釣魚比賽預告**\n" + "\n".join(lines) + "\n前三名有獎勵，記得準時上線！",
                      channel=self.announce)
            self.add("📅 **已排定比賽**\n" + "\n".join(lines) + "\n　用 `/schedule` 可以查看或取消")
        elif kind == "cancelled":
            self.add("🚫 排程已取消，遊戲內已公告")
            self.post("📣 原本排定的釣魚比賽已取消，造成不便請見諒。", channel=self.announce)
        elif kind == "rewards_given":
            given = [e for e in p["ledger"] if e["status"] == "given"]
            if given:
                lines = [f"第 {e['rank']} 名 {e['player']}：{mc.display_name(e['kind'], e['value'], int(e['amount'] or 1))}"
                         for e in given]
                self.post("🎁 **獎勵已發放**\n" + "\n".join(lines), channel=self.announce)
        elif kind == "note":
            self.add(f"ℹ️ {p['text']}")
        elif kind == "action_done" and p["action"] == "start_contest":
            self.post(f"🎣 **釣魚比賽開始！** 類型：{_contest_label(p['args'])}，時間 {p['args'].get('minutes')} 分鐘。"
                      f"遊戲上方有倒數條，加油！", channel=self.announce)
        elif kind == "contest_result":
            self.add("🏁 比賽結束，已公布名次")
            self.post(_ranking_text(p["contest"]), channel=self.announce)
        elif kind == "execution_end":
            self.close_card("⚙️ 執行紀錄")
            color = {"done": discord.Color.green(), "partial": discord.Color.gold()}.get(p["status"], discord.Color.red())
            text = f"停止原因：{views.friendly(p['aborted'], mc.display_name)}" if p.get("aborted") else None
            embed = discord.Embed(title=views.end_title(p["status"]), description=text, color=color)
            embed.add_field(name="🎁 獎勵發放", value=views.clip(views.ledger_lines(p["ledger"], mc.display_name), 1024),
                            inline=False)
            embed.add_field(name="📝 Auditor 檢查報告", inline=False,
                            value=views.clip(views.friendly(p["report"], mc.display_name), 1024))
            self.post_embed(embed)


def _plan_embed(plan: Plan) -> discord.Embed:
    embed = discord.Embed(title="📋 計畫", color=discord.Color.blurple(),
                          description=views.clip(views.friendly(plan.summary, app.mc.display_name), 1000))
    for heading, text in views.plan_sections(plan, app.mc.display_name, app.mc.fish_name):
        embed.add_field(name=heading, value=views.clip(text or "無", 1024), inline=False)
    embed.set_footer(text="按下核准前，不會改變遊戲裡的任何東西")
    return embed


def _contest_label(args: dict) -> str:
    t = args.get("type")
    fish = app.mc.fish_name(args["fish"]) if args.get("fish") else None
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
        runner.status(runner.THINKING)   # show at once that the task was received
        result = app.steward(runner.on_event, runner.ask_admin).run(goal)
        if result.status != "plan_proposed" or result.plan is None:
            ok = result.status == "done"
            runner.close_card("🧠 Steward 查詢紀錄")
            runner.post_embed(discord.Embed(
                title="💬 回答" if ok else "⛔ 無法完成",
                description=views.clip(result.message, 4000) if ok else views.blocked_text(result.message),
                color=discord.Color.green() if ok else discord.Color.red()))
            return
        plan = result.plan
        runner.close_card("🧠 Steward 規劃完成")
        ans = runner.ask("要核准這個計畫嗎？", ["核准", "取消"],
                         {"核准": discord.ButtonStyle.success, "取消": discord.ButtonStyle.danger},
                         embed=_plan_embed(plan))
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
    runner.phase = TaskRunner.RUNNING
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
    text = views.ledger_lines(rows, app.mc.display_name) if rows else "沒有待補發或暫扣的獎勵。"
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
