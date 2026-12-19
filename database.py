"""
database.py - SQLite persistence for Boss1kBot (stdlib only).

Tables
  users     plan (free/premium), status (active/pending_verification),
            daily image counter + last reset timestamp, premium expiry
  messages  per-user chat history (trimmed automatically)
  payments  manual payment requests awaiting admin approval

Design notes for Termux
  * One short-lived connection per operation + WAL mode: safe to call from
    asyncio.to_thread() workers and light on memory.
  * Quota check-and-increment happens inside a single BEGIN IMMEDIATE
    transaction, so two rapid taps can never exceed the daily limit.
"""
import logging
import sqlite3
import time
from contextlib import contextmanager

log = logging.getLogger(__name__)

DAY = 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id        INTEGER PRIMARY KEY,
    username       TEXT,
    first_name     TEXT,
    plan           TEXT    NOT NULL DEFAULT 'free',     -- free | premium
    status         TEXT    NOT NULL DEFAULT 'active',   -- active | pending_verification
    premium_until  INTEGER,                              -- epoch seconds
    img_count      INTEGER NOT NULL DEFAULT 0,
    quota_reset_at INTEGER NOT NULL,                     -- start of current 24h window
    created_at     INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id  INTEGER NOT NULL,
    role     TEXT    NOT NULL,                           -- user | assistant
    content  TEXT    NOT NULL,
    ts       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, id);
CREATE TABLE IF NOT EXISTS payments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'pending',      -- pending | approved | rejected
    created_at  INTEGER NOT NULL,
    resolved_at INTEGER,
    resolved_by INTEGER
);
CREATE INDEX IF NOT EXISTS idx_payments_status ON payments(status);
"""


class Database:
    def __init__(self, cfg):
        self.path = cfg.DB_PATH
        self.free_limit = cfg.FREE_DAILY_IMAGES
        self.premium_limit = cfg.PREMIUM_DAILY_IMAGES  # 0 = unlimited
        self.premium_days = cfg.PREMIUM_DAYS
        self.keep_messages = cfg.DB_KEEP_MESSAGES

    # ------------------------------------------------------------------ infra
    def init(self) -> None:
        conn = sqlite3.connect(self.path, timeout=15)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def _tx(self, write: bool = True):
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    # ---------------------------------------------------------------- helpers
    def _limit_for(self, user: dict) -> int | None:
        """Daily image limit for this user; None means unlimited."""
        if user["plan"] == "premium":
            return self.premium_limit or None
        return self.free_limit

    def _load(self, conn, user_id: int, now: int) -> dict | None:
        """Fetch a user and lazily apply premium expiry + 24h quota reset."""
        row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row is None:
            return None
        u = dict(row)
        changes: dict = {}
        if u["plan"] == "premium" and u["premium_until"] and u["premium_until"] <= now:
            changes.update(plan="free", premium_until=None)
        if now - u["quota_reset_at"] >= DAY:
            changes.update(img_count=0, quota_reset_at=now)
        if changes:
            sets = ", ".join(f"{k}=?" for k in changes)  # keys are internal constants
            conn.execute(f"UPDATE users SET {sets} WHERE user_id=?", (*changes.values(), user_id))
            u.update(changes)
        return u

    def _quota_view(self, u: dict, now: int) -> dict:
        limit = self._limit_for(u)
        return {
            "plan": u["plan"],
            "used": u["img_count"],
            "limit": limit,
            "remaining": None if limit is None else max(0, limit - u["img_count"]),
            "resets_in": max(0, u["quota_reset_at"] + DAY - now),
        }

    def _grant_premium(self, conn, user_id: int, now: int) -> None:
        row = conn.execute("SELECT premium_until FROM users WHERE user_id=?", (user_id,)).fetchone()
        base = now
        if row and row["premium_until"] and row["premium_until"] > now:
            base = row["premium_until"]  # renewing early extends, never shortens
        conn.execute(
            "UPDATE users SET plan='premium', status='active', premium_until=?, "
            "img_count=0, quota_reset_at=? WHERE user_id=?",
            (base + self.premium_days * DAY, now, user_id),
        )

    # ------------------------------------------------------------------ users
    def upsert_user(self, user_id: int, username: str | None, first_name: str | None) -> dict:
        now = int(time.time())
        with self._tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO users(user_id, quota_reset_at, created_at) VALUES(?,?,?)",
                (user_id, now, now),
            )
            conn.execute(
                "UPDATE users SET username=?, first_name=? WHERE user_id=?",
                (username, first_name, user_id),
            )
            return self._load(conn, user_id, now)

    def get_user(self, user_id: int) -> dict | None:
        with self._tx() as conn:
            return self._load(conn, user_id, int(time.time()))

    # ------------------------------------------------------------------ quota
    def get_quota(self, user_id: int) -> dict:
        now = int(time.time())
        with self._tx() as conn:
            u = self._load(conn, user_id, now)
            return self._quota_view(u, now)

    def try_consume_image(self, user_id: int) -> dict:
        """Atomically reserve one image slot. Returns quota view + 'allowed'."""
        now = int(time.time())
        with self._tx() as conn:
            u = self._load(conn, user_id, now)
            if u is None:
                raise LookupError(f"user {user_id} not registered")
            limit = self._limit_for(u)
            if limit is not None and u["img_count"] >= limit:
                return {"allowed": False, **self._quota_view(u, now)}
            conn.execute("UPDATE users SET img_count=img_count+1 WHERE user_id=?", (user_id,))
            u["img_count"] += 1
            return {"allowed": True, **self._quota_view(u, now)}

    def refund_image(self, user_id: int) -> None:
        """Give the slot back when generation failed."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE users SET img_count=MAX(img_count-1, 0) WHERE user_id=?", (user_id,)
            )

    # --------------------------------------------------------------- history
    def get_recent_messages(self, user_id: int, limit: int) -> list[dict]:
        with self._tx(write=False) as conn:
            rows = conn.execute(
                "SELECT role, content FROM messages WHERE user_id=? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def add_exchange(self, user_id: int, user_text: str, assistant_text: str) -> None:
        """Store one user/assistant turn and trim old rows in the same transaction."""
        now = int(time.time())
        with self._tx() as conn:
            conn.executemany(
                "INSERT INTO messages(user_id, role, content, ts) VALUES(?,?,?,?)",
                [(user_id, "user", user_text, now), (user_id, "assistant", assistant_text, now)],
            )
            conn.execute(
                "DELETE FROM messages WHERE user_id=? AND id NOT IN "
                "(SELECT id FROM messages WHERE user_id=? ORDER BY id DESC LIMIT ?)",
                (user_id, user_id, self.keep_messages),
            )

    def clear_history(self, user_id: int) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM messages WHERE user_id=?", (user_id,))

    # --------------------------------------------------------------- payments
    def create_payment(self, user_id: int) -> tuple[int, bool]:
        """Record a pending request. Returns (payment_id, created_new)."""
        now = int(time.time())
        with self._tx() as conn:
            row = conn.execute(
                "SELECT id FROM payments WHERE user_id=? AND status='pending'", (user_id,)
            ).fetchone()
            if row:
                return row["id"], False
            cur = conn.execute(
                "INSERT INTO payments(user_id, status, created_at) VALUES(?,'pending',?)",
                (user_id, now),
            )
            conn.execute(
                "UPDATE users SET status='pending_verification' WHERE user_id=?", (user_id,)
            )
            return cur.lastrowid, True

    def resolve_payment(self, payment_id: int, approve: bool, admin_id: int) -> dict | None:
        """Approve/reject a pending payment. None if missing or already handled."""
        now = int(time.time())
        with self._tx() as conn:
            p = conn.execute("SELECT * FROM payments WHERE id=?", (payment_id,)).fetchone()
            if p is None or p["status"] != "pending":
                return None
            new_status = "approved" if approve else "rejected"
            conn.execute(
                "UPDATE payments SET status=?, resolved_at=?, resolved_by=? WHERE id=?",
                (new_status, now, admin_id, payment_id),
            )
            if approve:
                self._grant_premium(conn, p["user_id"], now)
            else:
                conn.execute("UPDATE users SET status='active' WHERE user_id=?", (p["user_id"],))
            result = dict(p)
            result["status"] = new_status
            return result

    def approve_user(self, user_id: int, admin_id: int) -> bool:
        """Admin shortcut: grant Premium right now (also closes pending requests)."""
        now = int(time.time())
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone() is None:
                return False
            conn.execute(
                "UPDATE payments SET status='approved', resolved_at=?, resolved_by=? "
                "WHERE user_id=? AND status='pending'",
                (now, admin_id, user_id),
            )
            self._grant_premium(conn, user_id, now)
            return True

    def revoke_user(self, user_id: int) -> bool:
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE users SET plan='free', premium_until=NULL, status='active' WHERE user_id=?",
                (user_id,),
            )
            return cur.rowcount > 0

    def list_pending(self) -> list[dict]:
        with self._tx(write=False) as conn:
            rows = conn.execute(
                "SELECT p.id, p.user_id, p.created_at, u.username, u.first_name "
                "FROM payments p LEFT JOIN users u ON u.user_id=p.user_id "
                "WHERE p.status='pending' ORDER BY p.id"
            ).fetchall()
        return [dict(r) for r in rows]
