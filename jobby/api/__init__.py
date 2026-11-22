"""Jobby's HTTP backend. ``serve(cfg)`` is the entry point main.py calls."""

from __future__ import annotations

import logging
import threading
import webbrowser

from ..config import Config
from ..data.store import Store
from .app import create_app

__all__ = ["create_app", "serve"]

log = logging.getLogger("jobby.api")


def serve(
    cfg: Config,
    *,
    open_browser: bool | None = None,
    log_level: str = "info",
    start_bot: bool = True,
) -> None:
    """Open the SQLite store, build the app and run uvicorn on cfg.api.host:port.

    Blocks until Ctrl+C. The resume worker and (when a token is configured) the
    Telegram bot run inside the same process.
    """
    import uvicorn

    cfg.paths.resumes_dir.mkdir(parents=True, exist_ok=True)
    store = Store(cfg.storage.sqlite)
    try:
        app = create_app(cfg, store, start_bot=start_bot)
        url = f"http://{cfg.api.host}:{cfg.api.port}/"
        if cfg.api.open_browser if open_browser is None else open_browser:
            def _open() -> None:
                try:
                    webbrowser.open(url)
                except Exception:  # noqa: BLE001 - no browser (WSL/headless) is fine
                    pass

            threading.Timer(1.5, _open).start()
        log.info("Jobby UI at %s", url)
        uvicorn.run(app, host=cfg.api.host, port=cfg.api.port, log_level=log_level)
    finally:
        store.close()
