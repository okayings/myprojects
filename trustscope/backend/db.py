"""SQLite schema, connection handling and audit recording."""
import logging
import sqlite3
from contextlib import closing
from flask import current_app, has_app_context
from werkzeug.security import generate_password_hash

from .config import load_settings

logger = logging.getLogger(__name__)


def get_db_connection(path=None):
    if path is None:
        path = current_app.config["DB_PATH"] if has_app_context() else load_settings().db_path
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def initialize_database(path, initial_password):
    """Create missing schema and upgrade pre-password users without deleting records."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(get_db_connection(path)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                department TEXT NOT NULL,
                base_score INTEGER NOT NULL,
                mfa_secret TEXT,
                password_hash TEXT DEFAULT ''
            )
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        if "password_hash" not in columns:
            conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT DEFAULT ''")
        if conn.execute("SELECT 1 FROM users WHERE COALESCE(password_hash, '') = '' LIMIT 1").fetchone():
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE COALESCE(password_hash, '') = ''",
                (generate_password_hash(initial_password),),
            )
            logger.warning("Legacy users without a password were initialized using the configured initial password.")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME DEFAULT (datetime('now', 'localtime')),
                user_id TEXT,
                action TEXT,
                detail TEXT,
                ip_address TEXT
            )
        """)
        has_matrix = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ahp_matrix_config'"
        ).fetchone()
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ahp_matrix_config (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                factor_row TEXT NOT NULL,
                factor_col TEXT NOT NULL,
                weight_value REAL NOT NULL
            )
        """)
        if not has_matrix:
            conn.executemany(
                "INSERT INTO ahp_matrix_config(factor_row, factor_col, weight_value) VALUES (?, ?, ?)",
                [("role", "dept", 3), ("role", "history", 5), ("dept", "history", 2)],
            )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS attribute_scores_config (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                attribute_type TEXT NOT NULL,
                attribute_value TEXT NOT NULL,
                score INTEGER NOT NULL
            )
        """)


def record_audit(user_id, action, detail, ip_address):
    try:
        with closing(get_db_connection()) as conn, conn:
            conn.execute(
                "INSERT INTO audit_logs (user_id, action, detail, ip_address) VALUES (?, ?, ?, ?)",
                (user_id, action, detail, ip_address),
            )
    except sqlite3.Error:
        logger.exception("Failed to write audit record")
