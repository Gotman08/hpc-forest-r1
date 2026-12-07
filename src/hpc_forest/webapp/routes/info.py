"""Application version, model policy, connector state and upload limits."""
from __future__ import annotations

from fastapi import APIRouter

from ... import __version__
from ...model_policy import catalog
from ..execution import Missions
from ..paths import MAX_FILES, MAX_UPLOAD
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
        }

    return router
