"""Durable orchestration, not an energy model. Uses the passive original store."""

import hashlib
import json
import uuid
from datetime import timedelta

from .energy_data import canonical
from .passive_store import Store
from .plan_actual import stamp


class Queue:
    def __init__(self, root):
        self.store = Store(root)
        self.db = self.store.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs (
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, request_sha TEXT NOT NULL,
          created TEXT NOT NULL, start TEXT NOT NULL, status TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0, due TEXT NOT NULL,
          lease TEXT, owner TEXT, response_sha TEXT, completed TEXT, error TEXT)""")
        self.db.commit()
        self.db.execute("CREATE TABLE IF NOT EXISTS job_events (id INTEGER PRIMARY KEY, job_id TEXT, body BLOB)")
        self.db.commit()

    def enqueue(self, kind, request, now):
        digest = self.store.object(request)
        ident = hashlib.sha256(canonical([kind, digest])).hexdigest()
        with self.db:
            self.db.execute("""INSERT OR IGNORE INTO jobs
              (id,kind,request_sha,created,start,status,due) VALUES (?,?,?,?,?,'pending',?)""",
                            (ident, kind, digest, now.isoformat(), request["start_utc"], now.isoformat()))
        return ident

    def get(self, ident):
        self.db.row_factory = __import__("sqlite3").Row
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()
        return dict(row) if row else None

    def claim(self, now, lease_seconds=240):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute("""SELECT id FROM jobs WHERE
              (status IN ('pending','retry') AND due<=?) OR
              (status='running' AND lease<?) ORDER BY created,id LIMIT 1""",
                                  (now.isoformat(), now.isoformat())).fetchone()
            if row is None:
                self.db.commit()
                return None
            owner = uuid.uuid4().hex
            self.db.execute("""UPDATE jobs SET status='running', attempts=attempts+1,
              lease=?,owner=? WHERE id=?""",
                            ((now+timedelta(seconds=lease_seconds)).isoformat(), owner, row[0]))
            self.db.execute("INSERT INTO job_events(job_id,body) VALUES (?,?)", (row[0], canonical({
                "event":"claim", "owner":owner, "at_utc":now.isoformat(),
                "lease_until":(now+timedelta(seconds=lease_seconds)).isoformat()})))
            self.db.commit()
            return self.get(row[0])
        except BaseException:
            self.db.rollback()
            raise

    def finish(self, job, now, response=None, diagnostic=None):
        digest = self.store.object(response) if response is not None else None
        accepted = response is not None and (job['kind']!='optimize' or response.get('native_replay_verified') is True)
        diagnostic_sha = self.store.object(diagnostic) if diagnostic is not None else None
        delay = min(3600, 30 * 2**min(job["attempts"], 7))
        with self.db:
            changed = self.db.execute("""UPDATE jobs SET status=?,response_sha=?,completed=?,
              due=?,error=?,lease=NULL WHERE id=? AND owner=? AND status='running'""",
                ("succeeded" if accepted else "retry", digest,
                 now.isoformat() if accepted else None,
                 (now+timedelta(seconds=delay)).isoformat(),
                 None if accepted else "isolated_native_job_failed",
                 job["id"], job["owner"])).rowcount
            self.db.execute("INSERT INTO job_events(job_id,body) VALUES (?,?)", (job["id"], canonical({
                "event":"completed" if changed and accepted else "retry_or_superseded",
                "owner":job["owner"], "at_utc":now.isoformat(), "response_sha256":digest,
                "diagnostic_sha256":diagnostic_sha})))
        return bool(changed)

    def request(self, job):
        return json.loads(self.store.read_object(job["request_sha"]))

    def expire(self, job, now):
        with self.db:
            self.db.execute("UPDATE jobs SET status='expired',lease=NULL,error='decision_deadline_passed' WHERE id=? AND owner=? AND status='running'",
                            (job['id'], job['owner']))
            self.db.execute("INSERT INTO job_events(job_id,body) VALUES (?,?)", (job['id'], canonical({
                "event":"expired", "at_utc":now.isoformat(), "owner":job['owner']})))

    def response(self, job):
        return json.loads(self.store.read_object(job["response_sha"]))

    def plans(self, start):
        self.db.row_factory = __import__("sqlite3").Row
        rows = self.db.execute("""SELECT * FROM jobs WHERE kind='optimize' AND status='succeeded'
          AND start<=? AND completed<=? ORDER BY start DESC,completed DESC,id""",
                               (start.isoformat(), start.isoformat()))
        for row in rows:
            job = dict(row)
            request = self.request(job)
            index = int((start-stamp(request["start_utc"])).total_seconds()/900)
            if 0 <= index < request["data"]["control_slots"]:
                yield job, request, self.response(job), index


class State:
    def __init__(self, root):
        self.store = Store(root)
        self.db = self.store.db
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS settings_shadow (key TEXT PRIMARY KEY, value BLOB NOT NULL);
          CREATE TABLE IF NOT EXISTS facts (start TEXT PRIMARY KEY, sha TEXT NOT NULL, body BLOB NOT NULL);
          CREATE TABLE IF NOT EXISTS revisions (start TEXT, sha TEXT, body BLOB, PRIMARY KEY(start,sha));
          CREATE TABLE IF NOT EXISTS ledger (start TEXT PRIMARY KEY, body BLOB NOT NULL);
          CREATE TABLE IF NOT EXISTS forecasts (observed TEXT PRIMARY KEY, sha TEXT NOT NULL);
        """)
        self.db.commit()

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM settings_shadow WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings_shadow VALUES (?,?)", (key, canonical(value)))

    def initialize(self, start, soc, model, quality):
        if self.get("virtual") is not None:
            return False
        with self.db:
            self.set("virtual", {"cursor": start.isoformat(), "soc": soc, "initial_soc": soc,
                                 "start": start.isoformat(), "quality": quality})
            self.set("model", model)
        return True

    def fact(self, start, value):
        raw = canonical(value)
        digest = hashlib.sha256(raw).hexdigest()
        self.store.object(value)  # Every received version remains an immutable original.
        old = self.db.execute("SELECT sha FROM facts WHERE start=?", (start,)).fetchone()
        with self.db:
            if old and old[0] != digest and self.db.execute("SELECT 1 FROM ledger WHERE start=?", (start,)).fetchone():
                # Never silently restate a past cost or reset downstream virtual SoC.
                self.db.execute("INSERT OR IGNORE INTO revisions VALUES (?,?,?)", (start, digest, raw))
            elif not old or old[0] != digest:
                self.db.execute("INSERT OR REPLACE INTO facts VALUES (?,?,?)", (start, digest, raw))

    def settle(self, start, expected_soc, row):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            v = self.get("virtual")
            if self.db.execute("SELECT 1 FROM ledger WHERE start=?", (start,)).fetchone():
                self.db.commit()
                return False
            if v["cursor"] != start or v["soc"] != expected_soc:
                raise ValueError("virtual_state_changed")
            self.db.execute("INSERT INTO ledger VALUES (?,?)", (start, canonical(row)))
            v.update(cursor=row["end_utc"], soc=row["simulation"]["end_soc_percent"])
            self.set("virtual", v)
            self.db.commit()
            return True
        except BaseException:
            self.db.rollback()
            raise

    def rows(self, table):
        if table not in ("facts", "ledger"):
            raise ValueError("invalid_shadow_table")
        return [json.loads(r[0]) for r in self.db.execute(f"SELECT body FROM {table} ORDER BY start")]
