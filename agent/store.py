"""SQLite: tasks, step log (R10), random picks. Reward ledger / contests come in P3."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL, goal TEXT, status TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER, ts REAL, agent TEXT, kind TEXT,
    name TEXT, input TEXT, output TEXT, ok INTEGER, ms INTEGER
);
CREATE TABLE IF NOT EXISTS reward_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER, contest_id INTEGER, player TEXT, rank INTEGER,
    kind TEXT, value TEXT, amount INTEGER,
    status TEXT,              -- pending | given | deferred | held | failed
    detail TEXT, ts REAL,
    UNIQUE(task_id, contest_id, player, rank, kind, value)
);
CREATE TABLE IF NOT EXISTS runs (
    task_id INTEGER PRIMARY KEY,
    goal TEXT, plan TEXT, approved_at REAL,
    next_index INTEGER DEFAULT 0,     -- next plan action to run (resume point after a restart)
    state TEXT DEFAULT '{}',          -- contest counter / ids so far
    status TEXT,                      -- running | done | cancelled
    thread_id TEXT,                   -- Discord thread that owns this run
    heartbeat REAL                    -- last sign of life of the process running it
);
CREATE TABLE IF NOT EXISTS picks (
    id TEXT PRIMARY KEY, task_id INTEGER, kind TEXT, value TEXT, ts REAL
);
"""


class _Result:
    """Materialised query result, so no cursor is shared between threads."""

    def __init__(self, cur: sqlite3.Cursor):
        self.rows = cur.fetchall() if cur.description else []
        self.lastrowid = cur.lastrowid
        self.rowcount = cur.rowcount

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _LockedDB:
    """The Steward, scheduled runs and re-delivery run in different threads: serialise DB access."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.lock = threading.RLock()

    def execute(self, sql: str, params=()):
        with self.lock:
            return _Result(self.conn.execute(sql, params))

    def executescript(self, sql: str):
        with self.lock:
            self.conn.executescript(sql)

    def commit(self):
        with self.lock:
            self.conn.commit()


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, check_same_thread=False)
        self._migrate(conn)
        self.db = _LockedDB(conn)
        self.db.executescript(_SCHEMA)
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(runs)")]
        if "heartbeat" not in cols:
            self.db.execute("ALTER TABLE runs ADD COLUMN heartbeat REAL")
            self.db.commit()

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        # v1 ledger was unique per (task, player, rank, kind, value): two contests in one task with the same
        # blueprint for the same winner would collide. v2 adds contest_id to the key.
        row = conn.execute("SELECT sql FROM sqlite_master WHERE name='reward_ledger'").fetchone()
        if row and "UNIQUE(task_id, player" in row[0]:
            conn.executescript("""
                ALTER TABLE reward_ledger RENAME TO reward_ledger_v1;
                CREATE TABLE reward_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER, contest_id INTEGER, player TEXT, rank INTEGER,
                    kind TEXT, value TEXT, amount INTEGER, status TEXT, detail TEXT, ts REAL,
                    UNIQUE(task_id, contest_id, player, rank, kind, value));
                INSERT INTO reward_ledger SELECT * FROM reward_ledger_v1;
                DROP TABLE reward_ledger_v1;""")
            conn.commit()

    # ── scheduled / running plans (survive a bot restart) ──
    def run_save(self, task_id: int, goal: str, plan: dict, approved_at: float, thread_id: str | None) -> None:
        self.db.execute("INSERT OR REPLACE INTO runs(task_id, goal, plan, approved_at, next_index, state, status, thread_id) "
                        "VALUES (?,?,?,?,0,'{}','running',?)",
                        (task_id, goal, json.dumps(plan, ensure_ascii=False), approved_at, thread_id))
        self.db.commit()

    def run_progress(self, task_id: int, next_index: int, state: dict) -> None:
        self.db.execute("UPDATE runs SET next_index=?, state=?, heartbeat=? WHERE task_id=?",
                        (next_index, json.dumps(state, ensure_ascii=False), time.time(), task_id))
        self.db.commit()

    def run_heartbeat(self, task_id: int) -> None:
        self.db.execute("UPDATE runs SET heartbeat=? WHERE task_id=?", (time.time(), task_id))
        self.db.commit()

    def runs_orphaned(self, stale_seconds: float = 60) -> list[dict]:
        """Running plans whose process stopped (no heartbeat for a while): safe to resume, never run twice."""
        now = time.time()
        beats = dict(self.db.execute("SELECT task_id, heartbeat FROM runs WHERE status='running'").fetchall())
        return [r for r in self.runs_active() if now - (beats.get(r["task_id"]) or 0) > stale_seconds]

    def run_set_status(self, task_id: int, status: str) -> None:
        self.db.execute("UPDATE runs SET status=? WHERE task_id=?", (status, task_id))
        self.db.commit()

    def run_status(self, task_id: int) -> str | None:
        row = self.db.execute("SELECT status FROM runs WHERE task_id=?", (task_id,)).fetchone()
        return row[0] if row else None

    def runs_active(self) -> list[dict]:
        keys = ["task_id", "goal", "plan", "approved_at", "next_index", "state", "status", "thread_id"]
        out = []
        for r in self.db.execute("SELECT " + ", ".join(keys) + " FROM runs WHERE status='running' ORDER BY task_id"):
            d = dict(zip(keys, r))
            d["plan"] = json.loads(d["plan"])
            d["state"] = json.loads(d["state"] or "{}")
            out.append(d)
        return out

    def recent_contests(self, limit: int = 10, exclude_task: int | None = None) -> list[dict]:
        """Contests the agent started (oldest -> newest), then the ones already scheduled but not started yet.
        Used to avoid running the same contest type over and over."""
        rows = self.db.execute(
            "SELECT task_id, ts, input, output FROM steps WHERE agent='operator' AND name='start_contest' AND ok=1 "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for task_id, ts, inp, outp in reversed(rows):
            a = json.loads(inp or "{}")
            cid = (json.loads(outp or "{}").get("data") or {}).get("id")
            winners = [r[0] for r in self.db.execute(
                "SELECT DISTINCT player FROM reward_ledger WHERE task_id=? AND contest_id=? AND rank=1", (task_id, cid))]
            n = self.db.execute("SELECT COUNT(DISTINCT player) FROM reward_ledger WHERE task_id=? AND contest_id=?",
                                (task_id, cid)).fetchone()[0]
            out.append({"when": ts, "type": a.get("type"), "fish": a.get("fish"), "minutes": a.get("minutes"),
                        "winners": winners, "rewarded_players": n, "status": "done"})
        for c in self.scheduled_contests(exclude_task=exclude_task):
            if c["start"] > time.time():
                out.append({"when": c["start"], "type": c["type"], "fish": None, "status": "scheduled"})
        return out

    def scheduled_contests(self, exclude_task: int | None = None) -> list[dict]:
        """Contests of running plans that have not finished yet: absolute start/end (epoch seconds)."""
        out = []
        now = time.time()
        for run in self.runs_active():
            if run["task_id"] == exclude_task:
                continue
            k = 0
            for i, a in enumerate(run["plan"]["actions"]):
                if a["action"] != "start_contest":
                    continue
                k += 1
                start = run["approved_at"] + a.get("delay_minutes", 0) * 60
                end = start + int(a["args"].get("minutes", 0)) * 60
                if end > now and str(k) not in run["state"].get("skipped", {}):
                    out.append({"task_id": run["task_id"], "goal": run["goal"], "contest": k,
                                "type": a["args"].get("type"), "start": start, "end": end})
        return sorted(out, key=lambda c: c["start"])

    def new_task(self, goal: str) -> int:
        cur = self.db.execute("INSERT INTO tasks(created, goal, status) VALUES (?,?,?)", (time.time(), goal, "running"))
        self.db.commit()
        return cur.lastrowid

    def finish_task(self, task_id: int, status: str, result: dict) -> None:
        self.db.execute("UPDATE tasks SET status=?, result=? WHERE id=?",
                        (status, json.dumps(result, ensure_ascii=False), task_id))
        self.db.commit()

    def log_step(self, task_id: int, agent: str, kind: str, name: str, inp, out, ok: bool, ms: int) -> None:
        self.db.execute(
            "INSERT INTO steps(task_id, ts, agent, kind, name, input, output, ok, ms) VALUES (?,?,?,?,?,?,?,?,?)",
            (task_id, time.time(), agent, kind, name, json.dumps(inp, ensure_ascii=False),
             json.dumps(out, ensure_ascii=False)[:20000], int(ok), ms))
        self.db.commit()

    def save_pick(self, pick_id: str, task_id: int, kind: str, value: str) -> None:
        self.db.execute("INSERT INTO picks(id, task_id, kind, value, ts) VALUES (?,?,?,?,?)",
                        (pick_id, task_id, kind, value, time.time()))
        self.db.commit()

    def get_pick(self, pick_id: str):
        row = self.db.execute("SELECT task_id, kind, value FROM picks WHERE id=?", (pick_id,)).fetchone()
        return None if row is None else {"task_id": row[0], "kind": row[1], "value": row[2]}

    # ── reward ledger (idempotent: one row per task/player/rank/kind/value) ──
    def ledger_add(self, task_id: int, contest_id: int | None, player: str, rank: int,
                   kind: str, value: str, amount: int) -> int | None:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO reward_ledger(task_id, contest_id, player, rank, kind, value, amount, status, ts) "
            "VALUES (?,?,?,?,?,?,?,?,?)", (task_id, contest_id, player, rank, kind, value, amount, "pending", time.time()))
        self.db.commit()
        return cur.lastrowid if cur.rowcount else None

    def ledger_set(self, row_id: int, status: str, detail: str = "") -> None:
        self.db.execute("UPDATE reward_ledger SET status=?, detail=?, ts=? WHERE id=?", (status, detail, time.time(), row_id))
        self.db.commit()

    def ledger_of(self, task_id: int | None = None, status: str | None = None) -> list[dict]:
        q, params = "SELECT id, task_id, contest_id, player, rank, kind, value, amount, status, detail FROM reward_ledger WHERE 1=1", []
        if task_id is not None:
            q += " AND task_id=?"; params.append(task_id)
        if status is not None:
            q += " AND status=?"; params.append(status)
        keys = ["id", "task_id", "contest_id", "player", "rank", "kind", "value", "amount", "status", "detail"]
        return [dict(zip(keys, r)) for r in self.db.execute(q + " ORDER BY id", params)]

    def steps_of(self, task_id: int) -> list[dict]:
        rows = self.db.execute(
            "SELECT ts, agent, kind, name, input, output, ok, ms FROM steps WHERE task_id=? ORDER BY id", (task_id,))
        keys = ["ts", "agent", "kind", "name", "input", "output", "ok", "ms"]
        return [dict(zip(keys, r)) for r in rows]
