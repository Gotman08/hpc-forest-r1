"""Read-only campaign evidence: snapshots, trials, sources and confirmed downloads."""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

from ..campaigns import Campaigns


def campaign_router(campaigns: Campaigns) -> APIRouter:
    router = APIRouter()

    @router.get("/api/campaigns")
    def list_campaigns():
        return campaigns.list()

    @router.get("/api/campaigns/{identifier}")
    def get_campaign(identifier: str):
        return campaigns.snapshot(identifier)

    @router.get("/api/campaigns/{identifier}/trials/{trial_id}")
    def get_trial(identifier: str, trial_id: str):
        return campaigns.trial(identifier, trial_id)

    @router.get("/api/campaigns/{identifier}/trials/{trial_id}/source")
    def get_source(identifier: str, trial_id: str, path: str):
        return campaigns.source(identifier, trial_id, path)

    @router.get("/api/campaigns/{identifier}/download/{kind}")
    def download(identifier: str, kind: str):
        if kind == "csv":
            return Response(campaigns.csv(identifier), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="mesures.csv"'})
        file = campaigns.download(identifier, kind)
        return FileResponse(file, filename="projet-confirme.zip" if kind == "code" else "rapport.md",
                            media_type="application/zip" if kind == "code" else "text/markdown")

    return router
