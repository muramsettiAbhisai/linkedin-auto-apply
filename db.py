"""SQLite persistence layer for the LinkedIn automation project.

Stores runs (one per automation session) and the individual job
applications produced by each run. The Streamlit dashboard reads from
here, and the agent runner writes to it as it works.
"""

import sqlite3
import json
from datetime import datetime
from pathlib import Path
from contextlib import contextmanager

DB_PATH = Path(__file__).parent / "applications.db"


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    keywords     TEXT NOT NULL,
    location     TEXT,
    target_count INTEGER NOT NULL,
    applied_count INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'running',   -- running | done | error
    email_sent   INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    log          TEXT NOT NULL DEFAULT '[]'         -- JSON list of log lines
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     INTEGER NOT NULL REFERENCES runs(id),
    title      TEXT,
    company    TEXT,
    location   TEXT,
    url        TEXT,
    status     TEXT NOT NULL DEFAULT 'applied',     -- applied | failed | skipped
    notes      TEXT,
    applied_at TEXT NOT NULL
);
"""


@contextmanager
def _conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with _conn() as c:
        c.executescript(SCHEMA)


def _now():
    return datetime.now().isoformat(timespec="seconds")


# ---------- runs ----------

def create_run(keywords: str, location: str, target_count: int) -> int:
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO runs (started_at, keywords, location, target_count) "
            "VALUES (?, ?, ?, ?)",
            (_now(), keywords, location, target_count),
        )
        return cur.lastrowid


def append_log(run_id: int, line: str):
    stamped = f"[{datetime.now().strftime('%H:%M:%S')}] {line}"
    with _conn() as c:
        row = c.execute("SELECT log FROM runs WHERE id=?", (run_id,)).fetchone()
        log = json.loads(row["log"]) if row else []
        log.append(stamped)
        c.execute("UPDATE runs SET log=? WHERE id=?", (json.dumps(log), run_id))


def set_run_status(run_id: int, status: str, error: str | None = None):
    with _conn() as c:
        c.execute(
            "UPDATE runs SET status=?, error=?, finished_at=? WHERE id=?",
            (status, error, _now() if status in ("done", "error") else None, run_id),
        )


def set_email_sent(run_id: int, sent: bool = True):
    with _conn() as c:
        c.execute("UPDATE runs SET email_sent=? WHERE id=?", (1 if sent else 0, run_id))


def get_run(run_id: int) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None


def latest_run() -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None


def all_runs() -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM runs ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


# ---------- applications ----------

def add_application(run_id: int, title, company, location, url,
                    status="applied", notes=None) -> int:
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO applications "
            "(run_id, title, company, location, url, status, notes, applied_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, title, company, location, url, status, notes, _now()),
        )
        # keep the run's applied_count in sync (only count successful applies)
        if status == "applied":
            c.execute(
                "UPDATE runs SET applied_count = applied_count + 1 WHERE id=?",
                (run_id,),
            )
        return cur.lastrowid


def applications_for_run(run_id: int) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM applications WHERE run_id=? ORDER BY id DESC", (run_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def applied_today_count() -> int:
    """How many successful applications were submitted today (safety cap)."""
    today = datetime.now().date().isoformat()
    with _conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM applications "
            "WHERE status='applied' AND applied_at LIKE ?",
            (today + "%",),
        ).fetchone()
        return row["n"]


def applied_identifiers(limit: int = 40) -> list[str]:
    """Companies already applied to (one application per company, ever) —
    injected into the prompt as the skip-list."""
    with _conn() as c:
        rows = c.execute(
            "SELECT DISTINCT company FROM applications WHERE status='applied' "
            "AND company IS NOT NULL ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [r["company"] for r in rows if r["company"]]


def has_applied(title: str, company: str) -> bool:
    """Deterministic dedupe: ONE application per company, ever. If any role
    at this company was already applied to, the answer is True."""
    comp = (company or "").strip().lower()
    if not comp:
        return False
    with _conn() as c:
        rows = c.execute(
            "SELECT DISTINCT company FROM applications WHERE status='applied'"
        ).fetchall()
    return any((r["company"] or "").strip().lower() == comp for r in rows)


def applications_today() -> list[dict]:
    """All applications recorded today, newest first (for the email digest)."""
    today = datetime.now().date().isoformat()
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM applications WHERE applied_at LIKE ? ORDER BY id DESC",
            (today + "%",),
        ).fetchall()
        return [dict(r) for r in rows]


def stats() -> dict:
    """All-time totals for the email digest."""
    with _conn() as c:
        applied = c.execute(
            "SELECT COUNT(*) AS n FROM applications WHERE status='applied'"
        ).fetchone()["n"]
        touched = c.execute("SELECT COUNT(*) AS n FROM applications").fetchone()["n"]
        runs = c.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"]
        return {"applied": applied, "touched": touched, "runs": runs}


def all_applications() -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT a.*, r.keywords AS run_keywords "
            "FROM applications a JOIN runs r ON a.run_id = r.id "
            "ORDER BY a.id DESC"
        ).fetchall()
        return [dict(r) for r in rows]


if __name__ == "__main__":
    init_db()
    print(f"Initialized DB at {DB_PATH}")
