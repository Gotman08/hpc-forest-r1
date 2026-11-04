"""Prepared inputs and ROMEO missions: launch, tracking, stop and download."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse

from ..execution import Missions, public_mission
from ..paths import contained
from ..store import Store


def mission_router(store: Store, missions: Missions) -> APIRouter:
    router = APIRouter()

    @router.get("/api/prepared/{identifier}")
    def get_prepared(identifier: str):
        return store.get(identifier, "prepared")

    @router.post("/api/prepared/{identifier}/launch", status_code=202)
    async def launch_mission(identifier: str):
        return public_mission(missions.launch(identifier))

    @router.get("/api/missions")
    def list_missions():
        return [public_mission(r) for r in store.list("mission")]

    @router.get("/api/missions/{identifier}")
    def mission_status(identifier: str):
        return public_mission(missions.get(identifier))

    @router.post("/api/missions/{identifier}/stop", status_code=202)
    def stop_mission(identifier: str):
        return public_mission(missions.request_stop(identifier))

    @router.post("/api/missions/{identifier}/resume-tracking", status_code=202)
    def resume_tracking(identifier: str):
        return public_mission(missions.resume_tracking(identifier))

    @router.get("/api/prepared/{identifier}/download")
    def prepared_download(identifier: str):
        store.get(identifier, "prepared")
        return FileResponse(contained(store.root, f"prepared/{identifier}/input.zip"),
                            media_type="application/zip", filename="mission-romeo.zip")

    return router
