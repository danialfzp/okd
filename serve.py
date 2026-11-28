import os
import signal

from waitress import serve

from app import create_app


def terminate(_signum, _frame):
    raise SystemExit(0)


if __name__ == "__main__":
    # Both web pods need group write access to newly created upload directories.
    os.umask(0o007)
    app = create_app()
    signal.signal(signal.SIGTERM, terminate)
    options = {}
    if proxy := app.config["TRUSTED_PROXY"]:
        options.update(
            trusted_proxy=proxy,
            trusted_proxy_count=1,
            trusted_proxy_headers={"x-forwarded-for", "x-forwarded-proto"},
        )
    serve(
        app,
        host="0.0.0.0",
        port=8080,
        threads=int(os.getenv("WEB_THREADS", "4")),
        connection_limit=64,
        max_request_body_size=app.config["MAX_CONTENT_LENGTH"],
        **options,
    )
