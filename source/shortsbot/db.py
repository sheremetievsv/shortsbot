"""SQLite-очередь: задачи (jobs), готовые клипы (clips), публикации по платформам (posts)."""
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

from .config import resolve

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, created_at REAL, updated_at REAL,
  status TEXT,               -- queued | processing | done | failed
  mode TEXT, input TEXT, overrides TEXT, meta TEXT, webhook_url TEXT,
  priority INTEGER DEFAULT 0, error TEXT, clips_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS clips (
  id TEXT PRIMARY KEY, job_id TEXT, idx INTEGER, created_at REAL,
  status TEXT,               -- ready | published | deleted
  path TEXT, rel_path TEXT, duration REAL, source_start REAL, source_duration REAL,
  params TEXT, meta TEXT
);
CREATE TABLE IF NOT EXISTS posts (
  clip_id TEXT, platform TEXT, status TEXT,   -- claimed | published | failed
  attempts INTEGER DEFAULT 0, url TEXT, error TEXT, updated_at REAL,
  PRIMARY KEY (clip_id, platform)
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status, priority, created_at);
CREATE INDEX IF NOT EXISTS ix_clips_job ON clips(job_id);
"""


class DB:
    def __init__(self, cfg):
        self.path = resolve(cfg["paths"]["db"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)
            for col in ("progress REAL DEFAULT 0", "progress_text TEXT"):
                try:
                    c.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
                except sqlite3.OperationalError:
                    pass  # колонка уже есть

    @contextmanager
    def conn(self):
        c = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        try:
            yield c
        finally:
            c.close()

    # ---------- jobs
    def create_job(self, mode, input_path, overrides=None, meta=None, webhook_url="", priority=0,
                   status="queued"):
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        now = time.time()
        with self.conn() as c:
            c.execute("INSERT INTO jobs(id,created_at,updated_at,status,mode,input,overrides,meta,"
                      "webhook_url,priority) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (jid, now, now, status, mode, str(input_path), json.dumps(overrides or {}),
                       json.dumps(meta or {}, ensure_ascii=False), webhook_url or "", int(priority)))
        return jid

    def claim_next_job(self):
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT id FROM jobs WHERE status='queued' "
                            "ORDER BY priority DESC, created_at LIMIT 1").fetchone()
            if not row:
                c.execute("COMMIT")
                return None
            c.execute("UPDATE jobs SET status='processing', updated_at=? WHERE id=?",
                      (time.time(), row["id"]))
            c.execute("COMMIT")
        return self.get_job(row["id"])

    def finish_job(self, jid, status, error=None, clips_count=0):
        with self.conn() as c:
            c.execute("UPDATE jobs SET status=?, error=?, clips_count=?, updated_at=? WHERE id=?",
                      (status, error, clips_count, time.time(), jid))

    def set_progress(self, jid, pct, text=""):
        with self.conn() as c:
            c.execute("UPDATE jobs SET progress=?, progress_text=?, updated_at=? WHERE id=?",
                      (round(pct, 1), text, time.time(), jid))

    def cancel_job(self, jid):
        with self.conn() as c:
            c.execute("UPDATE jobs SET status='canceled', updated_at=? WHERE id=? AND status='queued'",
                      (time.time(), jid))

    def requeue_stuck(self):
        with self.conn() as c:
            c.execute("UPDATE jobs SET status='queued' WHERE status='processing'")

    def retry_job(self, jid):
        with self.conn() as c:
            c.execute("UPDATE jobs SET status='queued', error=NULL, updated_at=? WHERE id=? "
                      "AND status IN ('failed','done')", (time.time(), jid))

    def input_known(self, input_path):
        with self.conn() as c:
            return c.execute("SELECT 1 FROM jobs WHERE input=? AND status IN "
                             "('queued','processing')", (str(input_path),)).fetchone() is not None

    def get_job(self, jid, with_clips=False):
        with self.conn() as c:
            row = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row:
            return None
        job = _row(row, ("overrides", "meta"))
        if with_clips:
            job["clips"] = self.list_clips(job_id=jid)
        return job

    def list_jobs(self, status=None, limit=50):
        q, args = "SELECT * FROM jobs", []
        if status:
            q += " WHERE status=?"
            args.append(status)
        q += " ORDER BY created_at DESC LIMIT ?"
        args.append(int(limit))
        with self.conn() as c:
            return [_row(r, ("overrides", "meta")) for r in c.execute(q, args)]

    # ---------- clips
    def add_clip(self, clip):
        with self.conn() as c:
            c.execute("INSERT INTO clips(id,job_id,idx,created_at,status,path,rel_path,duration,"
                      "source_start,source_duration,params,meta) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (clip["id"], clip["job_id"], clip["idx"], time.time(), "ready", clip["path"],
                       clip["rel_path"], clip["duration"], clip["source_start"],
                       clip["source_duration"], json.dumps(clip["params"]),
                       json.dumps(clip.get("meta") or {}, ensure_ascii=False)))

    def get_clip(self, cid):
        with self.conn() as c:
            row = c.execute("SELECT * FROM clips WHERE id=?", (cid,)).fetchone()
            if not row:
                return None
            clip = _row(row, ("params", "meta"))
            clip["posts"] = {r["platform"]: dict(r) for r in
                             c.execute("SELECT * FROM posts WHERE clip_id=?", (cid,))}
        return clip

    def list_clips(self, job_id=None, status=None, platform=None, limit=100, newest_first=False):
        q, args, where = "SELECT * FROM clips", [], []
        if job_id:
            where.append("job_id=?"); args.append(job_id)
        if status:
            where.append("status=?"); args.append(status)
        if platform:  # ещё не опубликованы на этой платформе
            where.append("id NOT IN (SELECT clip_id FROM posts WHERE platform=? AND status='published')")
            args.append(platform)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += (" ORDER BY created_at DESC, idx LIMIT ?" if newest_first
              else " ORDER BY created_at, idx LIMIT ?")
        args.append(int(limit))
        with self.conn() as c:
            clips = [_row(r, ("params", "meta")) for r in c.execute(q, args)]
            for cl in clips:
                cl["posts"] = {r["platform"]: dict(r) for r in
                               c.execute("SELECT * FROM posts WHERE clip_id=?", (cl["id"],))}
        return clips

    def claim_clip(self, platform, claim_timeout_min=60, max_attempts=3):
        """Взять следующий клип для публикации на platform (атомарно)."""
        now = time.time()
        stale = now - claim_timeout_min * 60
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT c.id FROM clips c LEFT JOIN posts p ON p.clip_id=c.id AND p.platform=? "
                "WHERE c.status='ready' AND (p.clip_id IS NULL "
                " OR (p.status='failed' AND p.attempts<?) "
                " OR (p.status='claimed' AND p.updated_at<?)) "
                "ORDER BY c.created_at, c.idx LIMIT 1", (platform, max_attempts, stale)).fetchone()
            if not row:
                c.execute("COMMIT")
                return None
            c.execute("INSERT INTO posts(clip_id,platform,status,attempts,updated_at) "
                      "VALUES(?,?,'claimed',1,?) ON CONFLICT(clip_id,platform) DO UPDATE SET "
                      "status='claimed', attempts=attempts+1, updated_at=excluded.updated_at",
                      (row["id"], platform, now))
            c.execute("COMMIT")
        return self.get_clip(row["id"])

    def mark_post(self, cid, platform, status, url=None, error=None):
        with self.conn() as c:
            c.execute("INSERT INTO posts(clip_id,platform,status,attempts,url,error,updated_at) "
                      "VALUES(?,?,?,1,?,?,?) ON CONFLICT(clip_id,platform) DO UPDATE SET "
                      "status=excluded.status, url=COALESCE(excluded.url,url), "
                      "error=excluded.error, updated_at=excluded.updated_at",
                      (cid, platform, status, url, error, time.time()))

    def set_clip_status(self, cid, status):
        with self.conn() as c:
            c.execute("UPDATE clips SET status=? WHERE id=?", (status, cid))

    def published_platforms(self, cid):
        with self.conn() as c:
            return {r["platform"] for r in c.execute(
                "SELECT platform FROM posts WHERE clip_id=? AND status='published'", (cid,))}

    def clips_by_ids(self, ids):
        out = []
        for cid in ids or []:
            c = self.get_clip(str(cid))
            if c:
                out.append(c)
        return out

    def clips_older_than(self, ts, statuses):
        marks = ",".join("?" * len(statuses))
        with self.conn() as c:
            return [_row(r, ("params", "meta")) for r in c.execute(
                f"SELECT * FROM clips WHERE created_at<? AND status IN ({marks})", (ts, *statuses))]

    def clip_counts(self):
        with self.conn() as c:
            return {r["status"]: r["n"] for r in c.execute(
                "SELECT status, COUNT(*) n FROM clips GROUP BY status")}

    def job_counts(self):
        with self.conn() as c:
            return {r["status"]: r["n"] for r in c.execute(
                "SELECT status, COUNT(*) n FROM jobs GROUP BY status")}

    def delete_jobs(self, ids=None, older_than=None, statuses=("done", "failed", "canceled")):
        """Удалить записи задач (историю). Клипы этих задач со статусом deleted тоже уходят из БД."""
        marks = ",".join("?" * len(statuses))
        q, args = f"SELECT id FROM jobs WHERE status IN ({marks})", list(statuses)
        if ids is not None:
            q += f" AND id IN ({','.join('?' * len(ids)) or 'NULL'})"
            args += list(ids)
        if older_than is not None:
            q += " AND updated_at<?"
            args.append(older_than)
        with self.conn() as c:
            removed = []
            for jid in [r["id"] for r in c.execute(q, args)]:
                c.execute("DELETE FROM posts WHERE clip_id IN "
                          "(SELECT id FROM clips WHERE job_id=? AND status='deleted')", (jid,))
                c.execute("DELETE FROM clips WHERE job_id=? AND status='deleted'", (jid,))
                if not c.execute("SELECT 1 FROM clips WHERE job_id=?", (jid,)).fetchone():
                    c.execute("DELETE FROM jobs WHERE id=?", (jid,))
                    removed.append(jid)
        return removed

    # ---------- kv
    def next_counter(self, key):
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
            n = int(row["v"]) if row else 0
            c.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (key, str(n + 1)))
            c.execute("COMMIT")
        return n


def _row(row, json_cols):
    d = dict(row)
    for k in json_cols:
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except ValueError:
                pass
    return d
