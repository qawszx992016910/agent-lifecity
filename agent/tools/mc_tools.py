"""Read tools for the Minecraft side (via UFAgentBridge) plus random pickers.

Every function returns a plain dict: {"ok": True, "data": ...} or {"ok": False, "error": ..., "detail": ...}.
Large bridge replies are trimmed here so the LLM only sees what it needs (token budget).
"""
from __future__ import annotations

import random
import secrets
import re
import time
from typing import Callable

from ..rcon import BridgeClient, RconError
from .registry import Registry, Tool, obj


class McTools:
    def __init__(self, bridge: BridgeClient, save_pick: Callable[[str, str, str], None]):
        self.bridge = bridge
        self._save_pick = save_pick  # (pick_id, kind, value)
        self._cache: dict[str, tuple[float, dict]] = {}

    # ── transport ──
    def _call(self, *args: str, cache_s: float = 0) -> dict:
        key = " ".join(args)
        if cache_s and key in self._cache and time.time() - self._cache[key][0] < cache_s:
            return self._cache[key][1]
        res: dict = {}
        for attempt in range(2):  # reads are safe to repeat: reconnect once on a dropped connection
            try:
                res = self.bridge.call(*args).as_dict()
                break
            except RconError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
                if e.code not in {"connection_closed", "timeout", "server_unreachable"} or attempt == 1:
                    return res
                time.sleep(0.5)
        if cache_s and res.get("ok"):
            self._cache[key] = (time.time(), res)
        return res

    # ── read tools ──
    def get_server_status(self) -> dict:
        res = self._call("ping")
        # one source of truth for "who is online": the player list (includes simulated players on the
        # demo server). Otherwise the two tools disagree and the model may trust the wrong one.
        online = self._call("online")
        if res.get("ok") and online.get("ok"):
            res = {**res, "data": {**res["data"], "online_count": len(online.get("data") or [])}}
        return res

    def get_online_players(self) -> dict:
        return self._call("online")

    def get_player_stats(self, player: str) -> dict:
        return self._call("stats", player)

    def get_recent_catches(self, minutes: int = 60, player: str | None = None) -> dict:
        args = ["catches", str(int(minutes))] + ([player] if player else [])
        return self._call(*args)

    def get_player_pace(self, player: str, exclude_from_ms: int = 0, exclude_to_ms: int = 0, minutes: int = 10080) -> dict:
        args = ["pace", player, str(int(minutes))]
        if exclude_to_ms > exclude_from_ms:
            args += [str(int(exclude_from_ms)), str(int(exclude_to_ms))]
        return self._call(*args)

    def get_leaderboard(self, kind: str = "daily", limit: int = 10) -> dict:
        return self._call("top", kind, str(int(limit)))

    def get_fish_catalog(self, name_query: str | None = None, grade: str | None = None,
                         zone: str | None = None) -> dict:
        res = self._call("fishlist", cache_s=300)
        if not res.get("ok"):
            return res
        fish = res["data"]
        if name_query:
            q = name_query.strip().lower()
            fish = [f for f in fish if q in f["id"].lower() or q in f["name"]]
        if grade:
            fish = [f for f in fish if f["grade"].upper() == grade.upper()]
        if zone:
            fish = [f for f in fish if any(z.split("(")[0] == zone for z in f["zones"])]
        detailed = len(fish) <= 5  # biome lists are long; only include them for small result sets
        out = []
        for f in fish:
            item = {k: f[k] for k in ("id", "name", "grade", "min_length", "max_length", "time", "zones")}
            if detailed:
                item["biomes"] = f["biomes"]
            out.append(item)
        return {"ok": True, "data": {"count": len(out), "fish": out}}

    def get_fish_summary(self, limit: int = 15, only_never_caught: bool = False) -> dict:
        res = self._call("fishsummary", cache_s=60)
        if not res.get("ok"):
            return res
        rows = res["data"]
        never = [r for r in rows if r["caught_total"] == 0]
        if only_never_caught:
            rows = never
        return {"ok": True, "data": {
            "total_species": len(res["data"]),
            "never_caught_count": len(never),
            "rarest_first": rows[: max(1, min(int(limit), 69))],
            "note": "last_caught_ts only exists for catches after the bridge was installed",
        }}

    def get_active_events(self) -> dict:
        return self._call("events")

    def get_contest_status(self) -> dict:
        return self._call("contest", "status")

    def display_name(self, kind: str, value: str, amount: int = 1) -> str:
        """Human-readable reward text for players/admins: 向日葵釣竿藍圖 instead of blueprint:sunflower."""
        if kind == "money":
            return f"{int(float(value)):,} 元"
        res = self._call("rewards", cache_s=60)
        d = res.get("data") or {}
        strip = lambda s: re.sub(r"[&§][0-9a-fk-or]", "", s or "", flags=re.I)
        name = None
        if kind == "title":
            name = (d.get("titles") or {}).get(value)
            return f"稱號「{strip(name) if name else value}」"
        for group in ("blueprints", "rods", "special_items"):
            for item in d.get(group) or []:
                if item.get("id") == value:
                    name = strip(item.get("name"))
                    if group == "blueprints" and not name.endswith("藍圖"):
                        name += "藍圖"
        name = name or value
        return name if amount <= 1 else f"{name} ×{amount}"

    def fish_name(self, fish_id: str) -> str:
        """Chinese fish name for players/admins; falls back to the id when the server cannot be read."""
        res = self._call("fishlist", cache_s=300)
        return next((f["name"] for f in res.get("data") or [] if f.get("id") == fish_id), fish_id)

    def get_reward_catalog(self, kind: str = "summary", query: str | None = None) -> dict:
        res = self._call("rewards", cache_s=60)
        if not res.get("ok"):
            return res
        d = res["data"]
        if kind == "titles":
            return {"ok": True, "data": d["titles"]}
        if kind == "blueprints":
            return {"ok": True, "data": d["blueprints"]}
        if kind == "rods":
            rods = d["rods"]
            if query:
                rods = [r for r in rods if query.lower() in r["id"].lower() or query in r["name"]]
            return {"ok": True, "data": {"count": len(rods), "rods": rods[:30]}}
        return {"ok": True, "data": {
            "titles_count": len(d["titles"]),
            "blueprints": d["blueprints"],
            "special_items": d["special_items"],
            "rods_count": len(d["rods"]),
            "money_available": d["money_available"],
            "vanilla_items": d["vanilla_items"],
        }}

    def check_inventory(self, player: str, item: str) -> dict:
        return self._call("inv", player, item)

    def get_balance(self, player: str) -> dict:
        return self._call("balance", player)

    def has_title(self, player: str, title_id: str) -> dict:
        return self._call("hastitle", player, title_id)

    # ── random pickers (meta) ──
    def pick_random_blueprint(self) -> dict:
        res = self._call("rewards", cache_s=60)
        if not res.get("ok"):
            return res
        bps = res["data"]["blueprints"]
        if not bps:
            return {"ok": False, "error": "no_blueprints", "detail": "ForgePlugin has no recipes"}
        choice = random.choice(bps)
        pick_id = "pick-" + secrets.token_hex(4)
        self._save_pick(pick_id, "blueprint", choice["id"])
        return {"ok": True, "data": {"pick_id": pick_id, "blueprint": choice["id"], "name": choice["name"],
                                     "chosen_from": len(bps)}}

    def pick_random_money(self, min_amount: int = 1000, max_amount: int = 2000) -> dict:
        if min_amount < 1 or max_amount < min_amount:
            return {"ok": False, "error": "bad_args", "detail": "need 1 <= min <= max"}
        value = random.randint(min_amount, max_amount)
        pick_id = "pick-" + secrets.token_hex(4)
        self._save_pick(pick_id, "money", str(value))
        return {"ok": True, "data": {"pick_id": pick_id, "amount": value, "range": [min_amount, max_amount]}}


def register_mc_read_tools(reg: Registry, t: McTools) -> None:
    S = {"type": "string"}
    I = {"type": "integer"}
    B = {"type": "boolean"}
    reg.add(Tool("get_server_status",
                 "伺服器是否在線、遊戲內現在是白天或晚上、在線人數。任務開始時先呼叫，確認伺服器可用。",
                 obj(), "read", lambda: t.get_server_status()))
    reg.add(Tool("get_online_players",
                 "目前在線玩家清單：名稱、釣魚等級、總漁獲、今日漁獲、所在釣魚區。決定活動是否可行、誰能參加時使用。",
                 obj(), "read", lambda: t.get_online_players()))
    reg.add(Tool("get_player_stats",
                 "單一玩家的釣魚資料：等級、總數、今日／本週數量、各魚種數量、最長紀錄（僅在線時）、近 60 分鐘漁獲數。",
                 obj({"player": S}, ["player"]), "read", lambda player: t.get_player_stats(player)))
    reg.add(Tool("get_recent_catches",
                 "最近 N 分鐘（最多 10080）的漁獲：每位玩家的數量與每分鐘速度、各魚種數量、最近 15 筆明細。"
                 "用來看活躍度或偵測異常（刷魚）。只包含橋接插件安裝後的資料。",
                 obj({"minutes": I, "player": S}), "read",
                 lambda minutes=60, player=None: t.get_recent_catches(minutes, player)))
    reg.add(Tool("get_player_pace",
                 "某玩家「自己平常」的釣魚速度（每分鐘幾條），由過去 7 天連續釣魚的間隔中位數算出，"
                 "已反映他的釣竿、稱號、加成。可排除某段時間（例如比賽本身，用毫秒時間戳）。判斷異常時用這個跟他自己比，不跟別人比。",
                 obj({"player": S, "exclude_from_ms": I, "exclude_to_ms": I}, ["player"]),
                 "read", lambda player, exclude_from_ms=0, exclude_to_ms=0: t.get_player_pace(player, exclude_from_ms, exclude_to_ms)))
    reg.add(Tool("get_leaderboard",
                 "排行榜。kind：level（等級）、fish（總漁獲）、daily（今日）、weekly（本週）。",
                 obj({"kind": {"type": "string", "enum": ["level", "fish", "daily", "weekly"]}, "limit": I}),
                 "read", lambda kind="daily", limit=10: t.get_leaderboard(kind, limit)))
    reg.add(Tool("get_fish_catalog",
                 "查魚種設定：ID、中文名、稀有度、長度範圍、出現時段（ANY/DAY/NIGHT）、出現在哪些釣魚區與所需等級。"
                 "可用中文名或 ID 搜尋（例如「鮪魚」可能對到多種魚），也可依稀有度或釣魚區篩選。"
                 "管理員提到魚名時，一定先用這個確認對應哪個 ID。",
                 obj({"name_query": S, "grade": S, "zone": S}), "read",
                 lambda name_query=None, grade=None, zone=None: t.get_fish_catalog(name_query, grade, zone)))
    reg.add(Tool("get_fish_summary",
                 "全服統計：每種魚被所有玩家釣過的總數與世界紀錄，從最少人釣的排起。"
                 "想知道「哪條魚少人釣、沒人釣過」時使用。",
                 obj({"limit": I, "only_never_caught": B}), "read",
                 lambda limit=15, only_never_caught=False: t.get_fish_summary(limit, only_never_caught)))
    reg.add(Tool("get_active_events",
                 "目前進行中的經驗加倍或賣價加倍活動。",
                 obj(), "read", lambda: t.get_active_events()))
    reg.add(Tool("get_contest_status",
                 "目前比賽與上一場比賽的狀態、類型、剩餘時間、排名。開新比賽前要先確認沒有比賽正在進行。",
                 obj(), "read", lambda: t.get_contest_status()))
    reg.add(Tool("get_reward_catalog",
                 "可發放的獎勵。kind：summary（總覽：藍圖清單、是否能發錢等）、titles（稱號 ID 與名稱）、"
                 "blueprints（藍圖）、rods（釣竿，可用 query 搜尋）。",
                 obj({"kind": {"type": "string", "enum": ["summary", "titles", "blueprints", "rods"]}, "query": S}),
                 "read", lambda kind="summary", query=None: t.get_reward_catalog(kind, query)))
    reg.add(Tool("check_inventory",
                 "查在線玩家背包內某物品的數量與還能放多少。item 例：diamond、blueprint:sunflower、rod:<id>。",
                 obj({"player": S, "item": S}, ["player", "item"]), "read",
                 lambda player, item: t.check_inventory(player, item)))
    reg.add(Tool("get_balance", "查玩家金錢餘額。", obj({"player": S}, ["player"]), "read",
                 lambda player: t.get_balance(player)))
    reg.add(Tool("has_title", "查玩家是否已擁有某稱號。", obj({"player": S, "title_id": S}, ["player", "title_id"]),
                 "read", lambda player, title_id: t.has_title(player, title_id)))

    reg.add(Tool("pick_random_blueprint",
                 "由程式從目前所有藍圖中隨機挑一個。管理員沒指定藍圖時必須用這個，不可自己挑。回傳 pick_id，計畫中要附上。",
                 obj(), "meta", lambda: t.pick_random_blueprint()))
    reg.add(Tool("pick_random_money",
                 "由程式隨機產生金額（預設 1000–2000）。管理員沒指定金額時必須用這個，不可自己想數字。"
                 "每個需要隨機金額的名次各呼叫一次。回傳 pick_id，計畫中要附上。",
                 obj({"min_amount": I, "max_amount": I}), "meta",
                 lambda min_amount=1000, max_amount=2000: t.pick_random_money(min_amount, max_amount)))


class McWriteTools:
    """Write tools: ONLY the Operator gets these, and only for approved plan actions."""

    def __init__(self, bridge: BridgeClient):
        self.bridge = bridge

    def _call(self, *args: str, free_text: str | None = None) -> dict:
        try:
            return self.bridge.call(*args, free_text=free_text).as_dict()
        except RconError as e:
            return {"ok": False, "error": e.code, "detail": e.detail}

    def broadcast(self, message: str) -> dict:
        return self._call("say", free_text=message)

    def start_contest(self, type: str, minutes: int, fish: str | None = None) -> dict:
        args = ["contest", "start", type, str(int(minutes))] + ([fish] if fish else [])
        return self._call(*args)

    def end_contest(self) -> dict:
        return self._call("contest", "end")

    def start_boost(self, kind: str, multiplier: float, minutes: int) -> dict:
        return self._call("boost", kind, str(multiplier), str(int(minutes)))

    def give_item(self, player: str, item: str, amount: int = 1) -> dict:
        return self._call("give", player, item, str(int(amount)))

    def give_money(self, player: str, amount: int) -> dict:
        return self._call("money", player, str(int(amount)))

    def tell(self, player: str, message: str) -> dict:
        return self._call("tell", player, free_text=message)

    def give_title(self, player: str, title_id: str) -> dict:
        return self._call("title", player, title_id)
