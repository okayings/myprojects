"""Flask application factory for the recovered TrustScope gateway."""
from flask import Flask, jsonify
from flask_cors import CORS
import redis
import re

from .config import load_settings, load_secrets
from .db import initialize_database
from .infrastructure import make_redis


def create_app(settings=None, redis_connection=None):
    settings = settings or load_settings()
    keys = load_secrets(settings)
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=keys["jwt"],
        AGENT_SECRET_KEY=keys["agent"],
        DB_PATH=settings.db_path,
        ALLOW_SIMULATED_IP=settings.allow_simulated_ip,
        INITIAL_PASSWORD=settings.initial_password,
    )
    # The original frontends run locally on different Vite ports.
    CORS(app, origins=re.compile(r"^https?://(?:localhost|127\.0\.0\.1)(?::\d+)?$"))
    initialize_database(settings.db_path, settings.initial_password)
    app.extensions["trustscope_redis"] = redis_connection if redis_connection is not None else make_redis(settings)

    from .security import check_network_context
    from .routes import auth, resources, admin, policy

    app.before_request(check_network_context)
    for module in (auth, resources, admin, policy):
        app.register_blueprint(module.bp)

    @app.get("/health")
    def health():
        app.extensions["trustscope_redis"].ping()
        return jsonify({"status": "ok"})

    @app.errorhandler(redis.RedisError)
    def redis_error(error):
        app.logger.error("Redis operation failed: %s", type(error).__name__)
        return jsonify({"error": "信任状态服务不可用，请稍后重试"}), 503

    return app
