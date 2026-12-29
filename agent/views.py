"""Turns agent events into short Chinese text for Discord.

Pure functions only (no Discord, no LLM), so tests/view_checks.py can check every message offline.
The raw data stays in the database; what the LLM receives is not changed by anything here.
"""
from __future__ import annotations

import re
from typing import Callable

NameFn = Callable[[str, str, int], str]     # (kind, value, amount) -> reward name
FishFn = Callable[[str], str]               # fish id -> fish name

# tool -> (label, repeated calls are counted on one line)
TOOL_LABELS = {
    "get_server_status": "查看伺服器狀態",
    "get_online_players": "查看在線玩家",
    "get_player_stats": "查看玩家資料",
    "get_recent_catches": "查看最近的漁獲",
    "get_player_pace": "查看玩家平常的釣魚速度",
    "get_leaderboard": "查看排行榜",
    "get_fish_catalog": "查詢魚種資料",
    "get_fish_summary": "查看各魚種被釣到的次數",
    "get_active_events": "查看進行中的加倍活動",
    "get_contest_status": "查看目前的比賽",
    "get_reward_catalog": "查看可發的獎勵",
    "get_schedule": "查看已排定的比賽",
    "get_recent_contests": "查看最近辦過的比賽",
    "check_inventory": "查看玩家背包",
    "get_balance": "查看玩家餘額",
    "has_title": "查看玩家稱號",
    "pick_random_blueprint": "隨機抽出藍圖",
    "pick_random_money": "隨機抽出獎金",
}
SKILL_LABELS = {"contest-design": "怎麼設計比賽", "reward-rules": "怎麼發獎勵",
                "activity-analysis": "怎麼判斷活躍度", "anomaly-check": "怎麼檢查異常成績"}
ERROR_LABELS = {"timeout": "伺服器沒有回應", "server_unreachable": "連不上伺服器", "connection_closed": "連線中斷",
                "player_offline": "玩家不在線上", "inventory_full": "玩家背包已滿", "bad_args": "工具參數不正確",
                "unknown_tool": "沒有這個工具", "tool_exception": "工具執行錯誤"}
CHOICE_LABELS = {"retry": "再試一次", "skip": "跳過這個動作", "defer": "先記下來，稍後補發",
                 "abort": "停止整個計畫", "ask_admin": "交給管理員決定"}
TYPE_NAMES = {"count": "數量賽", "length": "長度賽", "rare": "稀有度賽", "first": "搶先賽"}
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
STATUS_LABELS = {"given": "✅ 已發放", "deferred": "🕒 稍後補發", "held": "✋ 暫扣", "failed": "❌ 發放失敗",
                 "unverified": "⚠️ 無法確認，請人工檢查", "pending": "🕒 尚未發放"}


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def contest_name(args: dict, fish: FishFn = lambda f: f) -> str:
    f = args.get("fish")
    f = fish(str(f)) if f else ""
    return {"count": "比誰釣得多", "length": f"比誰的{f}最長", "rare": "比誰釣到的魚稀有",
            "first": f"比誰先釣到{f}"}.get(args.get("type"), "釣魚比賽")


def friendly(text: str, name: NameFn | None = None) -> str:
    """Replace internal codes that the LLM or Policy leaves in normal sentences."""
    s = str(text)
    if name:
        s = re.sub(r"\bblueprint:[a-z0-9_]+", lambda m: name("blueprint", m.group(0), 1), s)
    s = re.sub(r"\s*[（(]\s*`?(?:count|length|rare|first)`?\s*[）)]", "", s)
    s = re.sub(r"(?<![A-Za-z0-9_])`?(count|length|rare|first)`?(?![A-Za-z0-9_])", lambda m: TYPE_NAMES[m.group(1)], s)
    return s


# ───────────────────────── planning ─────────────────────────

def step_line(name: str, args: dict) -> str | None:
    """One line for a Steward tool call; None = shown elsewhere (plan card, question, answer)."""
    if name in {"propose_plan", "finish", "ask_admin"}:
        return None
    if name == "load_skill":
        skill = str(args.get("name", ""))
        return f"📖 讀取做法：{SKILL_LABELS.get(skill, skill)}　`{skill}`"
    who = f"（{args['player']}）" if args.get("player") else ""
    return f"🔧 {TOOL_LABELS.get(name, '使用工具')}{who}　`{name}`"


_VIOLATIONS: list[tuple[str, str]] = [
    (r"args\.message", "公告沒有寫內容，或超過字數上限"),
    (r"args\.type 必須|比賽類型必須", "沒有選擇比賽方式"),
    (r"比賽時長", "比賽時間沒有填，或不在 1–60 分鐘內"),
    (r"args\.fish", "這種比賽要指定魚種"),
    (r"args\.kind|args\.multiplier|加倍時長", "加倍活動的種類、倍率或時間不正確"),
    (r"稱號", "稱號只能由管理員指定"),
    (r"同一個 pick_id", "同一個抽獎結果被重複使用"),
    (r"pick_random_blueprint|隨機藍圖", "冠軍少了一張隨機藍圖，或藍圖不是抽出來的"),
    (r"隨機金額要依名次", "獎金要名次越前面越多"),
    (r"pick_id|隨機結果|沒有出現在管理員原話", "獎勵不是管理員指定的，也不是系統抽出來的"),
    (r"要有第 1、2、3 名的獎勵", "前三名的獎勵沒有寫完整"),
    (r"會變成連續第 (\d+) 場 (\w+)（上限 (\d+) 場", "{t}會變成連續第 {0} 場，上限是 {2} 場，要換一種"),
    (r"比賽類型全是 (\w+)", "每一場都是{t}，要有變化"),
    (r"依時間先後", "動作沒有按照時間先後排列"),
    (r"管理員沒有指定時間", "開賽時間要排在核准後 1–60 分鐘內"),
    (r"管理員說 ([\d.]+) 分鐘後開始", "開賽時間和管理員說的 {0} 分鐘後不一樣"),
    (r"管理員要在 ([\d.]+) 分鐘內辦完", "比賽會超過管理員要求的 {0} 分鐘"),
    (r"分鐘內放不下", "時間不夠辦這麼多場"),
    (r"只隔 (-?\d+) 分鐘，至少要 (\d+) 分鐘", "兩場比賽只隔 {0} 分鐘，至少要 {1} 分鐘"),
    (r"和已排好的比賽", "和已經排好的比賽時間衝突"),
    (r"give_rewards", "每場比賽結束後都要安排發獎"),
    (r"沒有對應的比賽", "有獎勵沒有對應到比賽"),
    (r"沒有任何動作", "計畫裡沒有要做的事"),
    (r"validation error", "計畫的格式不完整"),
]


def violation_text(v: str) -> str:
    for pattern, text in _VIOLATIONS:
        m = re.search(pattern, v)
        if m:
            groups = m.groups()
            kind = next((TYPE_NAMES[g] for g in groups if g in TYPE_NAMES), "同一種比賽")
            return text.format(*groups, t=kind)
    return clip(friendly(v), 120)


def reject_lines(violations: list[str], nth: int) -> str:
    unique = list(dict.fromkeys(violation_text(v) for v in violations))
    more = [f"　• 還有 {len(unique) - 5} 項"] if len(unique) > 5 else []
    return "\n".join([f"🛡️ **計畫不符合規則，退回修改（第 {nth} 次）**"] + [f"　• {t}" for t in unique[:5]] + more)


def blocked_text(message: str) -> str:
    if message.startswith("計畫多次不符合規則"):
        parts = message.split("：", 1)[-1].split("；")
        reasons = list(dict.fromkeys(violation_text(p) for p in parts if p.strip()))
        return "計畫修改多次仍不符合規則，所以先停下來：\n" + "\n".join(f"• {r}" for r in reasons[:5])
    return clip(friendly(message), 1500)


def _after(minutes: int) -> str:
    return "核准後立刻" if not minutes else f"核准後 {minutes} 分鐘"


def plan_sections(plan, name: NameFn, fish: FishFn = lambda f: f) -> list[tuple[str, str]]:
    """(heading, text) blocks of the plan card."""
    flow, contests = [], 0
    for a in plan.actions:
        args, when = a.args or {}, _after(a.delay_minutes)
        if a.action == "start_contest":
            contests += 1
            flow.append(f"• **{when}** 開賽：{contest_name(args, fish)}，{args.get('minutes')} 分鐘")
        elif a.action == "give_rewards":
            flow.append("• **比賽結束後** 檢查成績並發獎")
        elif a.action == "broadcast":
            flow.append(f"• **{when}** 遊戲內公告：「{args.get('message', '')}」")
        elif a.action == "start_boost":
            kind = {"exp": "經驗", "sell": "賣價"}.get(args.get("kind"), "")
            flow.append(f"• **{when}** {kind}加倍 {args.get('multiplier')} 倍，{args.get('minutes')} 分鐘")
        elif a.action == "end_contest":
            flow.append(f"• **{when}** 結束目前的比賽")
    prizes = []
    for k in sorted({r.contest for r in plan.rewards}):
        if contests > 1:
            prizes.append(f"**第 {k} 場**")
        for rank in sorted({r.rank for r in plan.rewards if r.contest == k}):
            items = [r for r in plan.rewards if r.contest == k and r.rank == rank]
            text = "、".join(name(r.kind, r.value, r.amount) for r in items)
            source = "系統抽出" if all(r.source == "random" for r in items) else \
                "管理員指定" if all(r.source == "admin" for r in items) else "部分由系統抽出"
            prizes.append(f"{MEDALS.get(rank, '▫️')} 第 {rank} 名：{text}（{source}）")
    out = [("🗓️ 流程", "\n".join(flow)), ("🎁 獎勵", "\n".join(prizes) or "沒有獎勵"),
           ("💡 為什麼這樣安排", friendly(plan.reasoning, name))]
    if plan.risks:
        out.append(("⚠️ 注意", "\n".join(f"• {friendly(r, name)}" for r in plan.risks)))
    return out


# ───────────────────────── execution ─────────────────────────

def write_line(name: str, args: dict, reward: NameFn, fish: FishFn = lambda f: f) -> str:
    """One line for an Operator write call (without the result mark)."""
    p = args.get("player")
    if name == "broadcast":
        return f"遊戲內公告：「{args.get('message', '')}」　`{name}`"
    if name == "start_contest":
        return f"開始比賽：{contest_name(args, fish)}，{args.get('minutes')} 分鐘　`{name}`"
    if name == "end_contest":
        return f"結束比賽　`{name}`"
    if name == "start_boost":
        kind = {"exp": "經驗", "sell": "賣價"}.get(args.get("kind"), "")
        return f"開啟{kind}加倍 {args.get('multiplier')} 倍，{args.get('minutes')} 分鐘　`{name}`"
    if name == "give_money":
        return f"發給 {p}：{reward('money', str(args.get('amount')), 1)}　`{name}`"
    if name == "give_title":
        return f"發給 {p}：{reward('title', str(args.get('title_id')), 1)}　`{name}`"
    if name == "give_item":
        return f"發給 {p}：{reward('item', str(args.get('item')), int(args.get('amount') or 1))}　`{name}`"
    return f"執行動作　`{name}`"


def audit_mark(what: str, passed: bool | None) -> tuple[str, str]:
    """(mark, note) added to the action line that the Auditor just checked."""
    if passed is True:
        return "✅", "Auditor 已確認"
    if passed is False:
        return "❌", "Auditor 檢查後發現不符"
    return ("☑️", "已送出") if what == "broadcast" else ("⚠️", "Auditor 無法確認")


def anomaly_text(evidence: dict) -> str:
    flagged = evidence.get("flagged") or []
    if not flagged:
        return "✅ Auditor 檢查成績：沒有異常"
    return "\n".join(["⚠️ **Auditor 檢查成績：有疑似異常**"] + [f"　• {f['player']}：{f['reason']}" for f in flagged])


def error_text(result: dict) -> str:
    code = str(result.get("error") or "")
    return ERROR_LABELS.get(code) or clip(str(result.get("detail") or code or "未知原因"), 120)


def decision_text(choice: str, reason: str) -> str:
    return f"↪️ Operator 決定：**{CHOICE_LABELS.get(choice, choice)}**\n　原因：{clip(friendly(reason), 200)}"


def ledger_lines(ledger: list[dict], name: NameFn) -> str:
    groups: dict[tuple, list[dict]] = {}
    for e in ledger:
        groups.setdefault((e.get("contest_id"), e["rank"], e["player"], e["status"]), []).append(e)
    many = len({k[0] for k in groups}) > 1
    order = {c: i for i, c in enumerate(dict.fromkeys(k[0] for k in groups), 1)}
    lines, shown = [], None
    for (contest, rank, player, status), items in groups.items():
        if many and contest != shown:
            shown = contest
            lines.append(f"**第 {order[contest]} 場**")
        text = "、".join(name(e["kind"], e["value"], int(e["amount"] or 1)) for e in items)
        lines.append(f"{MEDALS.get(rank, '▫️')} {player}：{text}　{STATUS_LABELS.get(status, status)}")
    return "\n".join(lines) or "這次沒有發獎"


def end_title(status: str) -> str:
    return {"done": "✅ 任務完成", "partial": "⚠️ 任務完成，但有項目沒通過檢查", "cancelled": "🚫 任務已取消",
            "blocked": "⛔ 任務中途停止"}.get(status, "任務結束")
