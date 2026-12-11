"""Application factory of the loopback HTTP API, with no implicit execution.

create_app builds the services, adds the LocalBoundary middleware, maps AppError and OSError
to JSON errors, includes the routers of webapp/routes and serves the static assets.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..core import FileLock
from .campaigns import Campaigns
from .execution import Missions
from .paths import MAX_UPLOAD, AppError, NotFound
from .projects import Projects
from .routes.campaigns import campaign_router
from .routes.history import history_router
from .routes.info import connection_router, info_router
from .routes.missions import mission_router
from .routes.projects import project_router
from .store import Store

LOGGER = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class BodyTooLarge(Exception):
    pass


class LocalBoundary:
    """Reject cross-site writes, DNS rebinding and unbounded request bodies."""
    def __init__(self, app, allowed_hosts: set[str]):
        self.app, self.allowed_hosts = app, allowed_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        host = headers.get(b"host", b"").decode("latin1")
        try:
            hostname = urlsplit("//" + host).hostname
        except ValueError:
            hostname = None
        if hostname not in self.allowed_hosts:
            return await JSONResponse({"error": "Hôte non autorisé."}, 403)(scope, receive, send)
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            origin = headers.get(b"origin")
            if (headers.get(b"x-forest-request") != b"1"
                    or (origin is not None and origin.decode("latin1") not in {
                        "http://" + host, "https://" + host})):
                return await JSONResponse(
                    {"error": "Ouvrez l'application pour effectuer cette action."}, 403
                )(scope, receive, send)
        maximum = MAX_UPLOAD + 2 * 1024 * 1024
        if b"application/json" in headers.get(b"content-type", b""):
            maximum = 1024 * 1024
        try:
            declared = int(headers.get(b"content-length", b"0"))
        except ValueError:
            declared = -1
        if declared < 0 or declared > maximum:
            return await JSONResponse({"error": "Requête trop volumineuse."}, 413)(scope, receive, send)
        received, started = 0, False

        async def bounded_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > maximum:
                raise BodyTooLarge()
            return message

        async def protected_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"] = list(message.get("headers", [])) + [
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"same-origin"),
                    (b"cache-control", b"no-store"),
                    (b"content-security-policy",
                     b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                     b"img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                     b"base-uri 'none'; form-action 'self'"),
                ]
            await send(message)

        try:
            await self.app(scope, bounded_receive, protected_send)
        except BodyTooLarge:
            if not started:
                await JSONResponse({"error": "Requête trop volumineuse."}, 413)(scope, receive, send)
            else:
                raise


def create_app(data_dir: Path, campaign_roots: list[Path] | None = None,
               *, allowed_hosts: set[str] | None = None) -> FastAPI:
    store = Store(data_dir)
    projects, campaigns = Projects(store), Campaigns(store)
    for root in campaign_roots or []:
        campaigns.register(root)
    missions = Missions(store, campaigns)

    @asynccontextmanager
    async def lifespan(_app):
        with FileLock(store.root / "application.lock"):
            task = asyncio.create_task(missions.monitor())
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="Forest - espace de travail", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.store, app.state.projects, app.state.campaigns = store, projects, campaigns
    app.state.missions = missions
    app.add_middleware(LocalBoundary, allowed_hosts=allowed_hosts or {"127.0.0.1", "localhost", "::1"})
    app.add_exception_handler(AppError, application_error)
    app.add_exception_handler(OSError, storage_error)
    # Registration order is the route matching, 405 Allow header and /openapi.json order.
    app.include_router(info_router(missions))
    app.include_router(connection_router(missions))
    app.include_router(project_router(store, projects))
    app.include_router(mission_router(store, missions))
    app.include_router(campaign_router(campaigns))
    app.include_router(history_router(store, campaigns))
    app.get("/")(index)
    app.mount("/assets", StaticFiles(directory=STATIC), name="assets")
    return app


async def application_error(_request, exc):
    return JSONResponse({"error": str(exc)}, status_code=404 if isinstance(exc, NotFound) else 400)


async def storage_error(_request, exc):
    LOGGER.warning("Application storage failure: %s", type(exc).__name__)
    return JSONResponse({"error": "Un fichier n'est plus accessible. Réessayez ou consultez les journaux."},
                        status_code=503)


def index():
    return FileResponse(STATIC / "index.html", media_type="text/html")
