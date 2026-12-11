"""Submission idempotency, immutable inputs and model identity across the application."""
import asyncio
import io
import json
import os
import shlex
import shutil
import sqlite3
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_forest.codex_mailbox import (
    check_channel,
    initialize_channel,
    make_request,
    response_envelope,
)
from hpc_forest.codex_process import command_for
from hpc_forest.codex_worker import validate_request
from hpc_forest.core import ForestError, InfrastructureError, Mission, atomic_json, file_digest
from hpc_forest.evaluator import Evaluator, create_evaluator
from hpc_forest.model_policy import catalog
from hpc_forest.webapp.campaigns import Campaigns
from hpc_forest.webapp.execution import (
    Missions,
    freeze_bundle,
    job_arguments,
    read_remote_text,
    review_plan,
)
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.projects import Projects
from hpc_forest.webapp.runner_support import (
    ProjectEvaluator,
    editable_files,
    executable,
    extract_verified,
    prepare_project,
    validate_authorization,
)
from hpc_forest.webapp.store import Store


@pytest.fixture
def application(tmp_path):
    store = Store(tmp_path / "app")
    settings = {"codex_config": str(tmp_path / "codex.toml"), "base_dir": "/scratch/test",
                "dsh_romeo": {"base_url": "http://gateway.example:11317/v1",
                              "api_key_file": "/home/test/.config/forest/romeo-llm.key"},
                "codex_home": "/home/test/.codex", "profiles": {"cpu": {
                    "python": "/runtime/python", "codex": "/runtime/codex",
                    "architecture": "x86_64", "spack_packages": ["/gcc-hash"]}}}
    Path(settings["codex_config"]).write_text("configuration fixture")
    atomic_json(store.root / "romeo.json", settings)
    projects = Projects(store)
    project = projects.import_files("Application fixture", [
        ("main.cpp", b"int main(){return 0;}"), ("tests/check.py", b"assert True")])
    projects.update(project["id"], {**project["contract"], "build_command": "g++ main.cpp -o program",
                    "test_command": "python3 tests/check.py", "benchmark_command": "./program 123",
                    "expected_result": "Correct on every test", "duration_minutes": 10,
                    "statement": "Keep the contract", "model": "gpt-6.1-sol", "reasoning_effort": "ultra",
                    "execution_validation": None})  # The historical one-core profile.
    projects.attach(project["id"], "statement", "spec.md", b"Preserve all integer input values.")
    projects.attach(project["id"], "test_data", "cases.txt", b"123")
    prepared = projects.prepare(project["id"])
    missions = Missions(store, Campaigns(store))
    return store, settings, projects, prepared, missions


@pytest.mark.parametrize("actual,accepted", [
    ("24:30:00", True), ("1-00:30:00", True),
    ("1-00:29:59", False), ("1-00:30:01", False), ("00:30:00", False),
    ("1-00:60:00", False), ("unlimited", False), (None, False), (88200, False),
])
def test_review_plan_normalizes_days_without_changing_the_requested_duration(actual, accepted):
    arguments = {"name": "fa-test", "command": "python run.py", "arch": "x64cpu",
                 "workdir": "/scratch/test", "cpus_per_task": 2, "gpus_per_node": 0,
                 "time_limit": "24:30:00", "mem_gb": 8}
    plan = {"submittable": True, "script": "#SBATCH --job-name=fa-test\npython run.py\n",
            "resolved": {"arch": "x64cpu", "workdir": "/scratch/test", "total_cpus": 2,
                         "total_gpus": 0, "time": actual, "mem_gb": 8}}
    if accepted:
        review_plan(plan, arguments)
    else:
        with pytest.raises(AppError, match="plan SLURM diffère"):
            review_plan(plan, arguments)


def test_bundle_restores_layout_and_protected_contract(application, tmp_path):
    store, settings, projects, prepared, missions = application
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    assert all(file_digest(root / "engine" / name) == sha for name, sha in launch["engine_files"].items())
    config = prepare_project(root, launch)
    assert config["codex"]["model"] == "gpt-6.1-sol"
    assert config["codex"]["reasoning_effort"] == "ultra"
    assert "Preserve all integer" in config["forest"]["statement"]
    assert (root / "source/src/main.cpp").read_bytes() == b"int main(){return 0;}"
    assert not (root / "source/tests").exists()
    assert (root / "validation/attachments/cases.txt").read_bytes() == b"123"
    assert (root / "validation/original/tests/check.py").read_bytes() == b"assert True"
    assert isinstance(create_evaluator(root, config, {}, "test"), ProjectEvaluator)
    # Updating the draft cannot change a prepared input or an already frozen campaign.
    project = projects.store.get(prepared["project_id"])
    projects.update(project["id"], {**project["contract"], "model": "gpt-6-luna", "reasoning_effort": "max"})
    assert missions.get(mission["id"])["model"] == "gpt-6.1-sol"
    arguments = job_arguments(mission, settings, launch, file_digest(bundle))
    assert arguments["arch"] == "x64cpu" and arguments["cpus_per_task"] == 2
    assert arguments["time_limit"] == "00:40:00"
    assert "PYTHONPATH=" in arguments["command"] and "sha256sum -c" in arguments["command"]
    # MAQAO reaches the models' diagnostics without stopping the job when absent.
    assert arguments["spack_packages"] == ["/gcc-hash"]
    load = "spack load --sh /inu4pfxxynd7yw3gqabj5xsa27nfv6qk"
    assert load in arguments["command"]
    assert arguments["command"].index(load) < arguments["command"].index("remote_runner")



def test_application_missions_load_project_skills_into_mother_and_tree_prompts(application, tmp_path):
    from hpc_forest.config import validate
    from hpc_forest.controller import create_workspace
    from hpc_forest.model_skills import PHASE_SKILLS, SHARED, policy, verify_binding
    from hpc_forest.mother import render_plan
    from hpc_forest.registry import Registry
    from hpc_forest.source_request import proposal_messages

    store, settings, projects, prepared, missions = application
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert config["skills"] == policy()
    validate(config)
    create_workspace(root / "campaign", config, root / "source", root / "validation")
    db = Registry(root / "campaign/registry.sqlite3")
    try:
        frozen = db.get("config")
    finally:
        db.close()
    assert frozen["skills"] == policy()
    # Mother and the mailbox render with config.get("skills"): the frozen campaign config.
    plan = render_plan("preparation", {}, frozen["forest"]["statement"], {}, choose_trees=True,
                       skills=frozen["skills"])
    child_mission = Mission("fixture", "e1:T1", "local", 1, "T1", "base", None, "root", 1, 1,
                            str(root / "source"))
    child = proposal_messages(root / "source", child_mission,
                              {"research_tree": {"role": "T1", "objective": "Investigate."},
                               "automatic_observations": {"node_development": {"attempt": 1}}},
                              skills=frozen.get("skills"))
    for rendered, phase in ((plan, "planning"), (child, "research")):
        request = {"nonce": "a" * 32, "session_id": "b" * 32, "mission_id": "fixture", **rendered}
        manifest = verify_binding(request)
        assert {entry["name"] for entry in manifest["loaded"]} == {PHASE_SKILLS[phase], *SHARED}
        system = rendered["messages"][0]["content"]
        assert "BEGIN PROJECT SKILLS" in system and "name: catalogue-techniques-hpc" in system


def test_prepared_target_description_reaches_controller_without_rewriting_resources(application, tmp_path):
    store, settings, projects, old_prepared, missions = application
    project = store.get(old_prepared["project_id"])
    description = "Contest: EPYC 7713, 256 threads, 512 GB. Measured hardware is different."
    projects.update(project["id"], project["contract"] | {"target_description": description})
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert config["forest"]["target_description"] == description
    assert description in config["forest"]["statement"]
    assert config["protocol"]["environment"]["OMP_NUM_THREADS"] == "1"
    assert job_arguments(mission, settings, launch, file_digest(bundle))["cpus_per_task"] == 2
    assert not old_prepared["contract"]["contract"].get("target_description")


def test_one_forest_keeps_luna_and_rejects_retired_advisor(application, tmp_path):
    store, settings, projects, old_prepared, missions = application
    project = store.get(old_prepared["project_id"])
    for enabled in (False, True):
        with pytest.raises(AppError, match="TabPFN"):
            projects.update(project["id"], {**project["contract"], "advisor": {"enabled": enabled}})
    projects.update(project["id"], {**project["contract"], "model": "gpt-6-luna",
                    "reasoning_effort": "max"})
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert "advisor" not in config and "advisor_runtime" not in launch
    with zipfile.ZipFile(bundle) as archive:
        assert not any("advisor" in name for name in archive.namelist())
    assert config["codex"]["model"] == "gpt-6-luna" and config["codex"]["reasoning_effort"] == "max"
    assert config["codex"]["generator_pool"] == []
    assert config["search"]["algorithm"] == "ab-mcts-a"
    assert '"advisor"' not in config["forest"]["statement"]
    other = tmp_path / "tampered"
    extract_verified(bundle, other)
    from hpc_forest.core import ForestError
    with pytest.raises(ForestError, match="TabPFN"):
        prepare_project(other, {**launch, "advisor": {"enabled": False}})


RETIRED_RUNTIME = ("Le profil ROMEO contient advisor_runtime, retiré avec TabPFN. "
                   "Sauvegardez romeo.json puis retirez ce réglage pour les nouvelles missions.")


def test_retired_runtime_profile_is_refused_at_launch_and_bundle_checkpoints(application, monkeypatch):
    store, settings, projects, prepared, missions = application
    retired = {**settings, "profiles": {"cpu": {**settings["profiles"]["cpu"], "advisor_runtime": {}}}}
    atomic_json(store.root / "romeo.json", retired)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("hpc_forest.webapp.execution.require_identity",
                      lambda value: pytest.fail("The profile is refused before the model identity"))
        with pytest.raises(AppError) as caught:
            missions.launch(prepared["id"])
    assert str(caught.value) == RETIRED_RUNTIME and store.list("mission") == []
    atomic_json(store.root / "romeo.json", settings)
    mission = missions.launch(prepared["id"])
    # The bundle checks the profile after the search settings, before the AB-MCTS-M requirement.
    monkeypatch.setattr("hpc_forest.webapp.execution.search_settings",
                        lambda contract: {"algorithm": "ab-mcts-m", "reward_prior": None})
    with pytest.raises(AppError) as caught:
        freeze_bundle(store, mission, retired)
    assert str(caught.value) == RETIRED_RUNTIME

    def invalid(contract):
        raise ForestError("Invalid search fixture")
    monkeypatch.setattr("hpc_forest.webapp.execution.search_settings", invalid)
    with pytest.raises(ForestError, match="^Invalid search fixture$"):
        freeze_bundle(store, mission, retired)


@pytest.mark.parametrize("entry", catalog(), ids=lambda m: m["id"])
def test_model_choice_pins_native_argv_requests_responses_and_channels(application, tmp_path, monkeypatch, entry):
    store, settings, projects, prepared, missions = application
    project = store.get(prepared["project_id"])
    for effort in entry["efforts"]:
        projects.update(project["id"], {**project["contract"], "model": entry["id"], "reasoning_effort": effort})
        selected = projects.prepare(project["id"])
        mission = missions.launch(selected["id"])
        bundle, launch = freeze_bundle(store, mission, settings)
        root = tmp_path / ("forest-app-" + mission["id"])
        extract_verified(bundle, root)
        config = prepare_project(root, launch)
        config["codex"]["mailbox_dir"] = str(root / "mailbox")
        channel = root / "mailbox"
        initialize_channel(channel, launch["session_id"], "test", model=entry["id"], effort=effort)
        check_channel(channel, launch["session_id"], model=entry["id"], effort=effort)
        with pytest.raises(InfrastructureError):
            check_channel(channel, launch["session_id"], model="gpt-6-luna", effort="ultra")
        task = Mission("m", "t", "q", 1, "A", "base", None, "R/A", 1, 1, str(root / "source"))
        request = make_request(task, {"deadline": time.time() + 300}, config)
        validate_request(request, launch["session_id"], request["nonce"], model=entry["id"], effort=effort)
        envelope = response_envelope(request, "a" * 64)
        assert envelope["model"] == entry["id"] and envelope["reasoning_effort"] == effort
        monkeypatch.setattr(shutil, "which", lambda _: "codex")
        argv = command_for(request, root / "generation")
        assert argv[argv.index("--model") + 1] == entry["id"]
        assert f'model_reasoning_effort="{effort}"' in argv
        with pytest.raises(InfrastructureError):
            validate_request({**request, "reasoning_effort": "wrong"}, launch["session_id"], request["nonce"],
                             model=entry["id"], effort=effort)


def test_dsh_connection_is_required_for_primary_or_generator_before_launch(application):
    from hpc_forest.model_policy import DSH_MODEL

    store, settings, projects, prepared, missions = application
    settings.pop("dsh_romeo")
    atomic_json(store.root / "romeo.json", settings)
    project = store.get(prepared["project_id"])
    primary = {"model": project["contract"]["model"], "reasoning_effort": project["contract"]["reasoning_effort"]}
    deepseek = {"model": DSH_MODEL, "reasoning_effort": "high"}
    for chosen, pool in ((deepseek, []), (primary, [primary, deepseek])):
        projects.update(project["id"], {**project["contract"], **chosen, "generator_pool": pool})
        selected = projects.prepare(project["id"])
        with pytest.raises(AppError, match="dsh_romeo"):
            missions.launch(selected["id"])
    assert store.list("mission") == []
    assert missions.availability()["dsh_romeo_configured"] is False


def test_dsh_bundle_pins_connection_without_copying_a_key(application, tmp_path):
    from hpc_forest.model_policy import DSH_MODEL

    store, settings, projects, prepared, missions = application
    project = store.get(prepared["project_id"])
    projects.update(project["id"], {**project["contract"], "model": DSH_MODEL, "reasoning_effort": "none"})
    selected = projects.prepare(project["id"])
    mission = missions.launch(selected["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert launch["dsh_romeo"] == settings["dsh_romeo"]
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert config["codex"]["dsh_romeo"] == settings["dsh_romeo"]
    assert config["codex"]["reasoning_effort"] == "none"
    assert missions.availability()["dsh_romeo_configured"] is True
    arguments = job_arguments(mission, settings, launch, file_digest(bundle))
    assert "ROMEO_LLM_KEY" in arguments["command"]
    assert "show-key" not in arguments["command"] and "--launch" not in arguments["command"]
    gate = {"schema": "forest-app-authorization-v1", "mission_id": launch["id"],
            "session_id": launch["session_id"], "next_model": launch["model"], "reasoning_effort": launch["effort"],
            "dsh_romeo": launch["dsh_romeo"], "expires_at": time.time() + 600,
            "manifest_sha256": file_digest(root / "launch.json")}
    validate_authorization(root / "authorization.json", gate, {launch["id"]})
    with pytest.raises(InfrastructureError, match="dsh-romeo"):
        validate_authorization(root / "authorization.json", {**gate, "dsh_romeo": None}, {launch["id"]})


def test_invalid_dsh_settings_do_not_disable_openai_missions(application):
    store, settings, _, prepared, missions = application
    settings["dsh_romeo"] = {"base_url": "http://localhost:11318/v1", "api_key_file": "/private/key"}
    atomic_json(store.root / "romeo.json", settings)
    assert missions.availability()["configured"] is True
    assert missions.availability()["dsh_romeo_configured"] is False
    mission = missions.launch(prepared["id"])
    _, launch = freeze_bundle(store, mission, settings)
    assert "dsh_romeo" not in launch


class Connector:
    def __init__(self, fail_submit=False):
        self.calls = []
        self.fail_submit = fail_submit
        self.listing = []

    async def upload(self, local, remote):
        assert local.is_file() and remote.endswith(".zip")

    async def call(self, name, /, **kwargs):
        self.calls.append(name)
        if name == "job_prepare":
            return {"ok": True, "plan_id": "p", "submittable": True,
                    "script": "#SBATCH --job-name=" + kwargs["name"] + "\n" + kwargs["command"],
                    "resolved": {"arch": kwargs["arch"], "workdir": kwargs["workdir"],
                                 "total_cpus": 2, "total_gpus": 0, "time": "00:40:00", "mem_gb": 8}}
        if name == "job_submit":
            if self.fail_submit:
                raise TimeoutError("Unknown outcome")
            return {"ok": True, "job_id": "123"}
        if name == "list_jobs":
            return {"ok": True, "submitted_via_mcp": self.listing}
        raise AssertionError(name)


def test_double_click_and_restart_never_submit_twice(application):
    store, settings, _, prepared, missions = application
    record = missions.launch(prepared["id"])
    assert missions.launch(prepared["id"])["id"] == record["id"]
    client = Connector(fail_submit=True)
    with pytest.raises(TimeoutError):
        asyncio.run(missions.start(client, record, settings))
    assert missions.get(record["id"])["state"] == "submitting"
    restarted = Missions(Store(store.root), Campaigns(Store(store.root)))
    asyncio.run(restarted.reconcile(client, restarted.get(record["id"])))
    assert restarted.get(record["id"])["state"] == "submitting"
    client.listing = [{"name": "fa-" + record["id"][:20], "job_id": 123}]
    asyncio.run(restarted.reconcile(client, restarted.get(record["id"])))
    assert restarted.get(record["id"])["job_id"] == "123"
    assert client.calls.count("job_submit") == 1
    assert restarted.launch(prepared["id"])["id"] == record["id"]


OPENMP = ("distributed", "cpu_bind", "omp_places", "omp_proc_bind")


def slurm_plan(arguments, plan_id):
    """The plan the connector prepares: it resolves exactly the requested job arguments."""
    resolved = {"arch": arguments["arch"], "workdir": arguments["workdir"], "mem_gb": arguments["mem_gb"],
                "total_cpus": arguments["cpus_per_task"], "total_gpus": arguments["gpus_per_node"],
                "time": arguments["time_limit"], **{key: arguments[key] for key in OPENMP if key in arguments}}
    return {"ok": True, "plan_id": plan_id, "submittable": True, "resolved": resolved,
            "script": "#SBATCH --job-name=" + arguments["name"] + "\n" + arguments["command"] + "\n"}


class ResolvingConnector:
    def __init__(self):
        self.calls = []

    async def upload(self, local, remote):
        self.calls.append(("upload", remote))

    async def call(self, name, /, **kwargs):
        self.calls.append((name, kwargs))
        if name == "job_prepare":
            return slurm_plan(kwargs, "current-plan")
        if name == "job_submit":
            return {"ok": True, "job_id": "456"}
        raise AssertionError(name)


@pytest.mark.parametrize("previous_launcher", [True, False])
def test_a_plan_from_the_previous_launcher_is_prepared_again_before_submission(application,
                                                                               previous_launcher):
    store, settings, projects, old_prepared, missions = application
    project = store.get(old_prepared["project_id"])
    projects.update(project["id"], project["contract"] | {"execution_validation": {"cpus_per_task": 4}})
    record = missions.launch(projects.prepare(project["id"])["id"])
    bundle, launch = freeze_bundle(store, record, settings)
    current = job_arguments(record, settings, launch, file_digest(bundle))
    saved = current
    if previous_launcher:
        # Before srun: no OpenMP options, and the shell program was the command itself.
        saved = {key: value for key, value in current.items() if key not in OPENMP}
        saved["command"] = shlex.split(current["command"])[2]
    atomic_json(bundle.parent / "slurm-plan.json", slurm_plan(saved, "saved-plan"))
    # The application stopped after job_prepare, before job_submit.
    missions.update(record["id"], state="planned", plan_id="saved-plan", launch=launch,
                    bundle_sha256=file_digest(bundle), connection=settings,
                    remote_root=settings["base_dir"] + "/forest-app-" + record["id"])
    client = ResolvingConnector()
    asyncio.run(missions.start(client, missions.get(record["id"]), settings))
    mission = missions.get(record["id"])
    assert (mission["state"], mission["job_id"], mission["submitted"]) == ("queued", "456", True)
    names = [name for name, _ in client.calls]
    if previous_launcher:
        assert names == ["upload", "job_prepare", "job_submit"]
        assert {key: client.calls[1][1][key] for key in OPENMP} == {key: current[key] for key in OPENMP}
        assert client.calls[2][1] == {"plan_id": "current-plan", "confirm": True}
        assert json.loads((bundle.parent / "slurm-plan.json").read_text())["plan_id"] == "current-plan"
    else:
        assert names == ["job_submit"] and client.calls[0][1]["plan_id"] == "saved-plan"


def test_launch_authorization_binds_model_session_digest_and_expiry(application, tmp_path):
    store, settings, _, prepared, missions = application
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    gate = {"mission_id": mission["id"], "session_id": launch["session_id"],
            "next_model": launch["model"], "reasoning_effort": launch["effort"],
            "expires_at": time.time() + 60, "manifest_sha256": file_digest(root / "launch.json")}
    path = root / "authorization.json"
    validate_authorization(path, gate, {mission["id"]})
    for changes in ({"expires_at": 1}, {"next_model": "gpt-6-astra"}, {"session_id": "a" * 32}):
        with pytest.raises(InfrastructureError):
            validate_authorization(path, {**gate, **changes}, {mission["id"]})


def test_worker_dependency_gate_checks_the_application_authorization(application, tmp_path):
    from hpc_forest.codex_process import check_dependencies

    store, settings, _, prepared, missions = application
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    gate = {"schema": "forest-app-authorization-v1", "mission_id": mission["id"],
            "session_id": launch["session_id"], "next_model": launch["model"],
            "reasoning_effort": launch["effort"], "expires_at": time.time() + 60,
            "manifest_sha256": file_digest(root / "launch.json")}
    receipt = root / "authorization.json"
    atomic_json(receipt, gate)
    assert check_dependencies(receipt, {mission["id"]}) == gate
    atomic_json(receipt, {**gate, "expires_at": 1})
    with pytest.raises(InfrastructureError, match="expired application mission authorization"):
        check_dependencies(receipt, {mission["id"]})


@pytest.mark.parametrize("command", ["/usr/bin/program", "../program", "python3", "python3 -m package",
                                     "python3 ../outside.py", "perl script.pl", ""])
def test_benchmark_requires_a_project_executable(command):
    with pytest.raises(AppError):
        executable({"benchmark_command": command})


def test_source_scope_and_remote_archive_paths_are_checked(tmp_path):
    with pytest.raises(AppError):
        editable_files({"contract": {"editable_paths": ["tests"]}, "files": [{"path": "tests/test.cpp"}]})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../outside", "bad")
    archive = tmp_path / "view.zip"
    archive.write_bytes(buffer.getvalue())
    with pytest.raises(AppError):
        extract_verified(archive, tmp_path / "view")


def test_failed_snapshot_download_does_not_claim_completion(application):
    _, _, _, prepared, missions = application
    mission = missions.launch(prepared["id"])
    mission = missions.update(mission["id"], job_id="123", state="running", remote_root="/scratch/mission")
    class Pending:
        async def call(self, name, **kwargs):
            if name == "job_status":
                return {"finished": True, "state": "COMPLETED"}
            return {"content": json.dumps({"job_id": "123", "state": "completed", "pipeline_complete": True})}

        async def download(self, *args):
            raise OSError("network")
    asyncio.run(missions.refresh(Pending(), mission))
    assert missions.get(mission["id"])["state"] == "collecting"
    assert missions.get(mission["id"])["sync_error"]


class PagedFile:
    """read_remote_file as the ROMEO MCP serves it: at most `limit` lines and `max_chars` per call."""
    def __init__(self, text):
        self.lines, self.reads = text.splitlines(keepends=True), []

    async def call(self, name, **kwargs):
        if name != "read_remote_file":
            raise InfrastructureError("Slurm observation incomplete")
        offset, limit = kwargs["offset"], kwargs["limit"]
        self.reads.append((offset, limit))
        content = "".join(self.lines[offset - 1:offset - 1 + limit])
        return {"ok": True, "content": content[:kwargs["max_chars"]], "total_lines": str(len(self.lines)),
                "truncated": len(content) > kwargs["max_chars"]}

    async def download(self, *args):
        raise OSError("not needed here")


def test_refresh_reads_a_progress_file_longer_than_one_page(application):
    _, _, _, prepared, missions = application
    mission = missions.launch(prepared["id"])
    mission = missions.update(mission["id"], job_id="123", state="running", remote_root="/scratch/mission")
    progress = {"job_id": "123", "state": "confirming", "trials": list(range(2500))}
    client = PagedFile(json.dumps(progress, indent=2) + "\n")
    asyncio.run(missions.refresh(client, mission))
    assert missions.get(mission["id"])["progress"] == progress
    assert missions.get(mission["id"])["state"] == "confirming"
    assert [offset for offset, _ in client.reads] == [1, 1001, 2001]


def test_remote_text_rereads_a_page_cut_by_the_character_bound():
    text = json.dumps({"notes": ["x" * 100] * 1500}, indent=2) + "\n"
    client = PagedFile(text)
    assert asyncio.run(read_remote_text(client, "/scratch/mission/progress.json")) == text
    assert {limit for _, limit in client.reads} == {1000, 500, 250}
    with pytest.raises(ValueError, match="character bound"):
        asyncio.run(read_remote_text(PagedFile("x" * 50000 + "\n"), "/scratch/mission/progress.json"))


@pytest.mark.parametrize("inner,message", [
    (AppError("Le suivi distant appartient à un autre job."), "Le suivi distant appartient à un autre job."),
    (json.JSONDecodeError("Expecting value", "{", 1), "JSONDecodeError: connexion ROMEO à réessayer"),
])
def test_monitor_reports_the_error_inside_the_client_task_groups(application, inner, message):
    _, _, _, prepared, missions = application
    mission = missions.launch(prepared["id"])
    missions.update(mission["id"], job_id="123", state="running", remote_root="/scratch/mission",
                    connection={"codex_config": "romeo.toml"})

    class Wrapped:
        """The MCP stdio client wraps an error raised in its body in nested task groups."""
        def __init__(self, config):
            self.config = config

        async def __aenter__(self):
            raise ExceptionGroup("outer", [ExceptionGroup("inner", [inner])])

        async def __aexit__(self, *args):
            return False

    missions.connector = Wrapped
    asyncio.run(missions.tick())
    record = missions.get(mission["id"])
    assert record["last_error"].startswith(message) and record["attempts"] == 1


def test_mixed_pool_survives_freeze_mailbox_native_routing_and_restart(application, tmp_path, monkeypatch):
    from hpc_forest.codex_mailbox import publish_request, wait_response
    from hpc_forest.codex_worker import Worker
    from hpc_forest.model_policy import generator_pool, require_request_identity
    from hpc_forest.webapp.runner_support import SharedFiles

    store, settings, projects, old_prepared, missions = application
    project = store.get(old_prepared["project_id"])
    pool = [{"model": "gpt-6-luna", "reasoning_effort": "max"},
            {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
            {"model": "gpt-6-astra", "reasoning_effort": "max"}]
    projects.update(project["id"], {**project["contract"], "model": "gpt-6-luna", "reasoning_effort": "max",
        "generator_pool": pool, "search": {"algorithm": "ab-mcts-a", "distribution": "beta"},
        "evolution": {"enabled": True}})
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert config["evolution"]["enabled"] and config["search"]["distribution"] == "beta"
    assert generator_pool(config["codex"]) == generator_pool({**pool[0], "generator_pool": pool})
    gate = {"schema": "forest-app-authorization-v1", "mission_id": launch["id"],
        "session_id": launch["session_id"], "next_model": launch["model"], "reasoning_effort": launch["effort"],
        "generator_pool": launch["generator_pool"], "expires_at": time.time() + 300,
        "manifest_sha256": file_digest(root / "launch.json")}
    receipt = root / "authorization.json"
    atomic_json(receipt, gate)
    validate_authorization(receipt, gate, {launch["id"]})
    with pytest.raises(InfrastructureError, match="pool"):
        validate_authorization(receipt, {**gate, "generator_pool": []}, {launch["id"]})
    channel = root / "campaign/mailbox"
    initialize_channel(channel, launch["session_id"], "test", generators=pool)
    remote_root = "/scratch/forest-app-" + launch["id"]

    class MappedFiles(SharedFiles):
        def owned(self, path):
            if str(path).startswith(remote_root + "/"):
                path = root / str(path)[len(remote_root) + 1:]
            return super().owned(path)

    worker_args = (MappedFiles(root), remote_root + "/campaign/mailbox", launch["session_id"], root / "worker", receipt, {launch["id"]})
    calls = []

    def native(request, sha, output, *_):
        require_request_identity(request, config["codex"])
        monkeypatch.setattr(shutil, "which", lambda _: "codex")
        argv = command_for(request, output)
        assert argv[argv.index("--model") + 1] == request["model"]
        assert "--ephemeral" in argv and "resume" not in argv
        calls.append(request["model"])
        return response_envelope(request, sha, data={"offline_fixture": True}, error=None,
            infrastructure_error=False, usage={"tokens": 0, "token_accounting": "exact", "llm_calls": 0})

    monkeypatch.setattr("hpc_forest.codex_worker.run_codex", native)
    worker = Worker(*worker_args, generators=pool, defer_diagnostics=True)
    for i, selected in enumerate(pool):
        task = Mission("m" + str(i), "e1:T1", "q", 1, "T1", "base", None, "R/T1", 1, i, str(root / "source"),
            generator=selected, search_action="T1|" + selected["model"] + "|" + selected["reasoning_effort"])
        request = make_request(task, {"deadline": time.time() + 60,
            "research_tree": {"role": "T1", "objective": "Offline routing fixture"}}, config)
        sha = publish_request(channel, request)
        assert asyncio.run(worker.handle(request["nonce"] + ".request.json"))
        assert wait_response(channel, request, sha)["model"] == selected["model"]
        worker = Worker(*worker_args, generators=pool, defer_diagnostics=True)
        assert not asyncio.run(worker.handle(request["nonce"] + ".request.json"))
    assert calls == [p["model"] for p in pool]


@pytest.mark.parametrize("field,value", [("generator_pool", []), ("search", {"algorithm": "sequential-refinement"}),
                                       ("evolution", {"enabled": False})])
def test_changed_frozen_search_contract_is_rejected(application, tmp_path, field, value):
    store, settings, projects, prepared, missions = application
    project = store.get(prepared["project_id"])
    primary = {"model": project["contract"]["model"], "reasoning_effort": project["contract"]["reasoning_effort"]}
    projects.update(project["id"], {**project["contract"], "generator_pool": [primary,
        {"model": "gpt-6-luna", "reasoning_effort": "max"}], "evolution": {"enabled": True}})
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    with pytest.raises(InfrastructureError, match="Search policy or generator pool"):
        prepare_project(root, {**launch, field: value})


def test_optional_m_requires_an_explicit_remote_profile(application):
    store, settings, projects, prepared, missions = application
    project = store.get(prepared["project_id"])
    projects.update(project["id"], {**project["contract"], "search": {"algorithm": "ab-mcts-m"}})
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    with pytest.raises(AppError, match="sakana-m"):
        freeze_bundle(store, mission, settings)
    settings["profiles"]["cpu"]["search_algorithms"] = ["ab-mcts-m"]
    _, manifest = freeze_bundle(store, mission, settings)
    assert manifest["search"]["algorithm"] == "ab-mcts-m"


def synced_view(folder, label):
    """A minimal downloaded view: an empty Forest registry and one source file."""
    folder.mkdir()
    db = sqlite3.connect(folder / "registry.sqlite3")
    try:
        db.executescript("""
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE trials(id TEXT, trial_id TEXT, tree_id TEXT, role TEXT, state TEXT,
                                mission TEXT, result TEXT, created REAL, epoch INTEGER);
            CREATE TABLE evaluations(id INTEGER, experiment_id TEXT, phase TEXT, payload TEXT,
                                     created REAL, epoch INTEGER);
            CREATE TABLE events(id INTEGER, kind TEXT, payload TEXT, created REAL);""")
        db.executemany("INSERT INTO metadata VALUES(?,?)",
                       [("current_epoch", "1"), ("status", json.dumps("running")), ("config", "{}")])
        db.commit()
    finally:
        db.close()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.write(folder / "registry.sqlite3", "registry.sqlite3")
        archive.writestr("worktrees/T1/src/main.cpp", "// " + label + "\n")
    return buffer.getvalue()


def test_unchanged_views_are_not_reinstalled_and_stale_copies_are_removed(application, tmp_path):
    store, _, _, prepared, missions = application
    mission = missions.launch(prepared["id"])
    archive = store.root / "missions" / mission["id"] / "view.zip"
    archive.parent.mkdir(parents=True, exist_ok=True)
    first, second, third = (synced_view(tmp_path / name, name) for name in ("first", "second", "third"))
    installed = []
    for content in (first, first, second, third):
        archive.write_bytes(content)
        missions.install_view(missions.get(mission["id"]), archive)
        campaign = store.get(missions.get(mission["id"])["campaign_id"], "campaign")
        installed.append(Path(campaign["source_root"]).name)
    assert installed[0] == installed[1]  # Identical bytes are not extracted again.
    assert len(set(installed)) == 3
    # Only the current copy and its predecessor remain.
    assert {p.name for p in archive.parent.glob("view-*")} == {installed[2], installed[3]}


class StopMonitor(BaseException):
    """Ends a monitor loop from a test; ordinary failures must not stop it."""


def test_monitor_survives_a_transient_storage_failure(application):
    *_, missions = application
    ticks = []

    async def tick():
        ticks.append(len(ticks))
        if len(ticks) == 1:
            missions.wake()
            raise sqlite3.OperationalError("database is locked")
        raise StopMonitor

    missions.tick = tick
    with pytest.raises(StopMonitor):
        asyncio.run(missions.monitor())
    assert len(ticks) == 2


def test_route_threads_wake_the_monitor_through_its_event_loop(application):
    *_, missions = application
    ticks = []

    async def tick():
        ticks.append(len(ticks))
        if len(ticks) == 2:
            raise StopMonitor

    missions.tick = tick

    async def scenario():
        monitor = asyncio.create_task(missions.monitor())
        while not ticks:
            await asyncio.sleep(0.01)
        await asyncio.to_thread(missions.wake)  # As a synchronous FastAPI route does.
        await asyncio.wait_for(monitor, timeout=5)

    # Debug mode rejects any loop operation made from a foreign thread.
    with pytest.raises(StopMonitor):
        asyncio.run(scenario(), debug=True)
    assert len(ticks) == 2


def protected_sample(tmp_path, monkeypatch, seconds, *, timed=True):
    """The time ProjectEvaluator keeps from the protected runner's report of one sample."""
    monkeypatch.setattr(Evaluator, "_sample", lambda self, item, index: (
        item[0].times.append(9.0) if timed else None))
    (tmp_path / "sample-0.log").write_text(json.dumps({"seconds": seconds}), encoding="utf8")
    outcome = SimpleNamespace(times=[])
    ProjectEvaluator.__new__(ProjectEvaluator)._sample((outcome, {}, tmp_path), 0)
    return outcome.times


@pytest.mark.parametrize("seconds", [True, False, 0, -0.5, float("inf"), float("nan"), "0.5", None])
def test_protected_project_samples_need_a_positive_finite_time(tmp_path, monkeypatch, seconds):
    with pytest.raises(InfrastructureError, match="^Invalid protected project measurement$"):
        protected_sample(tmp_path, monkeypatch, seconds)


def test_protected_project_samples_keep_the_reported_time(tmp_path, monkeypatch):
    assert protected_sample(tmp_path, monkeypatch, 0.25) == [0.25]
    assert protected_sample(tmp_path, monkeypatch, 3) == [3]
    assert protected_sample(tmp_path, monkeypatch, None, timed=False) == []
    with pytest.raises(OverflowError):  # math.isfinite overflows; never read as invalid.
        protected_sample(tmp_path, monkeypatch, 10**400)


def test_diagnostic_profilers_follow_the_architecture_and_the_profile(application, tmp_path):
    store, settings, projects, prepared, missions = application
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    digest = file_digest(bundle)
    gpu = {**settings, "profiles": {"gpu": {**settings["profiles"]["cpu"], "architecture": "aarch64"}}}
    command = job_arguments(mission, gpu, {**launch, "target": "gpu"}, digest)["command"]
    assert "spack load --sh /ogu2xf5y5p4jpnkb2qyw22wtbum2lqnu" in command and "inu4pfx" not in command
    chosen = {**settings, "profiles": {"cpu": {**settings["profiles"]["cpu"],
                                               "diagnostic_spack_packages": ["maqao@=2026.1.1"]}}}
    command = job_arguments(mission, chosen, launch, digest)["command"]
    assert "spack load --sh maqao@=2026.1.1" in command and "inu4pfx" not in command
    none = {**settings, "profiles": {"cpu": {**settings["profiles"]["cpu"], "diagnostic_spack_packages": []}}}
    assert "spack load" not in job_arguments(mission, none, launch, digest)["command"]
    for wrong in ("/hash; rm -rf ~", ["a b"], [7], ["$(id)"], ["--only=dependencies"], ["/h"] * 9):
        bad = {**settings, "profiles": {"cpu": {**settings["profiles"]["cpu"], "diagnostic_spack_packages": wrong}}}
        atomic_json(store.root / "romeo.json", bad)
        with pytest.raises(AppError, match="diagnostic_spack_packages"):
            missions.settings()


@pytest.mark.skipif(os.name != "posix", reason="The mission job runs under bash on a Linux node")
def test_a_missing_profiler_never_stops_the_job(tmp_path):
    """The load lines run under the job's `set -eu`: success, refusal and no spack."""
    import subprocess

    from hpc_forest.webapp.execution import diagnostic_loads

    loads = "\n".join(diagnostic_loads(["/inu4pfxxynd7yw3gqabj5xsa27nfv6qk"]))
    fakes = {"loaded": 'spack() { echo "export FOREST_FAKE_TOOL=1;"; }',
             "refused": 'spack() { echo "Error: unknown hash" >&2; return 1; }',
             "garbled": 'spack() { echo "not ( shell"; }', "absent": ""}
    for case, fake in fakes.items():
        script = "\n".join(["set -euo pipefail", "unset -f spack 2>/dev/null || true", "PATH=/nonexistent", fake,
                            loads, 'echo "continued ${FOREST_FAKE_TOOL:-0}"'])
        result = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (case, result.stderr)
        assert result.stdout.strip() == ("continued 1" if case == "loaded" else "continued 0"), case
        assert ("non chargé" in result.stderr) is (case != "loaded"), case
