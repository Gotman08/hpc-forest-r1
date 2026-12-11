"""The application turns web research on by default and records only its refusal."""
import pytest
from test_web_execution import application as application_fixture

from hpc_forest.core import InfrastructureError
from hpc_forest.webapp.execution import freeze_bundle
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.runner_support import extract_verified, prepare_project

application = application_fixture


def test_web_research_is_on_by_default_and_a_refusal_is_frozen(application, tmp_path):
    store, settings, projects, default_prepared, missions = application
    assert "web_research" not in default_prepared["contract"]["contract"]
    mission = missions.launch(default_prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert launch["web_research"] is True
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    enabled = prepare_project(root, launch)
    project = store.get(default_prepared["project_id"])
    with pytest.raises(AppError, match="recherche web"):
        projects.update(project["id"], {**project["contract"], "web_research": "yes"})
    assert "web_research" not in projects.update(project["id"], {**project["contract"], "web_research": True})["contract"]
    refused = projects.update(project["id"], {**project["contract"], "web_research": False})
    assert refused["contract"]["web_research"] is False
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert launch["web_research"] is False
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    disabled = prepare_project(root, launch)
    # The models read the same statement: the setting only binds or omits the tool.
    assert disabled["forest"] == enabled["forest"]
    tampered = tmp_path / "tampered"
    extract_verified(bundle, tampered)
    with pytest.raises(InfrastructureError, match="Web research setting"):
        prepare_project(tampered, {**launch, "web_research": True})
    historical = tmp_path / "historical"
    extract_verified(bundle, historical)
    prepare_project(historical, {key: value for key, value in launch.items() if key != "web_research"})
