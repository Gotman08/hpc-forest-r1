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
        if kind == "report":
            return Response(campaigns.report(identifier), media_type="text/markdown; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="rapport.md"'})
        return FileResponse(campaigns.download(identifier, kind), filename="projet-confirme.zip",
                            media_type="application/zip")

    return router
