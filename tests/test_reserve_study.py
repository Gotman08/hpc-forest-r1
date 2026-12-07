"""Study-only arm key: the reserve's refinement share travels from the contract to the mission."""
import pytest
from test_best_graft_application import application as application_fixture

from hpc_forest.config import validate
from hpc_forest.core import InfrastructureError
from hpc_forest.independent_budget import REFINEMENT_SHARE
from hpc_forest.webapp.execution import freeze_bundle
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.runner_support import extract_verified, prepare_project

application = application_fixture


def test_the_contract_carries_a_refinement_share_without_changing_the_default(application, tmp_path):
    store, settings, projects, default_prepared, missions = application
    mission = missions.launch(default_prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert "refinement_share" not in launch
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    control = prepare_project(root, launch)
    assert "refinement_share" not in control["completion"]
    project = store.get(default_prepared["project_id"])
    for wrong in (0, 1.5, "1", True):
        with pytest.raises(AppError, match="raffinement"):
            projects.update(project["id"], {**project["contract"], "refinement_share": wrong})
    same = projects.update(project["id"], {**project["contract"], "refinement_share": REFINEMENT_SHARE})
    assert "refinement_share" not in same["contract"]
    chosen = projects.update(project["id"], {**project["contract"], "refinement_share": 1.0})
    prepared = projects.prepare(chosen["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert launch["refinement_share"] == 1.0
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert config["completion"]["refinement_share"] == 1.0
    # The models never read the controller's reserve setting.
    assert config["forest"] == control["forest"]
    validate(config)
    tampered = tmp_path / "tampered"
    extract_verified(bundle, tampered)
    with pytest.raises(InfrastructureError, match="Refinement share"):
        prepare_project(tampered, {key: value for key, value in launch.items() if key != "refinement_share"})
