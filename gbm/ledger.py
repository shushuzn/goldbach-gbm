"""SQLite 台账：每次探测/收录/构建/提交都留一行，便于事后复盘与出报告。"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL    NOT NULL,
    kind      TEXT    NOT NULL,
    ref       TEXT    NOT NULL DEFAULT '',
    status    TEXT    NOT NULL DEFAULT '',
    wall_s    REAL    NOT NULL DEFAULT 0,
    peak_mb   REAL    NOT NULL DEFAULT 0,
    cpu_pct   REAL    NOT NULL DEFAULT 0,
    payload   TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
CREATE TABLE IF NOT EXISTS leases (
    gap_id     TEXT PRIMARY KEY,
    branch     TEXT NOT NULL DEFAULT '',
    claimed_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    status     TEXT NOT NULL DEFAULT 'active'
);
"""


class Ledger:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else config.LEDGER_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        return conn

    def record(
        self,
        kind: str,
        ref: str = "",
        status: str = "",
        wall_s: float = 0.0,
        peak_mb: float = 0.0,
        cpu_pct: float = 0.0,
        payload: str = "",
    ) -> int:
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "INSERT INTO events(ts, kind, ref, status, wall_s, peak_mb, cpu_pct, payload)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (time.time(), kind, ref, status, wall_s, peak_mb, cpu_pct, payload),
            )
            conn.commit()
            return int(cur.lastrowid)

    def events(self, kind: str | None = None, limit: int = 100) -> list[dict]:
        query = "SELECT * FROM events"
        args: tuple = ()
        if kind:
            query += " WHERE kind = ?"
            args = (kind,)
        query += " ORDER BY id DESC LIMIT ?"
        args += (limit,)
        with closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute(query, args)]

    # 租约
    def put_lease(self, gap_id: str, branch: str, claimed_at: float, expires_at: float) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO leases(gap_id, branch, claimed_at, expires_at, status)"
                " VALUES (?,?,?,?, 'active')"
                " ON CONFLICT(gap_id) DO UPDATE SET branch=excluded.branch,"
                " claimed_at=excluded.claimed_at, expires_at=excluded.expires_at, status='active'",
                (gap_id, branch, claimed_at, expires_at),
            )
            conn.commit()

    def close_lease(self, gap_id: str, status: str = "done") -> None:
        with closing(self._connect()) as conn:
            conn.execute("UPDATE leases SET status=? WHERE gap_id=?", (status, gap_id))
            conn.commit()

    def active_leases(self) -> list[dict]:
        with closing(self._connect()) as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM leases WHERE status='active' ORDER BY expires_at"
                )
            ]

    def summary(self) -> dict:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) n, COALESCE(SUM(wall_s),0) w, COALESCE(MAX(peak_mb),0) p FROM events"
            ).fetchone()
            builds = conn.execute(
                "SELECT status, COUNT(*) c FROM events WHERE kind='build' GROUP BY status"
            ).fetchall()
        return {
            "events": row["n"],
            "total_wall_s": round(row["w"], 1),
            "peak_mb": round(row["p"], 1),
            "builds": {r["status"]: r["c"] for r in builds},
        }
