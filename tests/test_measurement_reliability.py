"""Reliable measurements: campaign seed, search remeasurement, holdout workloads."""
import copy

import pytest

from hpc_forest.config import DEFAULT, config_from_data
from hpc_forest.core import ForestError, atomic_json, file_digest
from hpc_forest.webapp.campaigns import Campaigns
from hpc_forest.webapp.execution import Missions, freeze_bundle
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.projects import Projects, infer_contract, validate_contract
from hpc_forest.webapp.runner_support import extract_verified, prepare_project
from hpc_forest.webapp.store import Store


@pytest.fixture
def application(tmp_path):
    store = Store(tmp_path / "app")
    settings = {"codex_config": str(tmp_path / "codex.toml"), "base_dir": "/scratch/test",
                "codex_home": "/home/test/.codex", "profiles": {"cpu": {
                    "python": "/runtime/python", "codex": "/runtime/codex",
                    "architecture": "x86_64", "spack_packages": ["/gcc-hash"]}}}
    (tmp_path / "codex.toml").write_text("configuration fixture")
    atomic_json(store.root / "romeo.json", settings)
    projects = Projects(store)
    project = projects.import_files("Seed fixture", [
        ("main.cpp", b"int main(){return 0;}"), ("tests/check.py", b"assert True")])
    contract = {**project["contract"], "build_command": "g++ main.cpp -o program",
                "test_command": "python3 tests/check.py", "benchmark_command": "./program 123",
                "expected_result": "Correct on every test", "duration_minutes": 10}
    return store, settings, projects, project, contract


def test_contract_seed_defaults_to_the_historical_seed_and_is_bounded():
    original = infer_contract([("main.c", b"int main(){return 0;}")])
    assert original["seed"] == DEFAULT["seed"] == 23
    legacy = {key: value for key, value in original.items() if key != "seed"}
    assert validate_contract(copy.deepcopy(legacy))["seed"] == 23
    assert validate_contract(original | {"seed": 0})["seed"] == 0
    assert validate_contract(original | {"seed": 1_000_000_000})["seed"] == 1_000_000_000
    for wrong in (-1, 1_000_000_001, True, 2.0, "29", None):
        with pytest.raises(AppError, match="graine"):
            validate_contract(original | {"seed": wrong})


def test_configuration_rejects_a_seed_outside_its_range():
    assert config_from_data({"seed": 41})["seed"] == 41
    for wrong in (-3, 1_000_000_001, 2.5, True):
        with pytest.raises(ForestError, match="seed"):
            config_from_data({"seed": wrong})


@pytest.mark.parametrize("seed", [23, 29, 777])
def test_frozen_contract_seed_reaches_the_campaign(application, tmp_path, seed):
    store, settings, projects, project, contract = application
    projects.update(project["id"], contract | {"seed": seed})
    prepared = projects.prepare(project["id"])
    mission = Missions(store, Campaigns(store)).launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert launch["seed"] == seed
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    assert prepare_project(root, launch)["seed"] == seed


def test_launch_and_frozen_input_must_agree_on_the_seed(application, tmp_path):
    store, settings, projects, project, contract = application
    projects.update(project["id"], contract | {"seed": 31})
    prepared = projects.prepare(project["id"])
    mission = Missions(store, Campaigns(store)).launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    with pytest.raises(Exception, match="seed differs"):
        prepare_project(root, {**launch, "seed": 32})
    assert file_digest(root / "input.zip") == launch["input_sha256"]


def test_launch_frozen_before_the_seed_field_keeps_seed_23(application, tmp_path):
    store, settings, projects, project, contract = application
    projects.update(project["id"], contract)
    prepared = projects.prepare(project["id"])
    mission = Missions(store, Campaigns(store)).launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    legacy = {key: value for key, value in launch.items() if key != "seed"}
    assert prepare_project(root, legacy)["seed"] == 23
