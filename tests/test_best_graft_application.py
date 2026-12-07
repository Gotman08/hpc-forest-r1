"""The application selects best-graft-v1 per project; its default contract stays unchanged."""
import pytest
from test_web_execution import application as application_fixture

from hpc_forest.control_versions import contracts
from hpc_forest.core import InfrastructureError
from hpc_forest.forest import BEST_GRAFT
from hpc_forest.webapp.execution import freeze_bundle
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.runner_support import extract_verified, prepare_project

application = application_fixture


def test_application_contract_selects_best_graft_without_changing_the_default(application, tmp_path):
    store, settings, projects, default_prepared, missions = application
    assert "forest_integration" not in default_prepared["contract"]["contract"]
    mission = missions.launch(default_prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert "forest_integration" not in launch
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    control = prepare_project(root, launch)
    assert control["forest"]["integration"] == "memory-guided-v1"
    assert "integration" not in contracts(control)
    project = store.get(default_prepared["project_id"])
    with pytest.raises(AppError, match="intégration"):
        projects.update(project["id"], {**project["contract"], "forest_integration": "best-graft-v2"})
    explicit = projects.update(project["id"], {**project["contract"], "forest_integration": "memory-guided-v1"})
    assert "forest_integration" not in explicit["contract"]
    chosen = projects.update(project["id"], {**project["contract"], "forest_integration": BEST_GRAFT})
    assert chosen["contract"]["forest_integration"] == BEST_GRAFT
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert launch["forest_integration"] == BEST_GRAFT
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert config["forest"]["integration"] == BEST_GRAFT and contracts(config)["integration"] == BEST_GRAFT
    # Only the final integration differs: same forest settings and the same Mother statement.
    assert {**config["forest"], "integration": "memory-guided-v1"} == control["forest"]
    tampered = tmp_path / "tampered"
    extract_verified(bundle, tampered)
    with pytest.raises(InfrastructureError, match="Final integration policy"):
        prepare_project(tampered, {key: value for key, value in launch.items() if key != "forest_integration"})


def test_a_contract_body_without_the_field_keeps_the_policy(application):
    store, _, projects, prepared, _ = application
    project = store.get(prepared["project_id"])
    chosen = projects.update(project["id"], {**project["contract"], "forest_integration": BEST_GRAFT})
    body = {key: value for key, value in chosen["contract"].items() if key != "forest_integration"}
    assert projects.update(project["id"], body)["contract"]["forest_integration"] == BEST_GRAFT
    back = projects.update(project["id"], {**body, "forest_integration": "memory-guided-v1"})
    assert "forest_integration" not in back["contract"]
    assert "forest_integration" not in projects.update(project["id"], body)["contract"]
