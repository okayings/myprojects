"""Create or upgrade schema, optionally insert missing legacy sample identities."""
import argparse
from contextlib import closing

from werkzeug.security import generate_password_hash

from backend.config import load_settings
from backend.db import get_db_connection, initialize_database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed-demo", action="store_true", help="Insert missing sample accounts without overwriting existing rows")
    args = parser.parse_args()
    settings = load_settings()
    initialize_database(settings.db_path, settings.initial_password)
    if args.seed_demo:
        password_hash = generate_password_hash(settings.initial_password)
        sample_users = [
            ("user_safe", "admin", "IT", 85),
            ("user_warning", "employee", "HR", 70),
            ("user_danger", "contractor", "Sales", 50),
        ]
        with closing(get_db_connection(settings.db_path)) as conn, conn:
            conn.executemany(
                "INSERT OR IGNORE INTO users (id, role, department, base_score, password_hash) VALUES (?, ?, ?, ?, ?)",
                [(*user, password_hash) for user in sample_users],
            )
    print(f"Database schema ready: {settings.db_path}")


if __name__ == "__main__":
    main()
