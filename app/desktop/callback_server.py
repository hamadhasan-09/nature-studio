"""Loopback-only ASGI server for OAuth callbacks opened by the desktop app."""
from __future__ import annotations

import socket
import threading
from urllib.parse import urlparse

import httpx
import uvicorn

from app.config import Settings
from app.main import app as api_app


class LocalCallbackServer:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None
        self.already_running = False
        self.error: str | None = None

    def start(self) -> bool:
        redirect = self.settings.tiktok_oauth_redirect_uri
        parsed = urlparse(redirect)
        host, port = parsed.hostname or "", parsed.port or (443 if parsed.scheme == "https" else 80)
        if host not in {"127.0.0.1", "localhost"} or parsed.scheme != "http":
            self.error = "OAuth callbacks must use an HTTP loopback address so provider credentials stay on this PC."
            return False
        ports = {urlparse(value).port or 80 for value in (
            self.settings.tiktok_oauth_redirect_uri, self.settings.instagram_oauth_redirect_uri,
            self.settings.youtube_oauth_redirect_uri,
        )}
        if len(ports) != 1:
            self.error = "The three OAuth redirect URLs must use the same local port."
            return False
        try:
            listener = socket.create_server(("127.0.0.1", port), reuse_port=False)
            listener.setblocking(False)
        except OSError:
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/api/v1/health", timeout=1.0)
                response.raise_for_status()
                self.already_running = True
                return True
            except Exception as exc:
                self.error = f"The local OAuth callback port {port} is unavailable. Close the other app using it and restart Nature Studio. ({type(exc).__name__})"
                return False
        config = uvicorn.Config(api_app, host="127.0.0.1", port=port, log_level="warning",
                                access_log=False, lifespan="off")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [listener]},
                                       name="NatureStudioOAuthCallback", daemon=True)
        self.thread.start()
        return True

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=2.0)
