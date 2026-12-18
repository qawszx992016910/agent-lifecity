"""Policy: rules enforced by code, not by the LLM (spec §6.4, SOUL principle 4).

check_plan() runs before a plan is shown to the admin. Violations go back to the Steward,
which must revise the plan (bounded by max_plan_revisions).
"""
from __future__ import annotations

import re
import time

from .models import Plan

CONTEST_TYPES = {"count", "length", "rare", "first"}
MAX_CONTEST_MIN = 60
MAX_BOOST_MULT = 2.0
MAX_BOOST_MIN = 60
MAX_SAY_LEN = 120
MIN_GAP_MIN = 10          # fallback; the real numbers live in skills/contest-design.md (gap_rules)
DEFAULT_GAP_TABLE = [(60, 10), (180, 30), (360, 60), (1440, 90)]
DEFAULT_MAX_DELAY = 60    # no time given by the admin -> the agent picks 1..60 minutes after approval


def _numbers_in(text: str) -> set[int]:
    return {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", text)}


NO_REWARD = re.compile(r"不(用|要|需要)?(發|給)?獎|沒有獎|無獎|不發獎|不給獎|no reward", re.I)


def check_plan(plan: Plan, admin_text: str, get_pick, task_id: int, title_names: dict[str, str],
               existing: list[dict] | None = None, now: float | None = None,
               recent_types: list[str] | None = None) -> list[str]:
    """Return a list of human-readable violations (empty = OK)."""
    v: list[str] = []
    admin_lower = admin_text.lower()

    if not plan.actions:
        v.append("計畫沒有任何動作")

    for i, a in enumerate(plan.actions, 1):
        args = a.args or {}
        if a.action == "start_contest":
            t = str(args.get("type", ""))
            if t not in CONTEST_TYPES:
                v.append(f"動作{i}: args.type 必須是 {sorted(CONTEST_TYPES)} 其中之一（收到 {t!r}）")
            m = args.get("minutes")
            if not isinstance(m, (int, float)) or not 1 <= m <= MAX_CONTEST_MIN:
                v.append(f"動作{i}: 比賽時長要放在 args.minutes（整數 1–{MAX_CONTEST_MIN}），收到的 args 是 {args}")
            if t in {"length", "first"} and not args.get("fish"):
                v.append(f"動作{i}: {t} 比賽必須在 args.fish 指定魚種 ID")
        elif a.action == "start_boost":
            if args.get("kind") not in {"exp", "sell"}:
                v.append(f"動作{i}: args.kind 必須是 exp 或 sell")
            mult = args.get("multiplier")
            if not isinstance(mult, (int, float)) or not 1 < mult <= MAX_BOOST_MULT:
                v.append(f"動作{i}: args.multiplier 必須大於 1、不超過 {MAX_BOOST_MULT}")
            m = args.get("minutes")
            if not isinstance(m, (int, float)) or not 1 <= m <= MAX_BOOST_MIN:
                v.append(f"動作{i}: 加倍時長要放在 args.minutes（1–{MAX_BOOST_MIN}）")
        elif a.action == "broadcast":
            msg = str(args.get("message", ""))
            if not msg or len(msg) > MAX_SAY_LEN:
                v.append(f"動作{i}: 公告內容要放在 args.message（1–{MAX_SAY_LEN} 字）")

    admin_numbers = _numbers_in(admin_text)
    for r in plan.rewards:
        label = f"第{r.rank}名的{r.kind}"
        if r.kind == "title":
            # User rule: titles only when the admin named them. Agent may never choose a title.
            name = title_names.get(r.value)
            if r.source != "admin":
                v.append(f"{label}: 稱號只能由管理員指定，不可隨機或自行選擇")
            elif r.value not in title_names:
                v.append(f"{label}: 稱號 {r.value} 不存在")
            elif r.value.lower() not in admin_lower and (not name or name not in admin_text):
                v.append(f"{label}: 管理員原話中沒有提到稱號「{name or r.value}」，不能發")
        elif r.source == "random":
            pick = get_pick(r.pick_id) if r.pick_id else None
            if pick is None or pick["task_id"] != task_id:
                v.append(f"{label}: source=random 必須附上本任務 pick_random_* 回傳的 pick_id")
            elif pick["kind"] != r.kind:
                v.append(f"{label}: pick_id 的類型是 {pick['kind']}，不是 {r.kind}")
            elif pick["value"] != str(r.value):
                v.append(f"{label}: 值 {r.value} 和隨機結果 {pick['value']} 不一致")
        elif r.source == "admin":
            if r.kind == "money":
                try:
                    amount = int(float(r.value))
                except ValueError:
                    amount = -1
                if amount not in admin_numbers:
                    v.append(f"{label}: 金額 {r.value} 沒有出現在管理員原話中；沒指定金額時必須用 pick_random_money")
            if r.kind == "blueprint":
                rid = r.value.split(":", 1)[-1].lower()
                if rid not in admin_lower:
                    v.append(f"{label}: 管理員沒有指定藍圖 {r.value}；沒指定時必須用 pick_random_blueprint")

    picks_used = [r.pick_id for r in plan.rewards if r.pick_id]
    if len(picks_used) != len(set(picks_used)):
        v.append("同一個 pick_id 被用在多個獎勵上；每個隨機獎勵要各自呼叫一次 pick_random_*")
    v += _check_contests(plan, admin_text, existing or [], now)
    v += check_variety(plan, admin_text, recent_types or [])
    return v


def _is_num(x) -> bool:
    try:
        float(x)
        return True
    except (TypeError, ValueError):
        return False


# ───────────────────────── scheduling & per-contest rewards ─────────────────────────

_CN = {"零": 0, "一": 1, "兩": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "半": 0.5}


def _num(tok: str) -> float | None:
    if re.fullmatch(r"\d+(\.\d+)?", tok):
        return float(tok)
    if tok == "半":
        return 0.5
    if tok.startswith("十"):
        tok = "一" + tok
    total, cur = 0.0, 0.0
    for ch in tok:
        if ch not in _CN:
            return None
        if ch == "十":
            total += (cur or 1) * 10
            cur = 0
        else:
            cur = _CN[ch]
    return total + cur


_NUM = r"(\d+(?:\.\d+)?|[零一兩二三四五六七八九十半]+)"
_WITHIN = re.compile(_NUM + r"\s*(?:個)?\s*(小時|分鐘|分)\s*(?:內|之內|以內)")
_AFTER = re.compile(_NUM + r"\s*(?:個)?\s*(小時|分鐘|分)\s*(?:後|之後|以後)")
_CLOCK = re.compile(r"(\d{1,2})\s*[點:：]|今晚|明天|早上|中午|下午|晚上")
_NOW = re.compile(r"馬上|立刻|立即|現在開始|直接開始")


def _minutes(m: re.Match) -> float | None:
    n = _num(m.group(1))
    return None if n is None else n * (60 if m.group(2) == "小時" else 1)


def time_hints(admin_text: str) -> dict:
    """What the admin said about WHEN: an explicit start ("30分後"), a window ("4小時內"), a clock time, or now."""
    after = [x for x in (_minutes(m) for m in _AFTER.finditer(admin_text)) if x is not None]
    within = [x for x in (_minutes(m) for m in _WITHIN.finditer(admin_text)) if x is not None]
    return {"after": after, "within": max(within) if within else None,
            "clock": bool(_CLOCK.search(admin_text)), "now": bool(_NOW.search(admin_text))}


def gap_rules() -> tuple[list[tuple[int, int]], int]:
    """Read the spacing table from the contest-design skill each time (admin can tune it without code)."""
    from .config import SETTINGS
    table, min_gap = [], MIN_GAP_MIN
    try:
        text = (SETTINGS.skills_dir / "contest-design.md").read_text(encoding="utf-8")
        block = re.search(r"```gap_rules\n(.*?)```", text, re.S)
        for line in (block.group(1).splitlines() if block else []):
            m = re.match(r"\s*(\d+)\s*:\s*(\d+)", line)
            if m:
                table.append((int(m.group(1)), int(m.group(2))))
            m = re.match(r"\s*min_gap\s*:\s*(\d+)", line)
            if m:
                min_gap = int(m.group(1))
    except OSError:
        pass
    return sorted(table) or DEFAULT_GAP_TABLE, min_gap


TYPE_WORDS = {
    "count": r"比誰釣得多|釣最多|數量",
    "length": r"最長|長度|比長",
    "rare": r"稀有",
    "first": r"最快|先釣到|第一個釣到|誰先",
}


def type_rules() -> dict:
    """Read the repetition limit from the contest-design skill (type_rules block)."""
    from .config import SETTINGS
    rules = {"max_same_in_row": 3}
    try:
        text = (SETTINGS.skills_dir / "contest-design.md").read_text(encoding="utf-8")
        block = re.search(r"```type_rules\n(.*?)```", text, re.S)
        for line in (block.group(1).splitlines() if block else []):
            m = re.match(r"\s*(\w+)\s*:\s*(\d+)", line)
            if m and m.group(1) in rules:
                rules[m.group(1)] = int(m.group(2))
    except OSError:
        pass
    return rules


def admin_types(admin_text: str) -> set[str]:
    """Contest types the admin asked for by name (those are exempt from the repetition rules)."""
    return {t for t, pat in TYPE_WORDS.items() if re.search(pat, admin_text)}


def check_variety(plan: Plan, admin_text: str, recent_types: list[str]) -> list[str]:
    v: list[str] = []
    types = [str(a.args.get("type")) for a in plan.actions if a.action == "start_contest"]
    if not types:
        return v
    asked = admin_types(admin_text)
    limit = type_rules()["max_same_in_row"]
    if len(types) >= 2 and len(set(types)) == 1 and types[0] not in asked:
        v.append(f"同一個任務的 {len(types)} 場比賽類型全是 {types[0]}；管理員沒有指定類型時要有變化")
    seq = list(recent_types) + types
    run = 1
    for i in range(1, len(seq)):
        run = run + 1 if seq[i] == seq[i - 1] else 1
        if run > limit and i >= len(recent_types) and seq[i] not in asked:
            k = i - len(recent_types) + 1
            v.append(f"第 {k} 場會變成連續第 {run} 場 {seq[i]}（上限 {limit} 場，見 get_recent_contests）。"
                     f"請換一種類型，並在 reasoning 說明怎麼選的")
            break
    return v


def required_gap(window: float | None, n: int, contest_minutes: int) -> tuple[int, int, int]:
    """(required gap, table gap, min gap) for n contests inside a window of `window` minutes."""
    table, min_gap = gap_rules()
    w = window or table[0][0]
    want = next((g for limit, g in table if w <= limit), table[-1][1])
    if n <= 1:
        return want, want, min_gap
    fit = (w - contest_minutes) / (n - 1)   # spread the free time evenly if the table gap does not fit
    return int(max(min_gap, min(want, fit))), want, min_gap


def _check_contests(plan: Plan, admin_text: str, existing: list[dict], now: float | None) -> list[str]:
    v: list[str] = []
    acts = plan.actions
    delays = [a.delay_minutes for a in acts]
    if delays != sorted(delays):
        v.append("動作要依時間先後排列（delay_minutes 由小到大）")

    starts = [(i, a) for i, a in enumerate(acts) if a.action == "start_contest"]
    if not starts:
        return v
    gives = [i for i, a in enumerate(acts) if a.action == "give_rewards"]
    n = len(starts)
    hints = time_hints(admin_text)

    # 1. when: admin's words decide; otherwise the agent picks 1..60 minutes from approval
    first = starts[0][1].delay_minutes
    explicit = hints["after"] or hints["within"] or hints["clock"]
    if not explicit:
        lo = 0 if hints["now"] else 1
        if not lo <= first <= DEFAULT_MAX_DELAY:
            v.append(f"管理員沒有指定時間：第一場比賽要排在核准後 {lo}–{DEFAULT_MAX_DELAY} 分鐘內開始"
                     f"（目前 {first} 分鐘），讓收到公告的玩家有時間上線")
    if hints["after"] and n == 1 and not hints["within"]:
        want = hints["after"][0]
        if abs(first - want) > 1:
            v.append(f"管理員說 {want:g} 分鐘後開始，start_contest 的 delay_minutes 要是 {want:g}（目前 {first}）")
    if hints["within"]:
        last_i, last = starts[-1]
        end = last.delay_minutes + int(last.args.get("minutes", 0))
        if end > hints["within"]:
            v.append(f"管理員要在 {hints['within']:g} 分鐘內辦完，但最後一場在第 {end} 分鐘才結束")

    # 2. spacing between this plan's contests, and against contests already scheduled by other tasks
    windows = [(a.delay_minutes, a.delay_minutes + int(a.args.get("minutes", 0) or 0)) for _, a in starts]
    total = sum(e - s for s, e in windows)
    need, want, min_gap = required_gap(hints["within"], n, total)
    if n > 1 and hints["within"] and total + (n - 1) * min_gap > hints["within"]:
        v.append(f"{hints['within']:g} 分鐘內放不下 {n} 場（比賽共 {total} 分鐘＋間隔至少 {min_gap} 分鐘）："
                 "不要硬塞，用 ask_admin 問管理員要減少場次、縮短比賽，還是拉長時段")
    else:
        for k in range(1, n):
            gap = windows[k][0] - windows[k - 1][1]
            if gap < need:
                why = f"時段 {format(hints['within'], 'g') + ' 分鐘' if hints['within'] else '未指定（視為 1 小時內）'}依 gap_rules 要隔 {want} 分鐘" + \
                      (f"，場次多放不下所以平均分配為 {need} 分鐘" if need < want else "")
                v.append(f"第 {k} 場結束到第 {k + 1} 場開始只隔 {gap} 分鐘，至少要 {need} 分鐘（{why}）")
    t0 = now if now is not None else time.time()
    for ex in existing:
        es, ee = (ex["start"] - t0) / 60, (ex["end"] - t0) / 60
        for k, (s, e) in enumerate(windows, 1):
            if not (s >= ee + min_gap or e + min_gap <= es):
                v.append(f"第 {k} 場（第 {s}–{e} 分鐘）和已排好的比賽（約 {max(es, 0):.0f}–{ee:.0f} 分鐘後）"
                         f"重疊或間隔不到 {min_gap} 分鐘；用 get_schedule 查已排的比賽再調整時間")

    # 3. rewards: every contest gets its own give_rewards and its own ranks 1-3 (user rule)
    if NO_REWARD.search(admin_text):
        return v
    if len(gives) != n:
        v.append(f"有 {n} 場比賽，就要有 {n} 個 give_rewards（目前 {len(gives)} 個），每場比賽後各一個")
    else:
        for k in range(n):
            nxt = starts[k + 1][0] if k + 1 < n else len(acts)
            if not starts[k][0] < gives[k] < nxt:
                v.append(f"第 {k + 1} 場的 give_rewards 要放在該場 start_contest 之後、下一場開始之前")
    for k in range(1, n + 1):
        rs = [r for r in plan.rewards if r.contest == k]
        ranks = {r.rank for r in rs}
        if not {1, 2, 3} <= ranks:
            v.append(f"第 {k} 場比賽要有第 1、2、3 名的獎勵（contest={k}，目前只有 {sorted(ranks) or '無'}）。"
                     "請 load_skill reward-rules：冠軍＝隨機藍圖＋隨機金額，亞軍、季軍＝隨機金額，"
                     "每場都要各自呼叫 pick_random_* 產生")
        elif not any(r.rank == 1 and r.kind == "blueprint" for r in rs) and "藍圖" not in admin_text:
            v.append(f"第 {k} 場預設冠軍要有一張隨機藍圖（pick_random_blueprint）")
        money = sorted((r.rank, float(r.value)) for r in rs if r.kind == "money" and r.source == "random" and _is_num(r.value))
        for (r1, m1), (r2, m2) in zip(money, money[1:]):
            if r1 < r2 and m1 <= m2:
                v.append(f"第 {k} 場隨機金額要依名次由高到低：第 {r1} 名 {m1:g} 元不多於第 {r2} 名 {m2:g} 元。"
                         "把抽到的金額（連同 pick_id）重新分配，大的給前面的名次；金額相同就再抽一次")
                break
    extra = {r.contest for r in plan.rewards} - set(range(1, n + 1))
    if extra:
        v.append(f"獎勵的 contest 編號 {sorted(extra)} 沒有對應的比賽（本計畫只有 {n} 場）")
    return v
