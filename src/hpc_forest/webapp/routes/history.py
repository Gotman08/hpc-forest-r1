"""One history of campaigns, missions, waiting preparations and projects."""
from __future__ import annotations

from fastapi import APIRouter

from ..campaigns import Campaigns
from ..execution import public_mission
from ..projects import project_view
from ..store import Store


def history_router(store: Store, campaigns: Campaigns) -> APIRouter:
    router = APIRouter()

    @router.get("/api/history")
    def history():
        running = store.list("mission")
        launched = {r["prepared_id"] for r in running if r.get("prepared_id")}
        linked_campaigns = {r["campaign_id"] for r in running if r.get("campaign_id")}
        records = [r for r in campaigns.list()
                   if not r.get("mission_id") and r["id"] not in linked_campaigns]
        records += [public_mission(r) for r in running]
        records += [r for r in store.list("prepared") if r["id"] not in launched]
        records += [{"id": p["id"], "name": p["name"], "kind": "project",
                     "state": project_view(p)["state"], "created": p["created"],
                     "updated": p["updated"], "target": p["contract"]["target"]}
                    for p in store.list("project")]
        return sorted(records, key=lambda r: r.get("updated", r["created"]), reverse=True)

    return router
