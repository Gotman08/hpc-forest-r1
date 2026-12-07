"""The local HTTP surface keeps its routes, names, status codes and error mapping."""
import inspect
import logging

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import routing
from test_webapp import campaign as campaign_fixture
from test_webapp import client as client_fixture
from test_webapp import complete

from hpc_forest.webapp.campaigns import Campaigns
from hpc_forest.webapp.execution import Missions
from hpc_forest.webapp.projects import Projects
from hpc_forest.webapp.routes.campaigns import campaign_router
from hpc_forest.webapp.routes.history import history_router
from hpc_forest.webapp.routes.info import connection_router, info_router
from hpc_forest.webapp.routes.missions import mission_router
from hpc_forest.webapp.routes.projects import project_router
from hpc_forest.webapp.store import Store

campaign, client = campaign_fixture, client_fixture
HEADERS = {"X-Forest-Request": "1"}
ROUTES = [
    ("GET", "/api/info", "info_api_info_get", "200"),
    ("GET", "/api/connection", "read_connection_api_connection_get", "200"),
    ("PUT", "/api/connection", "save_connection_api_connection_put", "200"),
    ("POST", "/api/connection/test", "test_connection_api_connection_test_post", "200"),
    ("GET", "/api/projects", "list_projects_api_projects_get", "200"),
    ("POST", "/api/projects", "import_project_api_projects_post", "201"),
    ("GET", "/api/projects/{identifier}", "get_project_api_projects__identifier__get", "200"),
    ("PUT", "/api/projects/{identifier}/contract",
     "save_contract_api_projects__identifier__contract_put", "200"),
    ("POST", "/api/projects/{identifier}/attachments",
     "attach_document_api_projects__identifier__attachments_post", "200"),
    ("POST", "/api/projects/{identifier}/prepare",
     "prepare_mission_api_projects__identifier__prepare_post", "201"),
    ("POST", "/api/projects/{identifier}/migrate",
     "migrate_project_api_projects__identifier__migrate_post", "201"),
    ("GET", "/api/prepared/{identifier}", "get_prepared_api_prepared__identifier__get", "200"),
    ("POST", "/api/prepared/{identifier}/launch",
     "launch_mission_api_prepared__identifier__launch_post", "202"),
    ("GET", "/api/missions", "list_missions_api_missions_get", "200"),
    ("GET", "/api/missions/{identifier}", "mission_status_api_missions__identifier__get", "200"),
    ("POST", "/api/missions/{identifier}/stop",
     "stop_mission_api_missions__identifier__stop_post", "202"),
    ("POST", "/api/missions/{identifier}/resume-tracking",
     "resume_tracking_api_missions__identifier__resume_tracking_post", "202"),
    ("GET", "/api/prepared/{identifier}/download",
     "prepared_download_api_prepared__identifier__download_get", "200"),
    ("GET", "/api/campaigns", "list_campaigns_api_campaigns_get", "200"),
    ("GET", "/api/campaigns/{identifier}", "get_campaign_api_campaigns__identifier__get", "200"),
    ("GET", "/api/campaigns/{identifier}/trials/{trial_id}",
     "get_trial_api_campaigns__identifier__trials__trial_id__get", "200"),
    ("GET", "/api/campaigns/{identifier}/trials/{trial_id}/source",
     "get_source_api_campaigns__identifier__trials__trial_id__source_get", "200"),
    ("GET", "/api/campaigns/{identifier}/download/{kind}",
     "download_api_campaigns__identifier__download__kind__get", "200"),
    ("GET", "/api/history", "history_api_history_get", "200"),
    ("GET", "/", "index__get", "200"),
]
# Endpoints that read a request body, launch, whose Missions.wake runs on the event loop, and the
# connection test, which awaits the ROMEO connector.
ON_LOOP = {"save_connection", "test_connection", "import_project", "save_contract", "attach_document",
           "launch_mission"}


def test_route_table_and_documentation_surface_are_stable(client):
    response = client.get("/openapi.json")
    document = response.json()
    table = [(method.upper(), path, operation["operationId"], next(iter(operation["responses"])))
             for path, operations in document["paths"].items()
             for method, operation in operations.items()]
    assert table == ROUTES
    assert document["info"] == {"title": "Forest - espace de travail", "version": "0.1.0"}
    assert client.get("/docs").status_code == client.get("/redoc").status_code == 404
    assert "content-security-policy" in response.headers
    assert client.get("/openapi.json", headers={"Host": "malicious.example"}).status_code == 403
    # Recent FastAPI keeps included routers lazy; older releases copy their routes into app.routes.
    routes = getattr(routing, "iter_route_contexts", iter)(client.app.routes)
    coroutines = {route.name for route in routes
                  if inspect.iscoroutinefunction(getattr(route, "endpoint", None))}
    assert coroutines == ON_LOOP | {"openapi"}


def test_only_body_reads_and_launch_run_on_the_event_loop(tmp_path):
    store = Store(tmp_path / "app")
    campaigns = Campaigns(store)
    missions = Missions(store, campaigns)
    routers = [info_router(missions), connection_router(missions), project_router(store, Projects(store)),
               mission_router(store, missions), campaign_router(campaigns),
               history_router(store, campaigns)]
    routes = [route for router in routers for route in router.routes]
    assert [(*route.methods, route.path) for route in routes] == [
        (method, path) for method, path, *_ in ROUTES if path.startswith("/api/")]
    coroutines = {route.name for route in routes if inspect.iscoroutinefunction(route.endpoint)}
    assert coroutines == ON_LOOP


def test_storage_failures_are_503_with_a_safe_message(client, monkeypatch, caplog):
    def unavailable(_identifier):
        raise PermissionError("locked")

    monkeypatch.setattr(client.app.state.campaigns, "snapshot", unavailable)
    identifier = client.app.state.store.list("campaign")[0]["id"]
    with caplog.at_level(logging.WARNING, logger="hpc_forest.webapp.api"):
        response = client.get(f"/api/campaigns/{identifier}")
    assert response.status_code == 503
    assert response.json() == {
        "error": "Un fichier n'est plus accessible. Réessayez ou consultez les journaux."}
    assert ("hpc_forest.webapp.api", logging.WARNING,
            "Application storage failure: PermissionError") in caplog.record_tuples


def test_mission_routes_hide_remote_identity_and_stop_before_submission(client):
    store = client.app.state.store
    # No connection key: without romeo.json the monitor skips this record, so it stays unchanged.
    remote = {"session_id": "s" * 32, "remote_root": "/scratch/forest", "plan_id": "p" * 32,
              "bundle_sha256": "b" * 64}
    mission = store.create("mission", {"name": "Staged", "state": "staging",
                                       "prepared_id": "c" * 32, **remote})
    shown = client.get(f"/api/missions/{mission['id']}").json()
    assert not remote.keys() & shown.keys()
    assert client.get("/api/missions").json() == [shown]
    history = {item["id"]: item for item in client.get("/api/history").json()}
    assert history[mission["id"]] == shown
    stopped = client.post(f"/api/missions/{mission['id']}/stop", headers=HEADERS)
    assert stopped.status_code == 202 and stopped.json()["state"] == "cancelled"
    assert not remote.keys() & stopped.json().keys()
    resumed = client.post(f"/api/missions/{mission['id']}/resume-tracking", headers=HEADERS)
    assert resumed.status_code == 202 and resumed.json()["state"] == "cancelled"
    refused = client.post("/api/prepared/" + "d" * 32 + "/launch", headers=HEADERS)
    assert refused.status_code == 400
    assert refused.json() == {"error": "Configurez le connecteur ROMEO avant le lancement."}
    assert client.get("/api/prepared/" + "d" * 32).status_code == 404


def test_downloads_keep_their_names_and_media_types(client):
    identifier = client.get("/api/campaigns").json()[0]["id"]
    measures = client.get(f"/api/campaigns/{identifier}/download/csv")
    assert measures.headers["content-type"] == "text/csv; charset=utf-8"
    assert measures.headers["content-disposition"] == 'attachment; filename="mesures.csv"'
    report = client.get(f"/api/campaigns/{identifier}/download/report")
    assert report.headers["content-type"] == "text/markdown; charset=utf-8"
    assert report.headers["content-disposition"] == 'attachment; filename="rapport.md"'
    # The report is filled from the evidence at each request, not read from the campaign folder.
    assert report.text.startswith("# Rapport de fin de campagne\n")
    assert "\n**Gain confirmé.** " in report.text and "\n## Annexe : essais enregistrés\n" in report.text
    shown = client.get(f"/api/campaigns/{identifier}").json()
    assert shown["downloads"]["report"] is True and shown["final_report"]["verdict"] == "Gain confirmé"
    code = client.get(f"/api/campaigns/{identifier}/download/code")
    assert code.headers["content-type"] == "application/zip"
    assert code.headers["content-disposition"] == 'attachment; filename="projet-confirme.zip"'
    assert client.get(f"/api/campaigns/{identifier}/download/other").status_code == 400


def test_project_documents_preparation_and_migration_routes(client):
    files = [("files", ("main.cpp", b"int main(){}")),
             ("files", ("Makefile", b"all:\n\ttrue\ntest:\n\ttrue"))]
    project = client.post("/api/projects", headers=HEADERS, files=files,
                          data={"paths": '["demo/src/main.cpp","demo/Makefile"]'}).json()
    identifier = project["id"]
    attached = client.post(f"/api/projects/{identifier}/attachments", headers=HEADERS,
                           files={"file": ("spec.md", b"Contraintes")}, data={"role": "statement"})
    assert attached.status_code == 200
    assert [item["name"] for item in attached.json()["attachments"]] == ["spec.md"]
    missing = client.post(f"/api/projects/{identifier}/attachments", headers=HEADERS,
                          data={"role": "statement"})
    assert missing.status_code == 400 and missing.json() == {"error": "Ajoutez un document."}
    assert client.post(f"/api/projects/{identifier}/migrate", headers=HEADERS).status_code == 400
    client.put(f"/api/projects/{identifier}/contract", headers=HEADERS, json=complete(project))
    prepared = client.post(f"/api/projects/{identifier}/prepare", headers=HEADERS)
    assert prepared.status_code == 201
    assert client.get(f"/api/prepared/{prepared.json()['id']}").json()["state"] == "prepared"
    download = client.get(f"/api/prepared/{prepared.json()['id']}/download")
    assert download.headers["content-type"] == "application/zip"
    assert download.headers["content-disposition"] == 'attachment; filename="mission-romeo.zip"'
