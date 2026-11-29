"""Local-first persistence for Student Ecosystem.

SQLite is used by default so the application works with zero configuration.
The module keeps the public surface intentionally small: cache helpers used by
the fetchers plus CRUD helpers for summaries, tasks, the academic vault,
bookmarks and the opportunities radar.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from config import Config

logger = logging.getLogger(__name__)

DB_PATH = Path(Config.DATABASE_PATH)
_DB_LOCK = threading.Lock()
_INITIALISED = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today() -> date:
    return datetime.now(timezone.utc).date()


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:12]
    return f"{prefix}{raw}" if prefix else raw


def _json(value, default):
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


@contextmanager
def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _rows(cursor) -> list[dict]:
    return [dict(row) for row in cursor.fetchall()]


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id             TEXT PRIMARY KEY,
    email          TEXT NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    last_login_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS gmail_tokens (
    user_id        TEXT PRIMARY KEY,
    encrypted_token TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_cache (
    cache_key  TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    user_id TEXT NOT NULL,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS summaries (
    id           TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL DEFAULT '',
    subject      TEXT NOT NULL DEFAULT '',
    sender       TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL DEFAULT 'paste',
    category     TEXT NOT NULL DEFAULT 'General',
    urgency      TEXT NOT NULL DEFAULT 'normal',
    tldr         TEXT NOT NULL DEFAULT '',
    action_items TEXT NOT NULL DEFAULT '[]',
    deadlines    TEXT NOT NULL DEFAULT '[]',
    tags         TEXT NOT NULL DEFAULT '[]',
    body         TEXT NOT NULL DEFAULT '',
    mode         TEXT NOT NULL DEFAULT 'heuristic',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id           TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL DEFAULT '',
    title        TEXT NOT NULL,
    notes        TEXT NOT NULL DEFAULT '',
    due_date     TEXT NOT NULL DEFAULT '',
    priority     TEXT NOT NULL DEFAULT 'medium',
    status       TEXT NOT NULL DEFAULT 'todo',
    tags         TEXT NOT NULL DEFAULT '[]',
    source_type  TEXT NOT NULL DEFAULT 'manual',
    source_id    TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    completed_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS vault (
    id          TEXT PRIMARY KEY,
    user_id     TEXT DEFAULT NULL,
    title       TEXT NOT NULL,
    subject     TEXT NOT NULL DEFAULT 'General',
    branch      TEXT NOT NULL DEFAULT 'All',
    type        TEXT NOT NULL DEFAULT 'link',
    url         TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    tags        TEXT NOT NULL DEFAULT '[]',
    starred     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookmarks (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL DEFAULT '',
    item_key   TEXT NOT NULL,
    type       TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    subtitle   TEXT NOT NULL DEFAULT '',
    url        TEXT NOT NULL DEFAULT '',
    payload    TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS opportunities (
    id             TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    organizer      TEXT NOT NULL DEFAULT '',
    description    TEXT NOT NULL DEFAULT '',
    why            TEXT NOT NULL DEFAULT '',
    track          TEXT NOT NULL DEFAULT 'Hackathon',
    mode           TEXT NOT NULL DEFAULT 'Online',
    location       TEXT NOT NULL DEFAULT '',
    deadline       TEXT NOT NULL DEFAULT '',
    starts_at      TEXT NOT NULL DEFAULT '',
    ends_at        TEXT NOT NULL DEFAULT '',
    date_label     TEXT NOT NULL DEFAULT '',
    prize          TEXT NOT NULL DEFAULT '',
    perks          TEXT NOT NULL DEFAULT '',
    url            TEXT NOT NULL DEFAULT '',
    source_url     TEXT NOT NULL DEFAULT '',
    poster_url     TEXT NOT NULL DEFAULT '',
    verified       INTEGER NOT NULL DEFAULT 0,
    fetched_at     TEXT NOT NULL DEFAULT '',
    last_seen_at   TEXT NOT NULL DEFAULT '',
    tags           TEXT NOT NULL DEFAULT '[]',
    recurrence_days INTEGER NOT NULL DEFAULT 365,
    source         TEXT NOT NULL DEFAULT 'curated',
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS news_seen (
    user_id         TEXT NOT NULL DEFAULT '',
    item_key        TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    first_seen_at   TEXT NOT NULL,
    first_seen_date TEXT NOT NULL,
    last_shown_at   TEXT NOT NULL,
    last_shown_date TEXT NOT NULL,
    times_shown     INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (user_id, item_key)
);

CREATE TABLE IF NOT EXISTS gmail_processed_messages (
    user_id          TEXT NOT NULL DEFAULT '',
    message_id       TEXT NOT NULL,
    thread_id        TEXT NOT NULL DEFAULT '',
    subject          TEXT NOT NULL DEFAULT '',
    sender           TEXT NOT NULL DEFAULT '',
    message_date     TEXT NOT NULL DEFAULT '',
    category         TEXT NOT NULL DEFAULT 'General',
    urgency          TEXT NOT NULL DEFAULT 'normal',
    importance       INTEGER NOT NULL DEFAULT 0,
    tldr             TEXT NOT NULL DEFAULT '',
    action_items     TEXT NOT NULL DEFAULT '[]',
    deadlines        TEXT NOT NULL DEFAULT '[]',
    summary_id       TEXT NOT NULL DEFAULT '',
    task_id          TEXT NOT NULL DEFAULT '',
    alert_status     TEXT NOT NULL DEFAULT 'open',
    analysed_at      TEXT NOT NULL,
    PRIMARY KEY (user_id, message_id)
);

CREATE TABLE IF NOT EXISTS social_posts (
    item_key      TEXT PRIMARY KEY,
    title         TEXT NOT NULL DEFAULT '',
    link          TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT '',
    published_at  TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    read_at       TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_social_posts_unread
ON social_posts(read_at, first_seen_at DESC);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due_date);
CREATE INDEX IF NOT EXISTS idx_summaries_created ON summaries(created_at);
CREATE INDEX IF NOT EXISTS idx_bookmarks_type ON bookmarks(type);
CREATE INDEX IF NOT EXISTS idx_vault_subject ON vault(subject);
"""


def _migrate_opportunities(connection) -> None:
    """Add columns introduced after the first release to an existing table.

    SQLite does not support ``ADD COLUMN IF NOT EXISTS``, so the current column
    set is read first. This keeps older local databases (and the user's
    ``instance`` database) working without a manual migration.
    """
    existing = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(opportunities)").fetchall()
    }
    additions = {
        "ends_at": "TEXT NOT NULL DEFAULT ''",
        "date_label": "TEXT NOT NULL DEFAULT ''",
        "source_url": "TEXT NOT NULL DEFAULT ''",
        "poster_url": "TEXT NOT NULL DEFAULT ''",
        "verified": "INTEGER NOT NULL DEFAULT 0",
        "fetched_at": "TEXT NOT NULL DEFAULT ''",
        "last_seen_at": "TEXT NOT NULL DEFAULT ''",
    }
    for column, ddl in additions.items():
        if column not in existing:
            connection.execute(
                f"ALTER TABLE opportunities ADD COLUMN {column} {ddl}"
            )

    # The original curated seeds carried relative "days" offsets, which became
    # fabricated deadlines. Curated entries are evergreen now; live events own
    # their real dates. Clearing these once per boot keeps old local databases
    # honest without touching verified live rows.
    connection.execute(
        "UPDATE opportunities SET deadline = '', starts_at = '' "
        "WHERE source = 'curated' AND verified = 0"
    )


def _migrate_social_posts(connection) -> None:
    """Add the platform attribution column to older local databases."""
    existing = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(social_posts)").fetchall()
    }
    if "source" not in existing:
        connection.execute(
            "ALTER TABLE social_posts ADD COLUMN source TEXT NOT NULL DEFAULT ''"
        )


_USER_SCOPED_DDL = {
    "settings": """
        CREATE TABLE settings (
            user_id TEXT NOT NULL,
            key     TEXT NOT NULL,
            value   TEXT NOT NULL,
            PRIMARY KEY (user_id, key)
        )
    """,
    "bookmarks": """
        CREATE TABLE bookmarks (
            id         TEXT PRIMARY KEY,
            user_id    TEXT NOT NULL DEFAULT '',
            item_key   TEXT NOT NULL,
            type       TEXT NOT NULL,
            title      TEXT NOT NULL DEFAULT '',
            subtitle   TEXT NOT NULL DEFAULT '',
            url        TEXT NOT NULL DEFAULT '',
            payload    TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )
    """,
    "news_seen": """
        CREATE TABLE news_seen (
            user_id         TEXT NOT NULL DEFAULT '',
            item_key        TEXT NOT NULL,
            title           TEXT NOT NULL DEFAULT '',
            first_seen_at   TEXT NOT NULL,
            first_seen_date TEXT NOT NULL,
            last_shown_at   TEXT NOT NULL,
            last_shown_date TEXT NOT NULL,
            times_shown     INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (user_id, item_key)
        )
    """,
    "gmail_processed_messages": """
        CREATE TABLE gmail_processed_messages (
            user_id          TEXT NOT NULL DEFAULT '',
            message_id       TEXT NOT NULL,
            thread_id        TEXT NOT NULL DEFAULT '',
            subject          TEXT NOT NULL DEFAULT '',
            sender           TEXT NOT NULL DEFAULT '',
            message_date     TEXT NOT NULL DEFAULT '',
            category         TEXT NOT NULL DEFAULT 'General',
            urgency          TEXT NOT NULL DEFAULT 'normal',
            importance       INTEGER NOT NULL DEFAULT 0,
            tldr             TEXT NOT NULL DEFAULT '',
            action_items     TEXT NOT NULL DEFAULT '[]',
            deadlines        TEXT NOT NULL DEFAULT '[]',
            summary_id       TEXT NOT NULL DEFAULT '',
            task_id          TEXT NOT NULL DEFAULT '',
            alert_status     TEXT NOT NULL DEFAULT 'open',
            analysed_at      TEXT NOT NULL,
            PRIMARY KEY (user_id, message_id)
        )
    """,
}

_USER_SCOPE_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bookmarks_user_key "
    "ON bookmarks(user_id, item_key)",
    "CREATE INDEX IF NOT EXISTS idx_bookmarks_user_type ON bookmarks(user_id, type)",
    "CREATE INDEX IF NOT EXISTS idx_news_seen_user_first_date "
    "ON news_seen(user_id, first_seen_date)",
    "CREATE INDEX IF NOT EXISTS idx_news_seen_user_last_date "
    "ON news_seen(user_id, last_shown_date)",
    "CREATE INDEX IF NOT EXISTS idx_gmail_user_importance "
    "ON gmail_processed_messages(user_id, importance DESC)",
    "CREATE INDEX IF NOT EXISTS idx_gmail_user_alert "
    "ON gmail_processed_messages(user_id, alert_status)",
)


def _column_names(connection, table: str) -> list[str]:
    return [
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    ]


def _rebuild_table(connection, table: str, ddl: str) -> None:
    """Recreate a table with a user-scoped primary key, preserving old rows."""
    legacy = f"{table}_legacy"
    connection.execute(f"DROP TABLE IF EXISTS {legacy}")
    connection.execute(f"ALTER TABLE {table} RENAME TO {legacy}")
    connection.execute(ddl)

    legacy_columns = set(_column_names(connection, legacy))
    new_columns = _column_names(connection, table)
    insert_columns = []
    select_values = []
    for column in new_columns:
        if column == "user_id" and "user_id" not in legacy_columns:
            insert_columns.append(column)
            select_values.append("''")
        elif column in legacy_columns:
            insert_columns.append(column)
            select_values.append(column)

    if insert_columns:
        columns_sql = ", ".join(insert_columns)
        values_sql = ", ".join(select_values)
        connection.execute(
            f"INSERT INTO {table} ({columns_sql}) "
            f"SELECT {values_sql} FROM {legacy}"
        )
    connection.execute(f"DROP TABLE {legacy}")


def _migrate_user_scope(connection) -> None:
    """Migrate the original global database into per-user storage."""
    for table in ("summaries", "tasks", "vault"):
        if "user_id" not in _column_names(connection, table):
            if table == "vault":
                connection.execute(
                    "ALTER TABLE vault ADD COLUMN user_id TEXT DEFAULT NULL"
                )
            else:
                connection.execute(
                    f"ALTER TABLE {table} ADD COLUMN user_id "
                    "TEXT NOT NULL DEFAULT ''"
                )

    for table, ddl in _USER_SCOPED_DDL.items():
        if "user_id" not in _column_names(connection, table):
            if table == "settings":
                # Old settings belong to no account; new users get fresh defaults.
                connection.execute("DROP TABLE settings")
                connection.execute(ddl)
            else:
                _rebuild_table(connection, table, ddl)

    for statement in _USER_SCOPE_INDEXES:
        connection.execute(statement)


def init_db() -> None:
    """Create tables, migrate older databases and seed first-run content."""
    global _INITIALISED
    with _DB_LOCK:
        if _INITIALISED:
            return
        with get_connection() as connection:
            connection.executescript(SCHEMA)
            _migrate_opportunities(connection)
            _migrate_social_posts(connection)
            _migrate_user_scope(connection)
        _INITIALISED = True

    # Imported lazily to avoid a circular import at module load time.
    try:
        from seed_data import seed_vault, seed_opportunities

        seed_vault()
        seed_opportunities()
    except Exception:  # pragma: no cover - seeding must never break boot
        logger.exception("Seeding first-run content failed.")


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

def get_cached_value(
    cache_key: str,
    *,
    allow_stale: bool = False,
    stale_max_minutes: int | None = None,
):
    """Read a cache entry.

    By default only unexpired values are returned. ``allow_stale`` lets a feed
    fall back to a recently expired entry when an upstream provider throttles
    the request; ``stale_max_minutes`` caps how old that fallback may be.
    """
    if not cache_key:
        return None
    init_db()
    try:
        now = utcnow()
        with get_connection() as connection:
            if allow_stale:
                if stale_max_minutes is None:
                    row = connection.execute(
                        "SELECT value FROM app_cache WHERE cache_key = ? "
                        "ORDER BY expires_at DESC LIMIT 1",
                        (str(cache_key),),
                    ).fetchone()
                else:
                    cutoff = (
                        datetime.now(timezone.utc)
                        - timedelta(minutes=max(0, int(stale_max_minutes)))
                    ).isoformat(timespec="seconds")
                    row = connection.execute(
                        "SELECT value FROM app_cache WHERE cache_key = ? "
                        "AND expires_at >= ? ORDER BY expires_at DESC LIMIT 1",
                        (str(cache_key), cutoff),
                    ).fetchone()
            else:
                row = connection.execute(
                    "SELECT value FROM app_cache WHERE cache_key = ? AND expires_at > ?",
                    (str(cache_key), now),
                ).fetchone()
        if not row:
            return None
        return _json(row["value"], None)
    except Exception:
        logger.warning("Could not read the application cache.", exc_info=True)
        return None


def set_cached_value(cache_key: str, value, ttl_minutes: int = 30) -> bool:
    if not cache_key:
        return False
    init_db()
    try:
        ttl_minutes = max(1, int(ttl_minutes))
        expires = (
            datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)
        ).isoformat(timespec="seconds")
        with get_connection() as connection:
            connection.execute(
                """
                INSERT INTO app_cache (cache_key, value, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    value = excluded.value,
                    expires_at = excluded.expires_at
                """,
                (str(cache_key), _dumps(value), expires),
            )
        return True
    except Exception:
        logger.warning("Could not write the application cache.", exc_info=True)
        return False


def invalidate_cache_prefix(prefix: str) -> int:
    """Delete cache entries whose keys start with ``prefix``."""

    prefix = (prefix or "").strip()
    if not prefix:
        return 0
    init_db()
    try:
        with get_connection() as connection:
            cursor = connection.execute(
                "DELETE FROM app_cache WHERE cache_key LIKE ?",
                (f"{prefix}%",),
            )
            return cursor.rowcount or 0
    except Exception:
        logger.warning("Could not invalidate the application cache.", exc_info=True)
        return 0


def purge_expired_cache() -> int:
    init_db()
    try:
        with get_connection() as connection:
            cursor = connection.execute(
                "DELETE FROM app_cache WHERE expires_at <= ?", (utcnow(),)
            )
            return cursor.rowcount or 0
    except Exception:
        return 0


def is_database_configured() -> bool:
    """Return True only when SQLite is reachable and writable."""
    try:
        init_db()
        with get_connection() as connection:
            connection.execute("SELECT 1").fetchone()
        return True
    except Exception:
        logger.warning("SQLite is not available at %s", DB_PATH, exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Settings / profile
# ---------------------------------------------------------------------------

DEFAULT_PROFILE = {
    "name": "MIT-WPU Student",
    "branch": "Computer Science",
    "year": "3rd Year",
    "semester": "Semester 5",
    "email": "",
    "goal": "Land a strong internship while keeping academics on track",
    "news_preferences": [],
}

# Only these settings have a structured JSON contract. Decoding every scalar
# would turn values such as "123" or "true" into non-string API responses.
STRUCTURED_SETTINGS = {"news_preferences"}


def get_settings(user_id: str = "") -> dict:
    """Return one user's profile settings, with safe defaults."""
    init_db()
    values = dict(DEFAULT_PROFILE)
    try:
        with get_connection() as connection:
            rows = connection.execute(
                "SELECT key, value FROM settings WHERE user_id = ?",
                (str(user_id or ""),),
            ).fetchall()
            if user_id:
                account = connection.execute(
                    "SELECT email FROM users WHERE id = ?", (user_id,)
                ).fetchone()
                if account:
                    values["email"] = account["email"]
        for row in rows:
            if row["key"] in STRUCTURED_SETTINGS:
                values[row["key"]] = _json(row["value"], [])
            else:
                values[row["key"]] = row["value"]
    except Exception:
        logger.warning("Could not read settings.", exc_info=True)
    return values


def update_settings(user_id: str, patch: dict) -> dict:
    """Save only allowed profile keys for one user."""
    init_db()
    allowed = set(DEFAULT_PROFILE)
    owner = str(user_id or "")
    if not owner:
        return get_settings(owner)
    try:
        with get_connection() as connection:
            for key, value in (patch or {}).items():
                if key not in allowed or key == "email":
                    continue
                stored = _dumps(value) if isinstance(value, (list, dict)) else str(value or "")
                connection.execute(
                    """
                    INSERT INTO settings (user_id, key, value) VALUES (?, ?, ?)
                    ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value
                    """,
                    (owner, key, stored),
                )
    except Exception:
        logger.warning("Could not save settings.", exc_info=True)
    return get_settings(owner)


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------

EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
PASSWORD_MIN_LENGTH = 8


def _user_row(row: dict) -> dict:
    """Return an account without password material."""
    return {
        "id": row["id"],
        "email": row["email"],
        "created_at": row["created_at"],
        "last_login_at": row.get("last_login_at", ""),
    }


def get_user_record(user_id: str) -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE id = ?", (str(user_id or ""),)
        ).fetchone()
    return dict(row) if row else None


def get_user(user_id: str) -> dict | None:
    record = get_user_record(user_id)
    return _user_row(record) if record else None


def get_user_by_email(email: str) -> dict | None:
    init_db()
    normalized = (email or "").strip().lower()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE email = ?", (normalized,)
        ).fetchone()
    return dict(row) if row else None


def create_user(email: str, password: str, name: str = "") -> dict:
    """Create a local account with a salted password hash and fresh settings."""
    init_db()
    normalized = (email or "").strip().lower()
    if not EMAIL_PATTERN.fullmatch(normalized) or len(normalized) > 254:
        raise ValueError("Enter a valid email address.")
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Password must be at least {PASSWORD_MIN_LENGTH} characters.")
    if len(password) > 200:
        raise ValueError("Password is too long.")

    password_hash = generate_password_hash(
        password,
        method="pbkdf2:sha256:320000",
    )
    user_id = new_id("usr_")
    try:
        with get_connection() as connection:
            connection.execute(
                """
                INSERT INTO users (id, email, password_hash, created_at, last_login_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, normalized, password_hash, utcnow(), utcnow()),
            )
    except sqlite3.IntegrityError as error:
        raise ValueError("An account with this email already exists.") from error

    display_name = (name or "").strip()[:80]
    if not display_name:
        display_name = normalized.split("@", 1)[0].replace(".", " ").replace("_", " ").title()

    update_settings(
        user_id,
        {
            "name": display_name or "Student",
            "email": normalized,
            "branch": DEFAULT_PROFILE["branch"],
        },
    )
    return get_user(user_id)


def authenticate_user(email: str, password: str) -> dict | None:
    """Verify credentials and return a safe account record on success."""
    init_db()
    record = get_user_by_email(email)
    if not record or not check_password_hash(record["password_hash"], password or ""):
        return None
    with get_connection() as connection:
        connection.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (utcnow(), record["id"]),
        )
    return get_user(record["id"])


# ---------------------------------------------------------------------------
# Per-user Gmail tokens
# ---------------------------------------------------------------------------

def save_gmail_token(user_id: str, encrypted_token: str) -> None:
    init_db()
    owner = str(user_id or "")
    if not owner:
        raise ValueError("A signed-in user is required to save Gmail credentials.")
    now = utcnow()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO gmail_tokens (user_id, encrypted_token, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                encrypted_token = excluded.encrypted_token,
                updated_at = excluded.updated_at
            """,
            (owner, encrypted_token, now, now),
        )


def get_gmail_token(user_id: str) -> str | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT encrypted_token FROM gmail_tokens WHERE user_id = ?",
            (str(user_id or ""),),
        ).fetchone()
    return row["encrypted_token"] if row else None


def delete_gmail_token(user_id: str) -> bool:
    init_db()
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM gmail_tokens WHERE user_id = ?", (str(user_id or ""),)
        )
    return bool(cursor.rowcount)


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------

def _summary_row(row: dict) -> dict:
    return {
        "id": row["id"],
        "subject": row["subject"],
        "sender": row["sender"],
        "source": row["source"],
        "category": row["category"],
        "urgency": row["urgency"],
        "tldr": row["tldr"],
        "action_items": _json(row["action_items"], []),
        "deadlines": _json(row["deadlines"], []),
        "tags": _json(row["tags"], []),
        "body": row["body"],
        "mode": row["mode"],
        "created_at": row["created_at"],
    }


def create_summary(data: dict, user_id: str = "") -> dict:
    init_db()
    record = {
        "id": new_id("sum_"),
        "user_id": str(user_id or ""),
        "subject": (data.get("subject") or "Untitled notice").strip()[:300],
        "sender": (data.get("sender") or "").strip()[:300],
        "source": (data.get("source") or "paste").strip()[:40],
        "category": (data.get("category") or "General").strip()[:60],
        "urgency": (data.get("urgency") or "normal").strip()[:20],
        "tldr": data.get("tldr") or "",
        "action_items": _dumps(data.get("action_items") or []),
        "deadlines": _dumps(data.get("deadlines") or []),
        "tags": _dumps(data.get("tags") or []),
        "body": (data.get("body") or "")[:20000],
        "mode": (data.get("mode") or "heuristic")[:20],
        "created_at": utcnow(),
    }
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO summaries (
                id, user_id, subject, sender, source, category, urgency, tldr,
                action_items, deadlines, tags, body, mode, created_at
            ) VALUES (
                :id, :user_id, :subject, :sender, :source, :category, :urgency, :tldr,
                :action_items, :deadlines, :tags, :body, :mode, :created_at
            )
            """,
            record,
        )
    return get_summary(record["id"], user_id) or record


def get_summary(summary_id: str, user_id: str = "") -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM summaries WHERE id = ? AND user_id = ?",
            (summary_id, str(user_id or "")),
        ).fetchone()
    return _summary_row(dict(row)) if row else None


def list_summaries(limit: int = 50, query: str = "", user_id: str = "") -> list[dict]:
    init_db()
    limit = max(1, min(int(limit or 50), 200))
    sql = "SELECT * FROM summaries WHERE user_id = ?"
    params: list = [str(user_id or "")]
    if query:
        sql += " AND (subject LIKE ? OR tldr LIKE ? OR body LIKE ?)"
        needle = f"%{query}%"
        params.extend([needle, needle, needle])
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    with get_connection() as connection:
        rows = connection.execute(sql, params).fetchall()
    return [_summary_row(dict(row)) for row in rows]


def delete_summary(summary_id: str, user_id: str = "") -> bool:
    init_db()
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM summaries WHERE id = ? AND user_id = ?",
            (summary_id, str(user_id or "")),
        )
    return bool(cursor.rowcount)

# ---------------------------------------------------------------------------
# Gmail processing and alerts
# ---------------------------------------------------------------------------

def _gmail_message_row(row: dict) -> dict:
    item = dict(row)
    item["action_items"] = _json(item.get("action_items"), [])
    item["deadlines"] = _json(item.get("deadlines"), [])
    return item


def get_gmail_processed_message(message_id: str, user_id: str = ""):
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT * FROM gmail_processed_messages
            WHERE message_id = ? AND user_id = ?
            """,
            (message_id, str(user_id or "")),
        ).fetchone()
    return _gmail_message_row(dict(row)) if row else None


def save_gmail_processed_message(data: dict, user_id: str = "") -> dict:
    init_db()

    message_id = str(data.get("message_id") or "").strip()
    owner = str(user_id or "")
    if not message_id:
        raise ValueError("Gmail message ID is required.")
    if not owner:
        raise ValueError("A signed-in user is required to save Gmail results.")

    now = utcnow()

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO gmail_processed_messages (
                user_id, message_id, thread_id, subject, sender, message_date,
                category, urgency, importance, tldr, action_items,
                deadlines, summary_id, task_id, alert_status, analysed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, message_id) DO UPDATE SET
                thread_id = excluded.thread_id,
                subject = excluded.subject,
                sender = excluded.sender,
                message_date = excluded.message_date,
                category = excluded.category,
                urgency = excluded.urgency,
                importance = excluded.importance,
                tldr = excluded.tldr,
                action_items = excluded.action_items,
                deadlines = excluded.deadlines,
                summary_id = excluded.summary_id,
                task_id = excluded.task_id,
                analysed_at = excluded.analysed_at
            """,
            (
                owner,
                message_id,
                data.get("thread_id", ""),
                data.get("subject", ""),
                data.get("sender", ""),
                data.get("message_date", ""),
                data.get("category", "General"),
                data.get("urgency", "normal"),
                int(data.get("importance", 0)),
                data.get("tldr", ""),
                _dumps(data.get("action_items", [])),
                _dumps(data.get("deadlines", [])),
                data.get("summary_id", ""),
                data.get("task_id", ""),
                data.get("alert_status", "open"),
                now,
            )
        )

        row = connection.execute(
            """
            SELECT * FROM gmail_processed_messages
            WHERE user_id = ? AND message_id = ?
            """,
            (owner, message_id),
        ).fetchone()

    return _gmail_message_row(dict(row))


def list_gmail_processed_messages(limit: int = 50, user_id: str = "") -> list:
    init_db()
    limit = max(1, min(int(limit), 200))

    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT * FROM gmail_processed_messages
            WHERE user_id = ?
            ORDER BY importance DESC, analysed_at DESC
            LIMIT ?
            """,
            (str(user_id or ""), limit),
        ).fetchall()

    return [_gmail_message_row(dict(row)) for row in rows]


def update_gmail_alert_status(message_id: str, status: str, user_id: str = "") -> bool:
    init_db()

    if status not in {"open", "handled"}:
        raise ValueError("Invalid Gmail alert status.")

    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE gmail_processed_messages
            SET alert_status = ?
            WHERE message_id = ? AND user_id = ?
            """,
            (status, message_id, str(user_id or "")),
        )

    return bool(cursor.rowcount)


# ---------------------------------------------------------------------------
# Watched social posts
# ---------------------------------------------------------------------------

def record_social_posts(items, *, seed_baseline: bool = False) -> int:
    """Store seen posts and return how many produced a new alert.

    The first successful poll seeds a baseline as already read, so an initial
    deployment never floods the dashboard with older posts.
    """

    init_db()
    now = utcnow()

    with get_connection() as connection:
        existing = connection.execute(
            "SELECT COUNT(*) AS total FROM social_posts"
        ).fetchone()["total"]
        baseline = bool(seed_baseline and not existing)
        new_alerts = 0

        for item in items or []:
            if not isinstance(item, dict):
                continue
            key = str(
                item.get("id") or item.get("link") or item.get("title") or ""
            ).strip()
            if not key:
                continue
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO social_posts (
                    item_key, title, link, source, published_at, first_seen_at, read_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    str(item.get("title") or "")[:500],
                    str(item.get("link") or ""),
                    str(item.get("source") or "")[:120],
                    str(item.get("published_at") or ""),
                    now,
                    now if baseline else "",
                ),
            )
            if not baseline:
                new_alerts += cursor.rowcount or 0

    return new_alerts


def list_social_alerts(limit: int = 10) -> list[dict]:
    init_db()
    limit = max(1, min(int(limit), 50))
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT item_key, title, link, source, published_at, first_seen_at
            FROM social_posts
            WHERE read_at = ''
            ORDER BY first_seen_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_latest_social_post() -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT item_key, title, link, source, published_at, first_seen_at
            FROM social_posts
            ORDER BY published_at DESC, first_seen_at DESC
            LIMIT 1
            """
        ).fetchone()
    return dict(row) if row else None


def count_unread_social_alerts() -> int:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT COUNT(*) AS total FROM social_posts WHERE read_at = ''"
        ).fetchone()
    return int(row["total"] or 0)


def mark_social_alerts_read(item_keys=None) -> int:
    init_db()
    keys = []
    if item_keys is not None:
        for key in item_keys if isinstance(item_keys, (list, tuple, set)) else [item_keys]:
            cleaned = str(key or "").strip()
            if cleaned:
                keys.append(cleaned)
        if not keys:
            return 0

    with get_connection() as connection:
        if keys:
            placeholders = ",".join("?" for _ in keys)
            cursor = connection.execute(
                f"UPDATE social_posts SET read_at = ? "
                f"WHERE read_at = '' AND item_key IN ({placeholders})",
                (utcnow(), *keys),
            )
        else:
            cursor = connection.execute(
                "UPDATE social_posts SET read_at = ? WHERE read_at = ''",
                (utcnow(),),
            )
    return cursor.rowcount or 0


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------

TASK_PRIORITIES = {"low", "medium", "high", "urgent"}
TASK_STATUSES = {"todo", "doing", "done"}


def _task_row(row: dict) -> dict:
    item = dict(row)
    item["tags"] = _json(item.get("tags"), [])
    item["overdue"] = bool(
        item.get("due_date")
        and item.get("status") != "done"
        and item["due_date"] < today().isoformat()
    )
    return item


def create_task(data: dict, user_id: str = "") -> dict:
    init_db()
    now = utcnow()
    priority = (data.get("priority") or "medium").lower()
    status = (data.get("status") or "todo").lower()
    record = {
        "id": new_id("task_"),
        "user_id": str(user_id or ""),
        "title": (data.get("title") or "Untitled task").strip()[:300],
        "notes": (data.get("notes") or "").strip()[:4000],
        "due_date": (data.get("due_date") or "").strip()[:32],
        "priority": priority if priority in TASK_PRIORITIES else "medium",
        "status": status if status in TASK_STATUSES else "todo",
        "tags": _dumps(data.get("tags") or []),
        "source_type": (data.get("source_type") or "manual")[:40],
        "source_id": (data.get("source_id") or "")[:80],
        "created_at": now,
        "updated_at": now,
        "completed_at": now if status == "done" else "",
    }
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO tasks (
                id, user_id, title, notes, due_date, priority, status, tags,
                source_type, source_id, created_at, updated_at, completed_at
            ) VALUES (
                :id, :user_id, :title, :notes, :due_date, :priority, :status, :tags,
                :source_type, :source_id, :created_at, :updated_at, :completed_at
            )
            """,
            record,
        )
    return get_task(record["id"], user_id) or record


def get_task(task_id: str, user_id: str = "") -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM tasks WHERE id = ? AND user_id = ?",
            (task_id, str(user_id or "")),
        ).fetchone()
    return _task_row(dict(row)) if row else None


def get_task_by_source(source_type: str, source_id: str, user_id: str = "") -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT * FROM tasks
            WHERE source_type = ? AND source_id = ? AND user_id = ?
            LIMIT 1
            """,
            (source_type, source_id, str(user_id or "")),
        ).fetchone()

    return _task_row(dict(row)) if row else None


def list_tasks(status: str = "", priority: str = "", query: str = "", user_id: str = "") -> list[dict]:
    init_db()
    clauses = ["user_id = ?"]
    params: list = [str(user_id or "")]
    if status and status in TASK_STATUSES:
        clauses.append("status = ?")
        params.append(status)
    if priority and priority in TASK_PRIORITIES:
        clauses.append("priority = ?")
        params.append(priority)
    if query:
        clauses.append("(title LIKE ? OR notes LIKE ?)")
        params.extend([f"%{query}%", f"%{query}%"])
    sql = "SELECT * FROM tasks WHERE " + " AND ".join(clauses)
    sql += (
        " ORDER BY CASE status WHEN 'done' THEN 2 WHEN 'doing' THEN 1 ELSE 0 END,"
        " CASE WHEN due_date = '' THEN 1 ELSE 0 END, due_date ASC,"
        " CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1"
        " WHEN 'medium' THEN 2 ELSE 3 END, created_at DESC"
    )
    with get_connection() as connection:
        rows = connection.execute(sql, params).fetchall()
    return [_task_row(dict(row)) for row in rows]


def update_task(task_id: str, patch: dict, user_id: str = "") -> dict | None:
    init_db()
    existing = get_task(task_id, user_id)
    if not existing:
        return None
    updates: dict[str, str] = {}
    if "title" in patch and str(patch["title"]).strip():
        updates["title"] = str(patch["title"]).strip()[:300]
    if "notes" in patch:
        updates["notes"] = str(patch["notes"] or "")[:4000]
    if "due_date" in patch:
        updates["due_date"] = str(patch["due_date"] or "")[:32]
    if "priority" in patch:
        priority = str(patch["priority"]).lower()
        if priority in TASK_PRIORITIES:
            updates["priority"] = priority
    if "status" in patch:
        status = str(patch["status"]).lower()
        if status in TASK_STATUSES:
            updates["status"] = status
            updates["completed_at"] = utcnow() if status == "done" else ""
    if "tags" in patch:
        updates["tags"] = _dumps(patch["tags"] or [])
    if not updates:
        return existing
    updates["updated_at"] = utcnow()
    assignments = ", ".join(f"{key} = :{key}" for key in updates)
    updates["id"] = task_id
    updates["user_id"] = str(user_id or "")
    with get_connection() as connection:
        connection.execute(
            f"UPDATE tasks SET {assignments} WHERE id = :id AND user_id = :user_id",
            updates,
        )
    return get_task(task_id, user_id)


def delete_task(task_id: str, user_id: str = "") -> bool:
    init_db()
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM tasks WHERE id = ? AND user_id = ?",
            (task_id, str(user_id or "")),
        )
    return bool(cursor.rowcount)


# ---------------------------------------------------------------------------
# Academic vault
# ---------------------------------------------------------------------------

def _vault_row(row: dict) -> dict:
    item = dict(row)
    item["tags"] = _json(item.get("tags"), [])
    item["starred"] = bool(item.get("starred"))
    return item


def create_resource(data: dict, user_id: str | None = None) -> dict:
    init_db()
    now = utcnow()
    record = {
        "id": new_id("res_"),
        "user_id": str(user_id) if user_id else None,
        "title": (data.get("title") or "Untitled resource").strip()[:300],
        "subject": (data.get("subject") or "General").strip()[:80],
        "branch": (data.get("branch") or "All").strip()[:80],
        "type": (data.get("type") or "link").strip()[:32],
        "url": (data.get("url") or "").strip()[:1200],
        "description": (data.get("description") or "").strip()[:2000],
        "tags": _dumps(data.get("tags") or []),
        "starred": 1 if data.get("starred") else 0,
        "created_at": now,
        "updated_at": now,
    }
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO vault (
                id, user_id, title, subject, branch, type, url, description,
                tags, starred, created_at, updated_at
            ) VALUES (
                :id, :user_id, :title, :subject, :branch, :type, :url, :description,
                :tags, :starred, :created_at, :updated_at
            )
            """,
            record,
        )
    return get_resource(record["id"], str(user_id or "")) or record


def get_resource(resource_id: str, user_id: str = "", include_shared: bool = False) -> dict | None:
    init_db()
    owner = str(user_id or "")
    sql = "SELECT * FROM vault WHERE id = ?"
    params: list = [resource_id]
    if include_shared:
        sql += " AND (user_id = ? OR user_id IS NULL)"
        params.append(owner)
    else:
        sql += " AND user_id = ?"
        params.append(owner)
    with get_connection() as connection:
        row = connection.execute(sql, params).fetchone()
    return _vault_row(dict(row)) if row else None


def list_resources(
    subject: str = "",
    branch: str = "",
    type_filter: str = "",
    query: str = "",
    user_id: str = "",
) -> list[dict]:
    init_db()
    clauses = ["(user_id = ? OR user_id IS NULL)"]
    params: list = [str(user_id or "")]
    if subject:
        clauses.append("subject = ?")
        params.append(subject)
    if branch and branch != "All":
        clauses.append("(branch = ? OR branch = 'All')")
        params.append(branch)
    if type_filter:
        clauses.append("type = ?")
        params.append(type_filter)
    if query:
        needle = f"%{query}%"
        clauses.append(
            "(title LIKE ? OR description LIKE ? OR subject LIKE ? OR tags LIKE ?)"
        )
        params.extend([needle, needle, needle, needle])
    sql = "SELECT * FROM vault WHERE " + " AND ".join(clauses)
    sql += " ORDER BY starred DESC, updated_at DESC"
    with get_connection() as connection:
        rows = connection.execute(sql, params).fetchall()
    return [_vault_row(dict(row)) for row in rows]


def update_resource(resource_id: str, patch: dict, user_id: str = "") -> dict | None:
    init_db()
    existing = get_resource(resource_id, user_id)
    if not existing:
        return None
    updates: dict[str, str | int] = {}
    for field, limit in (
        ("title", 300),
        ("subject", 80),
        ("branch", 80),
        ("type", 32),
        ("url", 1200),
        ("description", 2000),
    ):
        if field in patch:
            updates[field] = str(patch.get(field) or "")[:limit]
    if "tags" in patch:
        updates["tags"] = _dumps(patch.get("tags") or [])
    if "starred" in patch:
        updates["starred"] = 1 if patch.get("starred") else 0
    if not updates:
        return existing
    updates["updated_at"] = utcnow()
    assignments = ", ".join(f"{key} = :{key}" for key in updates)
    updates["id"] = resource_id
    updates["user_id"] = str(user_id or "")
    with get_connection() as connection:
        connection.execute(
            f"UPDATE vault SET {assignments} WHERE id = :id AND user_id = :user_id",
            updates,
        )
    return get_resource(resource_id, user_id)


def delete_resource(resource_id: str, user_id: str = "") -> bool:
    init_db()
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM vault WHERE id = ? AND user_id = ?",
            (resource_id, str(user_id or "")),
        )
    return bool(cursor.rowcount)


# ---------------------------------------------------------------------------
# Bookmarks
# ---------------------------------------------------------------------------

def _bookmark_row(row: dict) -> dict:
    item = dict(row)
    item["payload"] = _json(item.get("payload"), {})
    return item


def toggle_bookmark(data: dict, user_id: str = "") -> dict:
    """Create a bookmark, or remove it when the same item is already saved."""
    init_db()
    owner = str(user_id or "")
    item_key = str(data.get("item_key") or "").strip()[:400]
    if not item_key:
        raise ValueError("item_key is required")
    existing = get_bookmark_by_key(item_key, owner)
    if existing:
        delete_bookmark(existing["id"], owner)
        return {"saved": False, "bookmark": None}
    record = {
        "id": new_id("bm_"),
        "user_id": owner,
        "item_key": item_key,
        "type": (data.get("type") or "item")[:40],
        "title": (data.get("title") or "")[:300],
        "subtitle": (data.get("subtitle") or "")[:300],
        "url": (data.get("url") or "")[:1200],
        "payload": _dumps(data.get("payload") or {}),
        "created_at": utcnow(),
    }
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO bookmarks (
                id, user_id, item_key, type, title, subtitle, url, payload, created_at
            ) VALUES (
                :id, :user_id, :item_key, :type, :title, :subtitle, :url, :payload, :created_at
            )
            """,
            record,
        )
    return {"saved": True, "bookmark": get_bookmark(record["id"], owner)}


def get_bookmark(bookmark_id: str, user_id: str = "") -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM bookmarks WHERE id = ? AND user_id = ?",
            (bookmark_id, str(user_id or "")),
        ).fetchone()
    return _bookmark_row(dict(row)) if row else None


def get_bookmark_by_key(item_key: str, user_id: str = "") -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM bookmarks WHERE item_key = ? AND user_id = ?",
            (item_key, str(user_id or "")),
        ).fetchone()
    return _bookmark_row(dict(row)) if row else None


def list_bookmarks(type_filter: str = "", query: str = "", user_id: str = "") -> list[dict]:
    init_db()
    clauses = ["user_id = ?"]
    params: list = [str(user_id or "")]
    if type_filter:
        clauses.append("type = ?")
        params.append(type_filter)
    if query:
        needle = f"%{query}%"
        clauses.append("(title LIKE ? OR subtitle LIKE ?)")
        params.extend([needle, needle])
    sql = "SELECT * FROM bookmarks WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_at DESC"
    with get_connection() as connection:
        rows = connection.execute(sql, params).fetchall()
    return [_bookmark_row(dict(row)) for row in rows]


def delete_bookmark(bookmark_id: str, user_id: str = "") -> bool:
    init_db()
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM bookmarks WHERE id = ? AND user_id = ?",
            (bookmark_id, str(user_id or "")),
        )
    return bool(cursor.rowcount)


# ---------------------------------------------------------------------------
# Opportunities
# ---------------------------------------------------------------------------

def _opportunity_row(row: dict) -> dict:
    item = dict(row)
    item["tags"] = _json(item.get("tags"), [])
    item["verified"] = bool(item.get("verified"))
    item["deadline_passed"] = bool(
        item.get("deadline") and item["deadline"] < today().isoformat()
    )
    item["is_live"] = bool(item.get("source") and item.get("source") != "curated")
    return item


def upsert_opportunity(data: dict) -> dict:
    init_db()
    record = {
        "id": data.get("id") or new_id("opp_"),
        "title": (data.get("title") or "")[:300],
        "organizer": (data.get("organizer") or "")[:200],
        "description": (data.get("description") or "")[:2000],
        "why": (data.get("why") or "")[:1200],
        "track": (data.get("track") or "Hackathon")[:60],
        "mode": (data.get("mode") or "Online")[:40],
        "location": (data.get("location") or "")[:200],
        "deadline": (data.get("deadline") or "")[:32],
        "starts_at": (data.get("starts_at") or "")[:32],
        "ends_at": (data.get("ends_at") or "")[:32],
        "date_label": (data.get("date_label") or "")[:120],
        "prize": (data.get("prize") or "")[:200],
        "perks": (data.get("perks") or "")[:400],
        "url": (data.get("url") or "")[:1200],
        "source_url": (data.get("source_url") or "")[:1200],
        "poster_url": (data.get("poster_url") or "")[:1200],
        "verified": 1 if data.get("verified") else 0,
        "fetched_at": (data.get("fetched_at") or utcnow())[:32],
        "last_seen_at": (data.get("last_seen_at") or utcnow())[:32],
        "tags": _dumps(data.get("tags") or []),
        "recurrence_days": int(data.get("recurrence_days") or 365),
        "source": (data.get("source") or "curated")[:40],
        "created_at": utcnow(),
    }
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO opportunities (
                id, title, organizer, description, why, track, mode, location,
                deadline, starts_at, ends_at, date_label, prize, perks, url,
                source_url, poster_url, verified, fetched_at, last_seen_at,
                tags, recurrence_days, source, created_at
            ) VALUES (
                :id, :title, :organizer, :description, :why, :track, :mode, :location,
                :deadline, :starts_at, :ends_at, :date_label, :prize, :perks, :url,
                :source_url, :poster_url, :verified, :fetched_at, :last_seen_at,
                :tags, :recurrence_days, :source, :created_at
            )
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                organizer = excluded.organizer,
                description = excluded.description,
                why = excluded.why,
                track = excluded.track,
                mode = excluded.mode,
                location = excluded.location,
                deadline = excluded.deadline,
                starts_at = excluded.starts_at,
                ends_at = excluded.ends_at,
                date_label = excluded.date_label,
                prize = excluded.prize,
                perks = excluded.perks,
                url = excluded.url,
                source_url = excluded.source_url,
                poster_url = excluded.poster_url,
                verified = excluded.verified,
                fetched_at = excluded.fetched_at,
                last_seen_at = excluded.last_seen_at,
                tags = excluded.tags,
                recurrence_days = excluded.recurrence_days,
                source = excluded.source
            """,
            record,
        )
    return get_opportunity(record["id"]) or record


def get_opportunity(opportunity_id: str) -> dict | None:
    init_db()
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM opportunities WHERE id = ?", (opportunity_id,)
        ).fetchone()
    return _opportunity_row(dict(row)) if row else None


def list_opportunities(
    track: str = "",
    mode: str = "",
    deadline_window: str = "",
    query: str = "",
) -> list[dict]:
    init_db()
    clauses = ["1 = 1"]
    params: list = []
    if track and track != "All":
        clauses.append("track = ?")
        params.append(track)
    if mode and mode != "All":
        clauses.append("mode = ?")
        params.append(mode)
    if query:
        needle = f"%{query}%"
        clauses.append(
            "(title LIKE ? OR organizer LIKE ? OR description LIKE ? OR tags LIKE ?)"
        )
        params.extend([needle, needle, needle, needle])
    if deadline_window == "7":
        clauses.append("deadline != '' AND deadline <= ?")
        params.append((today() + timedelta(days=7)).isoformat())
    elif deadline_window == "30":
        clauses.append("deadline != '' AND deadline <= ?")
        params.append((today() + timedelta(days=30)).isoformat())
    elif deadline_window == "open":
        clauses.append("(deadline = '' OR deadline >= ?)")
        params.append(today().isoformat())
    sql = (
        "SELECT * FROM opportunities WHERE "
        + " AND ".join(clauses)
        + " ORDER BY CASE WHEN source = 'curated' THEN 2 "
        "WHEN deadline = '' THEN 1 ELSE 0 END,"
        " deadline ASC, title ASC"
    )
    with get_connection() as connection:
        rows = connection.execute(sql, params).fetchall()
    return [_opportunity_row(dict(row)) for row in rows]


def count_opportunities() -> int:
    init_db()
    with get_connection() as connection:
        row = connection.execute("SELECT COUNT(*) AS total FROM opportunities").fetchone()
    return int(row["total"] if row else 0)


def prune_events(source: str, seen_ids: list[str]) -> int:
    """Delete live events from one source that were absent from the last fetch.

    Only call this when that source actually answered successfully; otherwise a
    temporary outage would erase a good cached list.
    """
    init_db()
    source = (source or "").strip()
    if not source or source == "curated":
        return 0
    seen_ids = [str(item) for item in seen_ids if item]
    with get_connection() as connection:
        if not seen_ids:
            cursor = connection.execute(
                "DELETE FROM opportunities WHERE source = ?", (source,)
            )
        else:
            placeholders = ",".join("?" for _ in seen_ids)
            cursor = connection.execute(
                f"DELETE FROM opportunities WHERE source = ? "
                f"AND id NOT IN ({placeholders})",
                [source, *seen_ids],
            )
    return cursor.rowcount or 0


def prune_expired_events(today_iso: str | None = None) -> int:
    """Remove live events whose end date is already in the past."""
    init_db()
    cutoff = (today_iso or today().isoformat())[:10]
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM opportunities WHERE source != 'curated' "
            "AND ends_at != '' AND substr(ends_at, 1, 10) < ?",
            (cutoff,),
        )
    return cursor.rowcount or 0


# ---------------------------------------------------------------------------
# News seen history (prevents repeating yesterday's stories)
# ---------------------------------------------------------------------------

def get_news_seen(keys: list[str], user_id: str = "") -> dict[str, dict]:
    """Return seen metadata for the supplied canonical news keys."""
    init_db()
    keys = [str(key) for key in keys if key]
    if not keys:
        return {}
    result: dict[str, dict] = {}
    owner = str(user_id or "")
    with get_connection() as connection:
        for start in range(0, len(keys), 400):
            chunk = keys[start : start + 400]
            placeholders = ",".join("?" for _ in chunk)
            rows = connection.execute(
                f"SELECT item_key, first_seen_date, last_shown_date, times_shown "
                f"FROM news_seen WHERE user_id = ? AND item_key IN ({placeholders})",
                (owner, *chunk),
            ).fetchall()
            for row in rows:
                result[row["item_key"]] = dict(row)
    return result


def record_news_seen(items: list[dict], user_id: str = "") -> int:
    """Mark the supplied articles as shown today (idempotent per key)."""
    init_db()
    if not items:
        return 0
    now = utcnow()
    day = today().isoformat()
    owner = str(user_id or "")
    recorded = 0
    with get_connection() as connection:
        for item in items:
            key = str(item.get("item_key") or item.get("id") or "").strip()
            if not key:
                continue
            title = str(item.get("title") or "")[:300]
            connection.execute(
                """
                INSERT INTO news_seen (
                    user_id, item_key, title, first_seen_at, first_seen_date,
                    last_shown_at, last_shown_date, times_shown
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(user_id, item_key) DO UPDATE SET
                    title = excluded.title,
                    last_shown_at = excluded.last_shown_at,
                    last_shown_date = excluded.last_shown_date,
                    times_shown = news_seen.times_shown + 1
                """,
                (owner, key, title, now, day, now, day),
            )
            recorded += 1
    return recorded


def recent_news_titles(days: int = 2, limit: int = 8, user_id: str = "") -> list[dict]:
    """Return headlines surfaced recently so a briefing can avoid repeating them."""
    init_db()
    cutoff = (today() - timedelta(days=max(1, int(days)))).isoformat()
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT title, first_seen_date, last_shown_date FROM news_seen "
            "WHERE user_id = ? AND last_shown_date >= ? "
            "ORDER BY last_shown_date DESC, times_shown DESC, title ASC LIMIT ?",
            (str(user_id or ""), cutoff, max(1, int(limit))),
        ).fetchall()
    return [dict(row) for row in rows]


def prune_news_seen(days: int = 30, user_id: str = "") -> int:
    """Drop history older than the retention window."""
    init_db()
    cutoff = (today() - timedelta(days=max(1, int(days)))).isoformat()
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM news_seen WHERE user_id = ? AND last_shown_date < ?",
            (str(user_id or ""), cutoff),
        )
    return cursor.rowcount or 0


# ---------------------------------------------------------------------------
# Aggregates
# ---------------------------------------------------------------------------

def get_stats(user_id: str = "") -> dict:
    init_db()
    today_iso = today().isoformat()
    week_ahead = (today() + timedelta(days=7)).isoformat()
    owner = str(user_id or "")
    with get_connection() as connection:
        tasks_open = connection.execute(
            "SELECT COUNT(*) AS total FROM tasks WHERE user_id = ? AND status != 'done'",
            (owner,),
        ).fetchone()["total"]
        tasks_done = connection.execute(
            "SELECT COUNT(*) AS total FROM tasks WHERE user_id = ? AND status = 'done'",
            (owner,),
        ).fetchone()["total"]
        due_week = connection.execute(
            "SELECT COUNT(*) AS total FROM tasks WHERE user_id = ? AND status != 'done'"
            " AND due_date != '' AND due_date <= ?",
            (owner, week_ahead),
        ).fetchone()["total"]
        overdue = connection.execute(
            "SELECT COUNT(*) AS total FROM tasks WHERE user_id = ? AND status != 'done'"
            " AND due_date != '' AND due_date < ?",
            (owner, today_iso),
        ).fetchone()["total"]
        summaries = connection.execute(
            "SELECT COUNT(*) AS total FROM summaries WHERE user_id = ?", (owner,)
        ).fetchone()["total"]
        bookmarks = connection.execute(
            "SELECT COUNT(*) AS total FROM bookmarks WHERE user_id = ?", (owner,)
        ).fetchone()["total"]
        vault = connection.execute(
            "SELECT COUNT(*) AS total FROM vault WHERE user_id = ?", (owner,)
        ).fetchone()["total"]
        starred = connection.execute(
            "SELECT COUNT(*) AS total FROM vault WHERE user_id = ? AND starred = 1",
            (owner,),
        ).fetchone()["total"]
        events_live = connection.execute(
            "SELECT COUNT(*) AS total FROM opportunities "
            "WHERE source != 'curated' AND source != ''"
        ).fetchone()["total"]
    return {
        "tasks_open": tasks_open,
        "tasks_done": tasks_done,
        "due_week": due_week,
        "overdue": overdue,
        "summaries": summaries,
        "bookmarks": bookmarks,
        "vault": vault,
        "starred": starred,
        "opportunities": count_opportunities(),
        "events_live": events_live,
        "social_alerts": count_unread_social_alerts(),
        "streak": min(7, tasks_done) or 1,
    }


def search_all(query: str, limit: int = 8, user_id: str = "") -> dict:
    """Lightweight cross-module search used by the command palette."""
    query = (query or "").strip()
    if not query:
        return {"tasks": [], "summaries": [], "vault": [], "opportunities": [], "bookmarks": []}
    return {
        "tasks": list_tasks(query=query, user_id=user_id)[:limit],
        "summaries": list_summaries(limit=limit, query=query, user_id=user_id),
        "vault": list_resources(query=query, user_id=user_id)[:limit],
        "opportunities": list_opportunities(query=query)[:limit],
        "bookmarks": list_bookmarks(query=query, user_id=user_id)[:limit],
    }
