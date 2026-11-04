"""CPU compatibility profiles preserve provenance and fail before scoring on mismatch."""
import copy
import json
import shlex
from types import SimpleNamespace

import pytest

from hpc_forest.core import ForestError, InfrastructureError
from hpc_forest.execution_validation import allocation_evidence, cpu_identity, requirements
from hpc_forest.mother import INVESTIGATION_SCHEMA, plan_for
from hpc_forest.webapp.execution import job_arguments, review_plan
from hpc_forest.webapp.paths import AppError


def profile():
    return requirements({"cpus_per_task": 64, "required_threads": 64, "mem_gb": 32,
                         "cpu_vendor": "AuthenticAMD", "cpu_architecture": "x86_64",
                         "omp_proc_bind": "spread", "gcc_version": "14.2.0"})


def observation_inputs():
    return {"affinity": list(range(64)),
            "topology": [{"cpu": i, "core": i % 32, "socket": i // 32} for i in range(64)],
            "environ": {"SLURM_JOB_ID": "123", "SLURM_JOB_NUM_NODES": "1",
                        "SLURM_MEM_PER_NODE": "32768"},
            "hardware": {"architecture": "x86_64", "vendor": "AuthenticAMD",
                         "model": "AMD EPYC 9654 96-Core Processor"},
            "toolchains": {"gcc": "14.2.0", "g++": "14.2.0"}}


def test_optional_constraints_do_not_upgrade_old_contracts():
    original = requirements({"cpus_per_task": 4})
    frozen = copy.deepcopy(original)
    assert requirements(original) == frozen
    assert not {"mem_gb", "cpu_vendor", "cpu_architecture", "gcc_version"} & original.keys()
    expanded = requirements(original | {"mem_gb": 32})
    assert expanded["mem_gb"] == 32 and original == frozen


@pytest.mark.parametrize("change", [{"mem_gb": True}, {"mem_gb": 0}, {"mem_gb": 1537},
    {"mem_gb": "32"}, {"cpu_vendor": []}, {"cpu_vendor": "AMD"},
    {"cpu_architecture": {}}, {"cpu_architecture": "zen3"}, {"gcc_version": 14},
    {"gcc_version": "14.2"}, {"gcc_version": "14.2.0; exit"}])
def test_invalid_profile_cannot_reach_submission(change):
    with pytest.raises(ForestError):
        requirements(profile() | change)


@pytest.mark.parametrize("change,reason", [
    ({"vendor": "GenuineIntel"}, "CPU vendor mismatch"),
    ({"architecture": "aarch64"}, "CPU architecture mismatch"),
])
def test_wrong_machine_is_not_accepted_as_compatible(change, reason):
    inputs = observation_inputs()
    inputs["hardware"].update(change)
    evidence = allocation_evidence(profile(), **inputs)
    assert evidence["status"] == "failed" and reason in evidence["reasons"]


@pytest.mark.parametrize("memory", [None, "8192", "65536", "not-observed"])
def test_memory_request_must_match_frozen_contract(memory):
    inputs = observation_inputs()
    inputs["environ"]["SLURM_MEM_PER_NODE"] = memory
    evidence = allocation_evidence(profile(), **inputs)
    assert evidence["status"] == "failed"
    assert "SLURM memory request mismatch" in evidence["reasons"]


def test_approximation_reports_real_cpu_and_does_not_invent_two_sockets():
    inputs = observation_inputs()
    for row in inputs["topology"]:
        row.update(socket=0, core=row["cpu"])
    evidence = allocation_evidence(profile(), **inputs)
    assert evidence["status"] == "passed"
    assert evidence["sockets"] == [0]
    assert evidence["cpu"]["model"] == "AMD EPYC 9654 96-Core Processor"
    assert evidence["requested_memory_mib"] == 32768
    strict = profile() | {"sockets_per_node": 2}
    assert allocation_evidence(strict, **inputs)["status"] == "failed"


def test_wrong_compiler_is_detected_before_building_candidates():
    inputs = observation_inputs()
    inputs["toolchains"]["g++"] = "13.3.0"
    evidence = allocation_evidence(profile(), **inputs)
    assert evidence["status"] == "failed"
    assert "GCC toolchain version mismatch" in evidence["reasons"]


def test_cpu_identity_excludes_variable_frequency(monkeypatch):
    import hpc_forest.execution_validation as module

    data = {"Architecture:": "x86_64", "Vendor ID:": "AuthenticAMD",
            "Model name:": "AMD EPYC 9654", "CPU MHz:": "2400.01"}

    def run(*args, **kwargs):
        assert kwargs["env"]["LC_ALL"] == "C"
        return SimpleNamespace(returncode=0, stdout=json.dumps({"lscpu": [
            {"field": key, "data": value} for key, value in data.items()]}))

    monkeypatch.setattr(module.subprocess, "run", run)
    first = cpu_identity()
    data["CPU MHz:"] = "3500.15"
    assert first == cpu_identity()
    assert set(first) == {"architecture", "vendor", "model"}


def test_unreadable_cpu_identity_is_an_infrastructure_failure(monkeypatch):
    import hpc_forest.execution_validation as module

    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout="not json"))
    with pytest.raises(InfrastructureError, match="CPU identity"):
        cpu_identity()


def arguments():
    settings = {"base_dir": "/project/test space", "codex_home": "/project/native",
                "profiles": {"cpu": {"python": "/runtime/python"}}}
    launch = {"target": "cpu", "allocation_seconds": 12600, "execution_validation": profile()}
    return job_arguments({"id": "profile-fixture"}, settings, launch, "a" * 64)


def test_openmp_launcher_uses_one_shell_and_requested_memory():
    args = arguments()
    argv = shlex.split(args["command"])
    assert len(argv) == 3 and argv[:2] == ["bash", "-c"]
    assert argv[2].startswith("set -eu\n") and "sha256sum -c" in argv[2]
    assert "'/project/test space/forest-app-profile-fixture'" in argv[2]
    assert (args["cpus_per_task"], args["mem_gb"], args["time_limit"]) == (64, 32, "03:30:00")
    assert args["distributed"] == "openmp" and args["cpu_bind"] == "cores"


@pytest.mark.parametrize("field", [None, "mem_gb", "cpu_bind", "distributed", "omp_proc_bind"])
def test_review_rejects_a_plan_that_drops_resource_or_binding_constraints(field):
    args = arguments()
    resolved = {key: args[key] for key in ["arch", "workdir", "mem_gb", "cpu_bind", "distributed",
                                          "omp_proc_bind", "omp_places"]}
    resolved.update(total_cpus=64, total_gpus=0, time="03:30:00")
    plan = {"submittable": True, "resolved": resolved,
            "script": "#SBATCH --job-name=" + args["name"] + "\n" + args["command"]}
    if field:
        del resolved[field]
        with pytest.raises(AppError, match="plan SLURM"):
            review_plan(plan, args)
    else:
        review_plan(plan, args)


MOTHER_FIELDS = ["phase", "official_statement_as_data", "current_sources_as_data",
                 "automatic_observations_as_data", "target_as_data", "required_schema"]


@pytest.mark.parametrize("phase", ["investigation", "preparation", "synthesis"])
@pytest.mark.parametrize("description", ["", "EPYC 7713 <target>, 2 x 64 cores; measured on EPYC 9654"])
def test_mother_receives_the_declared_target_apart_from_measurements(mother_setup, monkeypatch,
                                                                    phase, description):
    controller, mission, context = mother_setup
    controller.config["forest"] = {"target_description": description}
    requests = []
    reply = dict.fromkeys(INVESTIGATION_SCHEMA["required"] if phase == "investigation"
                          else ["analysis", "A", "B", "C", "G"], "Model text")
    monkeypatch.setattr("hpc_forest.mother.mailbox.publish_request",
                        lambda _channel, request: requests.append(request) or "a" * 64)
    monkeypatch.setattr("hpc_forest.mother.mailbox.wait_response", lambda *_: {
        "usage": {"token_accounting": "exact", "tokens": 17, "llm_calls": 1}, "data": reply})
    assert plan_for(controller, mission, context, phase)["status"] == "complete"
    system, user = (message["content"] for message in requests[0]["messages"])
    payload = json.loads(user)
    if description:
        # Declared by the operator, not measured: never among the automatic observations.
        assert list(payload) == [*MOTHER_FIELDS[:-1], "declared_optimization_target_as_data",
                                 MOTHER_FIELDS[-1]]
        assert payload["declared_optimization_target_as_data"] == description
        assert "EPYC 7713" not in json.dumps(payload["automatic_observations_as_data"]) + system
    else:
        # Without a declared target, Mother's request keeps its previous fields.
        assert list(payload) == MOTHER_FIELDS
