"""FastAPI entrypoint for the AI Nature Content Production Studio."""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.config import get_settings
from app.db.session import init_db
from app.db.session import get_session_factory
from app.orchestrator.export_integrity import recover_exports
from app.storage import get_storage

_PRIMARY_WEB_DIR = Path(__file__).resolve().parent / "web"
_ARCHIVED_WEB_DIR = Path(__file__).resolve().parent.parent / "archive" / "web_dashboard"
WEB_DIR = _PRIMARY_WEB_DIR if _PRIMARY_WEB_DIR.exists() else _ARCHIVED_WEB_DIR


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    settings.ensure_local_dirs()
    init_db()
    with get_session_factory()() as db:
        for problem in recover_exports(db, settings, get_storage()):
            logging.getLogger(__name__).error("Export recovery: %s", problem)
    yield


app = FastAPI(
    title="AI Nature Content Production Studio",
    version="0.1.0",
    description="Modular multi-agent studio for minimalist locked-camera 9:16 photo-to-video nature reels.",
    lifespan=lifespan,
)

app.include_router(api_router)
app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")


@app.get("/", response_class=HTMLResponse)
def dashboard_index() -> HTMLResponse:
    html_path = WEB_DIR / "templates" / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))
