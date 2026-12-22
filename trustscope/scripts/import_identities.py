"""Import directory identities from CSV or generate a deterministic synthetic organization."""
import argparse
import csv
import random
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path

from backend.config import load_settings
from backend.db import get_db_connection

FIELDS = ("id", "role", "department", "base_score")
ROLES = ("admin", "employee", "contractor", "pending")
DEPARTMENTS = (
    ("Engineering", 22), ("IT", 13), ("Sales", 12), ("Finance", 10),
    ("Operations", 10), ("Customer Success", 8), ("HR", 6), ("Marketing", 5),
    ("Security", 4), ("Product", 4), ("Legal", 3), ("Procurement", 3),
)


def generate_directory(count, seed):
    rng = random.Random(seed)
    departments, weights = zip(*DEPARTMENTS)
    pending = count * 5 // 100
    contractors = count * 13 // 100
    roles = ["employee"] * (count - pending - contractors) + ["contractor"] * contractors + ["pending"] * pending
    rng.shuffle(roles)
    for index, role in enumerate(roles, 1):
        department = rng.choices(departments, weights=weights, k=1)[0]
        if role == "pending":
            score = 0
        else:
            low, high, mode = (45, 85, 65) if role == "contractor" else (50, 98, 82)
            score = round(rng.triangular(low, high, mode))
        yield (f"SYN-{index:06d}", role, department, score)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or not set(FIELDS).issubset(reader.fieldnames):
            raise ValueError("CSV 必须包含 id, role, department, base_score 列")
        rows = []
        seen = set()
        for line, entry in enumerate(reader, 2):
            uid, role, department = (str(entry.get(field) or "").strip() for field in FIELDS[:3])
            try:
                score = int(entry["base_score"])
            except (TypeError, ValueError):
                raise ValueError(f"第 {line} 行初始分必须为整数") from None
            if (not uid or len(uid) > 64 or any(ord(c) < 32 for c in uid)
                    or role not in ROLES or not department or not 0 <= score <= 100
                    or uid in seen):
                raise ValueError(f"第 {line} 行身份字段无效或 ID 重复")
            seen.add(uid)
            rows.append((uid, role, department, score))
    return rows


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if read_csv(path) != rows:
            raise FileExistsError(f"CSV 已存在且内容不同：{path}")
        return
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(FIELDS)
        writer.writerows(rows)


def backup_database(db_path):
    folder = db_path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"{db_path.stem}-before-identity-import-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    destination = folder / filename
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(destination)) as target:
        source.backup(target)
        if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("数据库备份完整性校验失败")
    return destination


def import_identities(db_path, rows):
    if not db_path.is_file():
        raise FileNotFoundError(f"找不到目标数据库：{db_path}")
    with closing(get_db_connection(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = {row["id"] for row in conn.execute("SELECT id FROM users")}
            pending = [row for row in rows if row[0] not in existing]
            if not pending:
                conn.commit()
                return {"inserted": 0, "skipped": len(rows), "total": len(existing), "backup": None}
            backup = backup_database(db_path)
            # Directory-only records receive no usable password, and are never
            # assigned a shared default credential or fabricated device heartbeat.
            conn.executemany(
                """INSERT INTO users(id, role, department, base_score, mfa_secret, password_hash)
                   VALUES (?, ?, ?, ?, '', '!')""",
                pending,
            )
            conn.execute(
                "INSERT INTO audit_logs(user_id, action, detail, ip_address) VALUES (?, ?, ?, ?)",
                ("directory-import", "身份目录导入", f"批量新增 {len(pending)} 条身份目录记录", "Local operator"),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        return {"inserted": len(pending), "skipped": len(rows) - len(pending), "total": total, "backup": str(backup)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", type=int, metavar="COUNT")
    mode.add_argument("--csv", type=Path)
    parser.add_argument("--seed", type=int, default=20261221)
    parser.add_argument("--output", type=Path, help="生成的 CSV 路径")
    args = parser.parse_args()
    settings = load_settings()
    if args.generate is not None:
        if args.generate < 1:
            parser.error("生成数量必须为正整数")
        rows = list(generate_directory(args.generate, args.seed))
        output = args.output or settings.db_path.parent / f"synthetic-identities-{args.generate}.csv"
        write_csv(output, rows)
        print(f"CSV: {output}")
    else:
        rows = read_csv(args.csv)
    print(import_identities(settings.db_path, rows))
    print("导入源角色分布:", dict(Counter(row[1] for row in rows)))


if __name__ == "__main__":
    main()
