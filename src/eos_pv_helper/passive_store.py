"""Private, append-only capture records. Never opens the production databases."""

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .energy_data import canonical
from .normalize import ForecastError


class CaptureError(ForecastError):
    """Fixed diagnostics only: no URLs, credentials or response bodies."""


class Store:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        if Path(directory).is_symlink():
            raise CaptureError("capture_output_symlink")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix" and self.root.stat().st_mode & 0o077:
            raise CaptureError("capture_output_not_private")
        path = self.root / "passive.sqlite3"
        if path.is_symlink():
            raise CaptureError("capture_database_symlink")
        if not path.exists():
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS objects (
              sha TEXT PRIMARY KEY, body BLOB NOT NULL, media_type TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS cycles (
              id INTEGER PRIMARY KEY, started TEXT NOT NULL, body BLOB NOT NULL, sha TEXT);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, body BLOB NOT NULL);
        """)
        if "sha" not in {r[1] for r in self.db.execute("PRAGMA table_info(cycles)")}:
            self.db.execute("ALTER TABLE cycles ADD COLUMN sha TEXT")
        # Preserve existing original bodies while adding integrity metadata to
        # captures created by an earlier local draft of this recorder.
        with self.db:
            for ident, body in self.db.execute("SELECT id,body FROM cycles WHERE sha IS NULL"):
                self.db.execute("UPDATE cycles SET sha=? WHERE id=?",
                                (hashlib.sha256(body).hexdigest(), ident))

    def close(self):
        self.db.close()

    @contextmanager
    def writer(self, *, purpose="capture"):
        """One writer, cross-platform; lock release survives process death."""
        if purpose not in ("capture", "export"):
            raise CaptureError("capture_lock_purpose_invalid")
        path = self.root / (purpose + ".lock")
        if path.is_symlink():
            raise CaptureError("capture_lock_symlink")
        with path.open("a+b") as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    raise CaptureError("capture_writer_busy") from None
            else:
                import fcntl

                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise CaptureError("capture_writer_busy") from None
            try:
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def bind(self, key, value):
        raw = canonical(value)
        previous = self.db.execute("SELECT body FROM settings WHERE key=?", (key,)).fetchone()
        if previous is not None and bytes(previous[0]) != raw:
            raise CaptureError("capture_session_settings_changed_use_new_directory")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO settings VALUES (?,?)", (key, raw))

    def setting(self, key):
        row = self.db.execute("SELECT body FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def object(self, value, *, media_type="application/json"):
        raw = canonical(value) if media_type == "application/json" else value
        if not isinstance(raw, bytes) or len(raw) > 60_000_000:
            raise CaptureError("capture_object_invalid_or_oversized")
        digest = hashlib.sha256(raw).hexdigest()
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO objects VALUES (?,?,?)", (digest, raw, media_type))
        return digest

    def read_object(self, digest):
        row = self.db.execute("SELECT body FROM objects WHERE sha=?", (digest,)).fetchone()
        if row is None or hashlib.sha256(row[0]).hexdigest() != digest:
            raise CaptureError("capture_object_missing_or_corrupt")
        return bytes(row[0])

    def append(self, cycle):
        raw = canonical(cycle)
        with self.db:
            self.db.execute("INSERT INTO cycles(started,body,sha) VALUES (?,?,?)",
                            (cycle["started_at_utc"], raw, hashlib.sha256(raw).hexdigest()))

    def latest(self):
        row = self.db.execute("SELECT body,sha FROM cycles ORDER BY id DESC LIMIT 1").fetchone()
        return self.decode_cycle(row) if row else None

    @staticmethod
    def decode_cycle(row):
        if hashlib.sha256(row[0]).hexdigest() != row[1]:
            raise CaptureError("capture_cycle_corrupt")
        return json.loads(row[0])

    def cycles(self, *, minimal=False, since=None):
        result = []
        keys = {"started_at_utc", "completed_at_utc", "soc", "history", "archive", "strategy",
                "history_start_utc", "history_end_utc", "solution_sha256", "synthetic_only"}
        keys.add("errors")
        query = "SELECT body,sha FROM cycles" + (" WHERE started>=?" if since else "") + " ORDER BY id"
        for row in self.db.execute(query, (since,) if since else ()):
            value = self.decode_cycle(row)
            result.append({k: v for k, v in value.items() if k in keys} if minimal else value)
        return result
