"""Application version, model policy, connector state and upload limits."""
from __future__ import annotations

from fastapi import APIRouter, Request

from ... import __version__
from ...model_policy import catalog
from .. import connection_setup
from ..execution import Missions
from ..libraries import CATALOG as LIBRARIES
from ..paths import MAX_FILES, MAX_UPLOAD, AppError
from ..projects import APP_EFFORT, APP_MODEL, TIME_LINES


def info_router(missions: Missions) -> APIRouter:
    router = APIRouter()

    @router.get("/api/info")
    def info():
        return {
            "version": __version__, "model": APP_MODEL, "effort": APP_EFFORT, "models": catalog(), "execution_target": "ROMEO",
            "mode": "local", "submission_enabled": missions.availability()["configured"],
            "connection": missions.availability(),
            "submission_message": missions.availability()["message"],
            "capabilities": ["project_import", "contract", "prepared_bundle",
                             "campaign_read", "source_diff", "confirmed_download"],
            "limits": {"upload_bytes": MAX_UPLOAD, "file_count": MAX_FILES},
            "time_lines_pattern": TIME_LINES,
            "libraries": [{"key": key, "label": library.label} for key, library in LIBRARIES.items()],
        }

    return router


def connection_router(missions: Missions) -> APIRouter:
    """The ROMEO connection assistant: read, write and test romeo.json."""
    router = APIRouter()

    @router.get("/api/connection")
    def read_connection():
        return connection_setup.current(missions.settings_path)

    @router.put("/api/connection")
    async def save_connection(request: Request):
        return connection_setup.save(missions.settings_path, await request.json())

    @router.post("/api/connection/test")
    async def test_connection():
        try:
            settings = missions.settings()
        except (ValueError, KeyError, OSError) as exc:
            raise AppError("Le fichier de connexion est invalide : " + str(exc)) from exc
        if settings is None:
            raise AppError("Enregistrez d'abord la connexion.")
        return await connection_setup.test(settings, missions.connector)

    return router
