"""Shared filesystem and runtime settings, independent of the working directory."""
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def project_path(name, default):
    path = Path(os.environ.get(name, default)).expanduser()
    return (PROJECT_ROOT / path).resolve() if not path.is_absolute() else path.resolve()


@dataclass(frozen=True)
class Settings:
    db_path: Path
    redis_url: str
    redis_dir: Path
    redis_executable: Path
    model_path: Path
    secrets_path: Path
    host: str
    port: int
    allow_simulated_ip: bool
    initial_password: str


def load_settings():
    return Settings(
        db_path=project_path("TRUSTSCOPE_DB_PATH", "data/users.db"),
        redis_url=os.environ.get("TRUSTSCOPE_REDIS_URL", "redis://127.0.0.1:6379/0"),
        redis_dir=project_path("TRUSTSCOPE_REDIS_DIR", "data/redis"),
        redis_executable=project_path("TRUSTSCOPE_REDIS_EXE", "infra/redis-windows/redis-server.exe"),
        model_path=project_path("TRUSTSCOPE_MODEL_PATH", "data/models/ueba_isolation_forest.pkl"),
        secrets_path=project_path("TRUSTSCOPE_SECRETS_PATH", "data/.secrets.json"),
        host=os.environ.get("TRUSTSCOPE_HOST", "127.0.0.1"),
        port=int(os.environ.get("TRUSTSCOPE_PORT", "5000")),
        allow_simulated_ip=os.environ.get("TRUSTSCOPE_ALLOW_SIMULATED_IP", "1") == "1",
        initial_password=os.environ.get("TRUSTSCOPE_INITIAL_PASSWORD", "123456"),
    )


def load_secrets(settings):
    """Create local persistent keys once; allow explicit environment overrides."""
    overrides = {
        "jwt": os.environ.get("TRUSTSCOPE_JWT_SECRET"),
        "agent": os.environ.get("TRUSTSCOPE_AGENT_SECRET"),
    }
    if all(overrides.values()):
        return overrides
    path = settings.secrets_path
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        try:
            with path.open("x", encoding="utf-8") as handle:
                json.dump({key: secrets.token_hex(32) for key in overrides}, handle)
        except FileExistsError:
            pass
    with path.open(encoding="utf-8") as handle:
        values = json.load(handle)
    return {key: override or values[key] for key, override in overrides.items()}
