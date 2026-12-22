"""Check recalled memory versions against the local authoritative ledger."""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .delegation_store import fingerprint
from .memos_backend import MemosConfig


def recalled_versions(tasks, project, run_id):
    sources = tasks.objects(project, run_id, "source")
    ids = sorted(key for key, value in sources.items() if value["metadata"].get("kind") == "memory")
    if not ids:
        return {}
    pinned = tasks.objects(project, run_id, "memory-dependency")
    return {key: pinned.get(key, {}).get("content", {}).get("checksum") for key in ids}


def configured_authority(config):
    if isinstance(config, MemosConfig):
        return config.experience_db.resolve()
    if config is None:
        return None
    try:
        data = json.loads(Path(config).read_text(encoding="utf-8-sig"))
        return Path(data["experience_db"]).resolve()
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _item_status(row, pinned_checksum, now):
    if row is None:
        return "missing"
    payload = json.loads(row["payload"])
    if row["checksum"] != fingerprint(payload) or (pinned_checksum is not None and row["checksum"] != pinned_checksum):
        return "checksum_changed"
    if row["state"] != "active":
        return row["state"]
    expires = payload.get("valid_until")
    if expires and datetime.fromisoformat(expires) <= now:
        return "expired"
    if datetime.fromisoformat(payload["event_time"]) > now:
        return "not_yet_valid"
    return "active"


def audit_memory(tasks, project, run_id, path):
    versions = recalled_versions(tasks, project, run_id)
    if not versions:
        return {"state": "not_used", "dependencies": []}
    manifest = tasks.objects(project, run_id, "runtime").get("memory-manifest", {}).get("content", {})
    if path is None:
        reason = "authority_unavailable"
    elif manifest.get("authority_db") != fingerprint(str(path.resolve())):
        reason = "authority_changed"
    else:
        reason = None
    states = {}
    if reason is None:
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                now = datetime.now(timezone.utc)
                for key, checksum in versions.items():
                    row = db.execute("SELECT payload,checksum,state FROM experiences WHERE project=? AND memory_id=?",
                                     (project, key)).fetchone()
                    try:
                        states[key] = _item_status(row, checksum, now)
                    except (KeyError, TypeError, ValueError):
                        states[key] = "invalid_authority_record"
        except (OSError, sqlite3.Error):
            reason = "authority_unavailable"
    dependencies = [{"memory_id": key, "recorded_checksum": checksum, "state": reason or states[key]}
                    for key, checksum in versions.items()]
    state = "current" if all(item["state"] == "active" for item in dependencies) else "review_required"
    return {"state": state, "dependencies": dependencies}
