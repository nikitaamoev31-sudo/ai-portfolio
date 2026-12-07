from __future__ import annotations

import csv
import hashlib
import os
import threading
import re
import sqlite3
import time
from pathlib import Path

DATA = Path(__file__).parent / "data"
DATA.mkdir(exist_ok=True)
DB_PATH = DATA / "jobs.db"
DRY_DB_PATH = DATA / "dry_run.db"
CSV_PATH = DATA / "tracker.csv"

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE,
    dedup_key TEXT,
    source TEXT,
    title TEXT,
    company TEXT,
    salary TEXT,
    published TEXT,
    found_at REAL,
    score INTEGER,
    reason TEXT,
    red_flags TEXT,
    letter TEXT,
    status TEXT DEFAULT 'new'   -- filtered / low / rejected / sent / applied / skipped / error
);
CREATE INDEX IF NOT EXISTS idx_dedup ON jobs(dedup_key);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


_schema_done: set = set()
_csv_lock = threading.Lock()


def connect(dry: bool = False):
    con = sqlite3.connect(DRY_DB_PATH if dry else DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    path = str(DRY_DB_PATH if dry else DB_PATH)
    if path in _schema_done:
        return con
    con.executescript(SCHEMA)
    _schema_done.add(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    for col, typ in (("applied_at", "REAL"), ("replied_at", "REAL"), ("reply_kind", "TEXT"), ("reminded", "INTEGER")):
        if col not in cols:                      # upgrade older databases in place
            con.execute(f"ALTER TABLE jobs ADD COLUMN {col} {typ}")
    con.commit()
    return con


def norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r"[^a-zа-яё0-9]+", " ", s)
    return " ".join(s.split())


def dedup_key(job: dict) -> str:
    """Same vacancy posted in several places -> same key.
    With a company: company|title. Telegram posts have no company field -> hash of the whole post text."""
    company, title = norm(job.get("company", "")), norm(job.get("title", ""))
    if company and title:
        return f"{company}|{title}"
    body = norm(job.get("text", "")) or title   # whole post: template intros must not merge different jobs
    return "txt|" + hashlib.sha1(body.encode()).hexdigest()[:16]


def is_known(con, url: str, key: str) -> bool:
    return con.execute("SELECT 1 FROM jobs WHERE url=? OR dedup_key=?", (url, key)).fetchone() is not None


def add_job(con, job: dict, status: str = "new", reason: str = "") -> int:
    cur = con.execute(
        "INSERT OR IGNORE INTO jobs(url,dedup_key,source,title,company,salary,published,found_at,status,reason)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (job["url"], dedup_key(job), job["source"], job["title"], job.get("company", ""),
         job.get("salary", ""), job.get("published", ""), time.time(), status, reason))
    con.commit()
    return cur.lastrowid if cur.rowcount else 0


def update(con, job_id: int, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    con.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))
    con.commit()


def get(con, job_id: int):
    return con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()


def kv_get(con, k, default=None):
    r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def kv_set(con, k, v):
    con.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (k, str(v)))
    con.commit()


def stats(con) -> dict:
    rows = con.execute("SELECT status, COUNT(*) c FROM jobs GROUP BY status ORDER BY c DESC").fetchall()
    return {r["status"]: r["c"] for r in rows}


def export_csv(con) -> Path:
    rows = con.execute(
        "SELECT datetime(found_at,'unixepoch','localtime') found, source, company, title, salary,"
        " score, status, reply_kind, url, reason FROM jobs WHERE status IN ('sent','applied','skipped','interview','test','replied','offer','rejected_by_employer')"
        " ORDER BY found_at DESC").fetchall()
    with _csv_lock:
        tmp = CSV_PATH.with_suffix(".tmp")
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["found", "source", "company", "title", "salary", "score", "status", "reply", "url", "reason"])
            for r in rows:
                w.writerow(list(r))
        os.replace(tmp, CSV_PATH)
    return CSV_PATH
