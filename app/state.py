"""SQLite-backed server state.

One small database holds everything that used to live in process
memory -- login sessions, brute-force failures/lockouts -- plus the
SHA-256 file index used for deduplication and quota accounting,
in-progress chunked uploads, and the bcrypt hash of a password
changed in the UI (which overrides the ADMIN_PASSWORD bootstrap).  Persisting it means restarts no longer
log everyone out or reset lockouts, and gunicorn can run more than
one worker.  Stdlib sqlite3 only; WAL mode for concurrent workers.
"""
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass
class FileRecord:
    hash: str
    rel_path: str
    size: int
    uploaded_at: float


@dataclass
class ChunkRecord:
    upload_id: str
    sid: str
    filename: str
    total_size: int
    total_chunks: int
    chunk_size: int
    received_bytes: int
    created_at: float
    updated_at: float


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    sid TEXT PRIMARY KEY,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS login_failures (
    ip TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_failures_ip
    ON login_failures(ip, ts);
CREATE TABLE IF NOT EXISTS lockouts (
    ip TEXT PRIMARY KEY,
    locked_until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    hash TEXT PRIMARY KEY,
    rel_path TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    uploaded_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunk_uploads (
    upload_id TEXT PRIMARY KEY,
    sid TEXT NOT NULL,
    filename TEXT NOT NULL,
    total_size INTEGER NOT NULL,
    total_chunks INTEGER NOT NULL,
    chunk_size INTEGER NOT NULL,
    received_bytes INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunk_parts (
    upload_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    size INTEGER NOT NULL,
    PRIMARY KEY (upload_id, idx)
);
CREATE TABLE IF NOT EXISTS admin_password (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash TEXT NOT NULL,
    changed_at REAL NOT NULL
);
"""


class StateStore:
    """Thin, explicit wrapper around the state database.

    A fresh connection per operation keeps the store safe to share
    between gunicorn workers and threads without lock management.
    """

    def __init__(self, path):
        self.path = path

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self):
        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def clear_all(self):
        """Wipe all state (test isolation; not used by the app)."""
        with self._connect() as conn:
            for table in ("sessions", "login_failures", "lockouts",
                          "files", "chunk_parts", "chunk_uploads",
                          "admin_password"):
                conn.execute(f"DELETE FROM {table}")

    # --- sessions -----------------------------------------------------
    def create_session(self, sid, now):
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO sessions(sid, last_seen) "
                "VALUES (?, ?)", (sid, now))

    def touch_session(self, sid, now, timeout):
        """True if the session exists and is inside the idle window.

        A live session's last-seen time is refreshed; an expired one
        is evicted, not merely rejected.
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_seen FROM sessions WHERE sid = ?",
                (sid,)).fetchone()
            if row is None:
                return False
            if now - row["last_seen"] > timeout:
                conn.execute("DELETE FROM sessions WHERE sid = ?", (sid,))
                return False
            conn.execute(
                "UPDATE sessions SET last_seen = ? WHERE sid = ?",
                (now, sid))
            return True

    def delete_session(self, sid):
        if not sid:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE sid = ?", (sid,))

    def session_last_seen(self, sid):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_seen FROM sessions WHERE sid = ?",
                (sid,)).fetchone()
            return None if row is None else row["last_seen"]

    def delete_other_sessions(self, keep_sid):
        """Invalidate every session except keep_sid (password change).

        keep_sid=None invalidates all sessions.
        """
        with self._connect() as conn:
            if keep_sid:
                cursor = conn.execute(
                    "DELETE FROM sessions WHERE sid != ?", (keep_sid,))
            else:
                cursor = conn.execute("DELETE FROM sessions")
            return cursor.rowcount

    # --- admin password ---------------------------------------------------
    # A password changed in the UI is stored here as a bcrypt hash and
    # takes precedence over the ADMIN_PASSWORD bootstrap password.
    # Deleting the row (RESET_ADMIN_PASSWORD=1 at startup) restores
    # the environment password.
    def get_admin_password_hash(self):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT password_hash FROM admin_password WHERE id = 1"
            ).fetchone()
            return None if row is None else row["password_hash"]

    def set_admin_password_hash(self, password_hash, now):
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO admin_password"
                "(id, password_hash, changed_at) VALUES (1, ?, ?)",
                (password_hash, now))

    def clear_admin_password_hash(self):
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM admin_password")
            return cursor.rowcount > 0

    # --- login failures / lockouts ------------------------------------
    def locked_until(self, ip, now):
        """Unlock timestamp for ip, or 0 if not currently locked."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT locked_until FROM lockouts WHERE ip = ?",
                (ip,)).fetchone()
            if row is None:
                return 0
            if row["locked_until"] <= now:
                conn.execute("DELETE FROM lockouts WHERE ip = ?", (ip,))
                return 0
            return row["locked_until"]

    def record_failure(self, ip, now, max_attempts, window, lockout):
        """Record one failed login; True if this failure locks the IP.

        Failures older than the window slide out, matching the old
        in-memory semantics exactly.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM login_failures WHERE ip = ? AND ts <= ?",
                (ip, now - window))
            conn.execute(
                "INSERT INTO login_failures(ip, ts) VALUES (?, ?)",
                (ip, now))
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM login_failures WHERE ip = ?",
                (ip,)).fetchone()["n"]
            if count >= max_attempts:
                conn.execute(
                    "INSERT OR REPLACE INTO lockouts(ip, locked_until) "
                    "VALUES (?, ?)", (ip, now + lockout))
                conn.execute(
                    "DELETE FROM login_failures WHERE ip = ?", (ip,))
                return True
            return False

    def clear_login_state(self, ip):
        with self._connect() as conn:
            conn.execute("DELETE FROM login_failures WHERE ip = ?", (ip,))
            conn.execute("DELETE FROM lockouts WHERE ip = ?", (ip,))

    def clear_all_login_state(self):
        """Drop every failure/lockout (password reset recovery)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM login_failures")
            conn.execute("DELETE FROM lockouts")

    def failure_count(self, ip, now, window):
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) AS n FROM login_failures "
                "WHERE ip = ? AND ts > ?", (ip, now - window)
            ).fetchone()["n"]

    # --- file index -----------------------------------------------------
    @staticmethod
    def _file_record(row):
        return FileRecord(hash=row["hash"], rel_path=row["rel_path"],
                          size=row["size"], uploaded_at=row["uploaded_at"])

    def get_file_by_hash(self, digest):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM files WHERE hash = ?", (digest,)).fetchone()
            return None if row is None else self._file_record(row)

    def get_file_by_rel(self, rel_path):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM files WHERE rel_path = ?",
                (rel_path,)).fetchone()
            return None if row is None else self._file_record(row)

    def add_file(self, digest, rel_path, size, uploaded_at):
        """Insert an index entry; raises sqlite3.IntegrityError on a
        duplicate hash or path (the dedup race signal)."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO files(hash, rel_path, size, uploaded_at) "
                "VALUES (?, ?, ?, ?)",
                (digest, rel_path, size, uploaded_at))

    def update_file(self, digest, rel_path, size, uploaded_at):
        with self._connect() as conn:
            conn.execute(
                "UPDATE files SET hash = ?, size = ?, uploaded_at = ? "
                "WHERE rel_path = ?",
                (digest, size, uploaded_at, rel_path))

    def delete_file_by_rel(self, rel_path):
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM files WHERE rel_path = ?", (rel_path,))
            return cursor.rowcount > 0

    def delete_file_by_hash(self, digest):
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM files WHERE hash = ?", (digest,))
            return cursor.rowcount > 0

    def list_files(self):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM files ORDER BY uploaded_at DESC, rel_path"
            ).fetchall()
            return [self._file_record(row) for row in rows]

    def total_size(self):
        """Indexed backup bytes -- the quota accounting basis."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(size), 0) AS total FROM files"
            ).fetchone()
            return int(row["total"])

    def file_count(self):
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) AS n FROM files").fetchone()["n"]

    # --- chunked uploads ------------------------------------------------
    @staticmethod
    def _chunk_record(row):
        return ChunkRecord(
            upload_id=row["upload_id"], sid=row["sid"],
            filename=row["filename"], total_size=row["total_size"],
            total_chunks=row["total_chunks"], chunk_size=row["chunk_size"],
            received_bytes=row["received_bytes"],
            created_at=row["created_at"], updated_at=row["updated_at"])

    def create_chunk(self, record):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO chunk_uploads(upload_id, sid, filename, "
                "total_size, total_chunks, chunk_size, received_bytes, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (record.upload_id, record.sid, record.filename,
                 record.total_size, record.total_chunks, record.chunk_size,
                 record.created_at, record.updated_at))

    def get_chunk(self, upload_id):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM chunk_uploads WHERE upload_id = ?",
                (upload_id,)).fetchone()
            return None if row is None else self._chunk_record(row)

    def record_chunk_part(self, upload_id, idx, size, now):
        """Record one received part; returns total received bytes.

        Re-sending the same index replaces its size (idempotent retry).
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR REPLACE INTO chunk_parts(upload_id, idx, size) "
                "VALUES (?, ?, ?)", (upload_id, idx, size))
            total = conn.execute(
                "SELECT COALESCE(SUM(size), 0) AS total FROM chunk_parts "
                "WHERE upload_id = ?", (upload_id,)).fetchone()["total"]
            conn.execute(
                "UPDATE chunk_uploads SET received_bytes = ?, "
                "updated_at = ? WHERE upload_id = ?",
                (int(total), now, upload_id))
            return int(total)

    def chunk_parts(self, upload_id):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT idx, size FROM chunk_parts WHERE upload_id = ? "
                "ORDER BY idx", (upload_id,)).fetchall()
            return [(row["idx"], row["size"]) for row in rows]

    def delete_chunk(self, upload_id):
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM chunk_parts WHERE upload_id = ?", (upload_id,))
            conn.execute(
                "DELETE FROM chunk_uploads WHERE upload_id = ?",
                (upload_id,))

    def expired_chunks(self, cutoff):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM chunk_uploads WHERE updated_at < ?",
                (cutoff,)).fetchall()
            return [self._chunk_record(row) for row in rows]
