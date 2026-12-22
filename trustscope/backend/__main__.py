"""Start the gateway using Waitress and the configured Redis instance."""
import logging

from waitress import serve

from . import create_app
from .config import load_settings
from .infrastructure import ensure_redis


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings()
    cache = ensure_redis(settings)
    app = create_app(settings, cache)
    logging.info("TrustScope gateway: http://%s:%s", settings.host, settings.port)
    serve(app, host=settings.host, port=settings.port, threads=100, connection_limit=1000)


if __name__ == "__main__":
    main()
