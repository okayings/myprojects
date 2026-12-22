"""Redis connection and explicit local Redis startup."""
import logging
import subprocess
import time
from urllib.parse import urlparse

import redis
from flask import current_app, has_app_context
from werkzeug.local import LocalProxy

from .config import load_settings

logger = logging.getLogger(__name__)


def make_redis(settings=None):
    settings = settings or load_settings()
    return redis.Redis.from_url(
        settings.redis_url, decode_responses=True, socket_connect_timeout=3, socket_timeout=5
    )


def get_redis():
    if has_app_context():
        return current_app.extensions["trustscope_redis"]
    return make_redis()


redis_client = LocalProxy(get_redis)


def ensure_redis(settings):
    client = make_redis(settings)
    try:
        client.ping()
        return client
    except redis.ConnectionError:
        pass
    url = urlparse(settings.redis_url)
    if url.scheme != "redis" or url.hostname not in ("127.0.0.1", "localhost"):
        raise RuntimeError("Configured Redis is unreachable. Start it before launching the gateway.")
    if url.username or url.password:
        raise RuntimeError("Configured authenticated Redis is unreachable; start it separately.")
    if not settings.redis_executable.is_file():
        raise FileNotFoundError(f"Redis executable missing: {settings.redis_executable}")
    settings.redis_dir.mkdir(parents=True, exist_ok=True)
    port = str(url.port or 6379)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with (settings.redis_dir / "redis.log").open("ab") as log:
        process = subprocess.Popen(
            [
                str(settings.redis_executable), "--bind", "127.0.0.1", "--port", port,
                "--dir", str(settings.redis_dir), "--dbfilename", "dump.rdb",
                "--protected-mode", "yes",
            ],
            cwd=settings.redis_dir,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    for _ in range(30):
        try:
            client.ping()
            logger.info("Local Redis started on port %s", port)
            return client
        except redis.ConnectionError:
            if process.poll() is not None:
                break
            time.sleep(0.2)
    raise RuntimeError(f"Redis startup failed; see {settings.redis_dir / 'redis.log'}")
