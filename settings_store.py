import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()

DEFAULT_SETTINGS: dict[str, Any] = {
    "language": "auto", "voice": "warm", "speed": 1.0,
    "tone": "empathetic", "length": "short", "instructions": "",
}
VOICE_SPEAKERS = {"warm": "suhani", "bright": "simran", "calm": "ishita", "clear": "shreya"}
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DATABASE_PATH = Path(os.environ.get("ARIA_DATABASE_PATH", "data/aria.db"))

class HybridRow(dict):
    """Dict-style database row that also supports SQLite's row[0] convention."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)

def _hybrid_row(cursor):
    names = [column.name for column in cursor.description]
    return HybridRow(zip(names, row) for row in cursor.fetchall())

def _translate_sql(sql: str) -> str:
    # Existing stores use SQLite qmark and named (:field) parameters.
    sql = re.sub(r":([A-Za-z_][A-Za-z0-9_]*)", r"%(\1)s", sql)
    return sql.replace("?", "%s")

class PostgresConnection:
    def __init__(self, connection):
        self._connection = connection
    def execute(self, sql, params=None):
        return self._connection.execute(_translate_sql(sql), params or ())
    def executemany(self, sql, params):
        return self._connection.cursor().executemany(_translate_sql(sql), params)
    def close(self):
        self._connection.close()
    def __enter__(self):
        self._connection.__enter__()
        return self
    def __exit__(self, exc_type, exc, tb):
        return self._connection.__exit__(exc_type, exc, tb)

class DatabaseIntegrityError(Exception):
    """Unique/constraint violation from either supported database."""


def is_postgres() -> bool:
    return bool(DATABASE_URL)


def connect_database():
    if DATABASE_URL:
        try:
            import psycopg
            from psycopg.rows import class_row
        except ImportError as exc:
            raise RuntimeError("PostgreSQL support is missing. Install the project requirements.") from exc
        try:
            connection = psycopg.connect(DATABASE_URL, sslmode=os.getenv("ARIA_DB_SSLMODE", "require"), row_factory=class_row(HybridRow))
            return PostgresConnection(connection)
        except Exception as exc:
            raise RuntimeError("Could not connect to PostgreSQL. Check DATABASE_URL and Supabase network settings.") from exc
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def integrity_error_types():
    types = [sqlite3.IntegrityError]
    if DATABASE_URL:
        try:
            import psycopg
            types.append(psycopg.IntegrityError)
        except ImportError:
            pass
    return tuple(types)


def initialize_settings() -> None:
    with closing(connect_database()) as connection, connection:
        connection.execute("CREATE TABLE IF NOT EXISTS aria_settings (id INTEGER PRIMARY KEY CHECK (id = 1), value TEXT NOT NULL)")
        if DATABASE_URL:
            connection.execute("INSERT INTO aria_settings (id, value) VALUES (1, ?) ON CONFLICT (id) DO NOTHING", (json.dumps(DEFAULT_SETTINGS),))
        else:
            connection.execute("INSERT OR IGNORE INTO aria_settings (id, value) VALUES (1, ?)", (json.dumps(DEFAULT_SETTINGS),))


def load_settings() -> dict[str, Any]:
    initialize_settings()
    with closing(connect_database()) as connection:
        row = connection.execute("SELECT value FROM aria_settings WHERE id = 1").fetchone()
    if row is None:
        raise RuntimeError("Aria settings are missing from the database.")
    return json.loads(row["value"])


def save_settings(settings: dict[str, Any]) -> None:
    initialize_settings()
    with closing(connect_database()) as connection, connection:
        connection.execute("UPDATE aria_settings SET value = ? WHERE id = 1", (json.dumps(settings),))
