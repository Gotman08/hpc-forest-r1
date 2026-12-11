"""Reliable measurements: campaign seed, search remeasurement, holdout workloads."""
import copy
import platform
import shutil
import statistics
import time

import pytest

from hpc_forest.config import DEFAULT, config_from_data
from hpc_forest.core import ForestError, InfrastructureError, atomic_json, file_digest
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
                "expected_result": "Correct on every test", "duration_minutes": 10,
                "execution_validation": None,  # The historical one-core profile,
                "model": "gpt-6-luna", "reasoning_effort": "max"}  # with the OpenAI path.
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


# Search remeasurement and holdout workloads, on real timed Python programs.

SLOW, FAST = 0.25, 0.02


def program(seconds, *, value="value 1", counter=None, fast_runs=0, fail_after=None, holdout=None):
    """A timed workload: sleep, print a value. counter counts its runs across processes."""
    lines = ["import pathlib, sys, time", "runs = 0"]
    if counter:
        lines += [f"counter = pathlib.Path({str(counter)!r})",
                  "runs = int(counter.read_text()) if counter.exists() else 0",
                  "counter.write_text(str(runs + 1))"]
    if fail_after is not None:
        lines.append(f"sys.exit(3) if runs >= {fail_after} else None")
    lines.append(f"seconds = {FAST!r} if runs < {fast_runs} else {seconds!r}")
    if holdout:
        lines.append(f"seconds = {holdout[0]!r} if sys.argv[1:] == ['holdout'] else seconds")
        lines.append(f"sys.exit(4) if sys.argv[1:] == ['holdout'] and {holdout[1]!r} else None")
    lines += ["time.sleep(seconds)", f"print({value!r})"]
    return "\n".join(lines) + "\n"


def remeasure_setup(tmp_path, reference_program=None, *, guard=True, **protocol):
    from test_protocol_v2 import evaluator_for

    from hpc_forest.gitops import git

    root, base, evaluator = evaluator_for(tmp_path, reference_program or program(SLOW), **protocol)
    if not guard:
        # The workload counts its own runs in a file: the cross-run state that the source
        # guard refuses in a Python candidate. The guard is not under test here.
        evaluator.guard = None
    reference = evaluator.evaluate("baseline-e1", 1, root / "repo", base, None)
    assert reference.correct is True
    path = root / "worktrees" / "reference"
    git(root / "repo", "worktree", "add", "--detach", str(path), base)
    spec = {"experiment": "baseline-e1", "worktree": str(path), "commit": base}
    return root, evaluator, reference, spec


def candidate(root, evaluator, reference, spec, text, name="e1-T1-1"):
    from test_protocol_v2 import commit_program

    commit = commit_program(root, text)
    return evaluator.evaluate(name, 1, root / "repo", commit, reference.median_seconds,
                              reference_output=reference.output_sha256, reference=spec)


def test_a_promising_candidate_is_scored_on_fresh_interleaved_samples(tmp_path):
    root, evaluator, reference, spec = remeasure_setup(tmp_path)
    outcome = candidate(root, evaluator, reference, spec, program(FAST))
    record = outcome.search_remeasure
    assert outcome.correct is True and record["status"] == "completed" and record["pairs"] == 3
    assert len(record["screening_times"]) == 3 and outcome.times == record["times"]
    assert len(record["reference_times"]) == 3 and outcome.output_verification == "verified"
    expected = 1 / (1 + outcome.median_seconds / statistics.median(record["reference_times"]))
    assert outcome.score == pytest.approx(expected)
    assert record["gain"] > 0.5 and record["lower_bound"] > 0.03 and record["established"] is True
    assert record["upper_bound"] >= record["gain"] >= record["lower_bound"]
    # The reference is built once per epoch, in its own folder; later series warm it up.
    second = candidate(root, evaluator, reference, spec, program(FAST, value="value 1 "), "e1-T1-2")
    assert second.search_remeasure["status"] == "completed"
    folder = root / "logs/e1/baseline-e1/search-remeasure"
    assert [p.name for p in folder.iterdir()] == ["attempt-001"]
    assert (folder / "attempt-001/series-3-warmup-0.log").exists() is False  # warmups=0
    assert len(evaluator.search_references[1]["item"][0].times) == 0


def test_a_lucky_screening_does_not_reach_the_tree(tmp_path):
    root, evaluator, reference, spec = remeasure_setup(tmp_path, guard=False)
    lucky = program(SLOW, counter=tmp_path / "runs", fast_runs=3)
    outcome = candidate(root, evaluator, reference, spec, lucky)
    record = outcome.search_remeasure
    assert record["screening_gain"] > 0.5 and record["status"] == "completed"
    assert abs(record["gain"]) < 0.25 and record["established"] is False
    # Scored on the fresh samples: about the reference, far from the lucky screening.
    assert outcome.score < 0.6 and min(outcome.times) > SLOW


def test_a_candidate_without_a_claimed_gain_keeps_its_screening(tmp_path):
    root, evaluator, reference, spec = remeasure_setup(tmp_path)
    outcome = candidate(root, evaluator, reference, spec, program(SLOW, value="value 1 "))
    assert outcome.correct is True and outcome.search_remeasure is None
    assert outcome.score == pytest.approx(1 / (1 + outcome.median_seconds / reference.median_seconds))


@pytest.mark.parametrize("protocol", [{"search_remeasure": 0}, {"version": 1}])
def test_remeasurement_is_off_without_pairs_or_before_protocol_2(tmp_path, protocol):
    root, evaluator, reference, spec = remeasure_setup(tmp_path, **protocol)
    outcome = candidate(root, evaluator, reference, spec, program(FAST))
    assert outcome.correct is True and outcome.search_remeasure is None and len(outcome.times) == 3


def test_a_fresh_sample_failure_is_the_candidate_fault(tmp_path):
    root, evaluator, reference, spec = remeasure_setup(tmp_path, guard=False)
    failing = program(FAST, counter=tmp_path / "runs", fail_after=4)
    outcome = candidate(root, evaluator, reference, spec, failing)
    assert outcome.status == "runtime_failed" and outcome.correct is False and outcome.score == 0.0
    assert outcome.search_remeasure["status"] == "candidate_fault" and outcome.times == []


def test_a_failing_reference_is_infrastructure_and_is_rebuilt(tmp_path):
    flag = tmp_path / "break-reference"
    reference_program = (f"import pathlib, sys, time\nsys.exit(5) if pathlib.Path({str(flag)!r}).exists() "
                         f"else None\ntime.sleep({SLOW})\nprint('value 1')\n")
    root, evaluator, reference, spec = remeasure_setup(tmp_path, reference_program)
    flag.write_text("x")
    with pytest.raises(InfrastructureError, match="reference failed"):
        candidate(root, evaluator, reference, spec, program(FAST))
    assert 1 not in evaluator.search_references
    flag.unlink()
    outcome = candidate(root, evaluator, reference, spec, program(FAST, value="value 1 "), "e1-T1-2")
    assert outcome.search_remeasure["status"] == "completed"


def test_an_expired_deadline_keeps_the_screening_score(tmp_path):
    root, evaluator, reference, spec = remeasure_setup(tmp_path)
    original = evaluator.search_remeasure

    def expire(*args, **kwargs):
        evaluator.deadline = time.time() - 1
        try:
            return original(*args, **kwargs)
        finally:
            evaluator.deadline = None

    evaluator.search_remeasure = expire
    outcome = candidate(root, evaluator, reference, spec, program(FAST))
    assert outcome.correct is True and outcome.search_remeasure["status"] == "interrupted_by_deadline"
    assert outcome.times == outcome.search_remeasure["screening_times"]
    assert outcome.score == pytest.approx(1 / (1 + outcome.median_seconds / reference.median_seconds))


def finalists(root, evaluator, base, text):
    from test_protocol_v2 import commit_program

    from hpc_forest.gitops import git

    winner = commit_program(root, text)
    plan = []
    for name, commit in (("baseline-e1", base), ("winner", winner)):
        path = root / "worktrees" / ("final-" + name)
        git(root / "repo", "worktree", "add", "--detach", str(path), commit)
        plan.append({"id": name, "commit": commit, "worktree": str(path), "baseline": name == "baseline-e1"})
    return plan


@pytest.mark.parametrize("holdout,status,failed,slower", [
    ((FAST, False), "measured", False, False),
    ((0.6, False), "measured", False, True),
    ((FAST, True), "runtime_failed", True, False),
])
def test_holdout_workloads_guard_the_final_promotion(tmp_path, holdout, status, failed, slower):
    from test_protocol_v2 import evaluator_for

    from hpc_forest.remeasure import holdout_verdict

    holdouts = [["{python}", "{worktree}/src/program.py", "holdout"]]
    root, base, evaluator = evaluator_for(tmp_path, program(SLOW, holdout=(SLOW, False)),
                                          holdout_benchmarks=holdouts)
    reference, winner = finalists(root, evaluator, base, program(FAST, holdout=holdout))
    record = evaluator.remeasure(reference, winner, 1)
    assert len(record["winner_times"]) == 3 and len(record["holdouts"]) == 1
    result = record["holdouts"][0]
    assert result["status"] == status and result["workload"] == holdouts[0]
    assert holdout_verdict(record) == (failed, slower)
    if status == "measured":
        assert len(result["reference_times"]) == len(result["winner_times"]) == 3
        assert result["output_verification"] == "verified"
        assert (result["upper_bound"] < 0) is slower


def test_holdouts_judge_only_a_series_against_the_contracted_reference(tmp_path):
    from test_protocol_v2 import evaluator_for

    holdouts = [["{python}", "{worktree}/src/program.py", "holdout"]]
    root, base, evaluator = evaluator_for(tmp_path, program(SLOW), holdout_benchmarks=holdouts,
                                          tuned_reference_build=["{python}", "{trusted}/build.py", "{binary}"])
    reference, winner = finalists(root, evaluator, base, program(FAST))
    record = evaluator.remeasure({**reference, "baseline": False}, winner, 1)
    assert record["holdouts"] is None and record["tuned_reference"] is None
    assert len(record["winner_times"]) == 3


def test_without_holdouts_the_final_record_is_unchanged(tmp_path):
    from test_protocol_v2 import evaluator_for

    root, base, evaluator = evaluator_for(tmp_path, program(SLOW))
    reference, winner = finalists(root, evaluator, base, program(FAST))
    record = evaluator.remeasure(reference, winner, 1)
    assert set(record) == {"reference_times", "winner_times", "winner_status", "winner_reason",
                           "output_verification"}


def test_promotion_refuses_a_winner_slower_or_failing_on_a_holdout(tmp_path):
    from types import SimpleNamespace

    from hpc_forest.controller import Controller

    def decide(holdouts, parallel=False):
        stored = {}
        record = {"reference_times": [1.0, 1.0, 1.0], "winner_times": [0.5, 0.5, 0.5],
                  "winner_status": "valid", "winner_reason": "", "output_verification": "verified",
                  "holdouts": holdouts}
        config = {"minimum_gain": 0.03, "seed": 23}
        if parallel:
            config["execution_validation"] = {"parallelism": "gnu_openmp_required"}
        stub = SimpleNamespace(config=config, db=SimpleNamespace(get=stored.get, set=stored.__setitem__),
                               evaluator=SimpleNamespace(remeasure=lambda *args: dict(record)))
        reference, winner = {"experiment_id": "baseline-e1"}, {"experiment_id": "w"}
        plan = [{"id": "baseline-e1"}, {"id": "w"}]
        chosen, improvement, _ = Controller._remeasured(stub, {"id": 1}, plan, reference, winner)
        return chosen["experiment_id"], improvement

    measured = {"status": "measured", "upper_bound": 0.2}
    assert decide([measured]) == ("w", pytest.approx(0.5))
    assert decide([{"status": "cancelled_budget"}]) == ("w", pytest.approx(0.5))
    assert decide([{"status": "measured", "upper_bound": -0.05}]) == ("baseline-e1", 0.0)
    assert decide([{"status": "incorrect"}]) == ("baseline-e1", 0.0)
    assert decide([{"status": "measured", "upper_bound": -0.05}], parallel=True)[0] == "w"
    with pytest.raises(ForestError, match="holdout"):
        decide([{"status": "runtime_failed"}], parallel=True)


# Application contract: holdout workload and tuned reference build.

# The runner accepts only an ELF executable built by the project. A copy of the system
# sleep does not do: rust coreutils (Ubuntu 26.04) dispatch on the name of the binary.
SLEEP_C = b"""#include <stdlib.h>
#include <time.h>
int main(int argc, char **argv) {
    double seconds = argc > 1 ? atof(argv[1]) : 0.0;
    struct timespec pause = {(time_t)seconds, (long)((seconds - (time_t)seconds) * 1e9)};
    return nanosleep(&pause, NULL);
}
"""
SLEEP_BUILD = "cc -O1 -o program sleep.c && sed -n 1p main.cpp > speed.txt && sed -n 2p main.cpp > holdout.txt"
TUNED_BUILD = "cc -O2 -o program sleep.c && echo 0.1 > speed.txt && echo 0.2 > holdout.txt"


def sleep_contract(contract, **changes):
    return contract | {"build_command": SLEEP_BUILD, "test_command": "true",
                       "benchmark_command": './program "$(cat speed.txt)"',
                       "editable_paths": ["main.cpp"], **changes}


def test_application_holdout_must_run_the_measured_executable(application):
    _, _, _, _, contract = application
    base = sleep_contract(contract)
    assert validate_contract(base)["holdout_benchmark_command"] == ""
    assert validate_contract(base)["tuned_build_command"] == ""
    accepted = validate_contract(base | {"holdout_benchmark_command": "./program 2"})
    assert accepted["holdout_benchmark_command"] == "./program 2"
    with pytest.raises(AppError, match="même exécutable"):
        validate_contract(base | {"holdout_benchmark_command": "./other 2"})
    with pytest.raises(AppError, match="guillemets"):
        validate_contract(base | {"tuned_build_command": "g++ 'main.cpp"})


def test_application_remeasure_is_a_bounded_contract_field_frozen_into_the_protocol(application, tmp_path):
    from hpc_forest.remeasure import MAX_SEARCH_REMEASURE

    _, _, _, _, contract = application
    base = sleep_contract(contract)
    assert validate_contract(base)["search_remeasure"] == DEFAULT["protocol"]["search_remeasure"] == 3
    legacy = {key: value for key, value in base.items() if key != "search_remeasure"}
    assert validate_contract(legacy)["search_remeasure"] == 3
    assert validate_contract(base | {"search_remeasure": MAX_SEARCH_REMEASURE})["search_remeasure"] == 20
    for wrong in (-1, MAX_SEARCH_REMEASURE + 1, True, 2.0, "3", None):
        with pytest.raises(AppError, match="remesure"):
            validate_contract(base | {"search_remeasure": wrong})
    _, config = frozen_application(application, tmp_path, base | {"search_remeasure": 0})
    assert config["protocol"]["search_remeasure"] == 0


def frozen_application(application, tmp_path, contract):
    store, settings, projects, _, _ = application
    project = projects.import_files("Sleep fixture", [
        ("main.cpp", b"0.2\n0.2\n"), ("sleep.c", SLEEP_C), ("tests/check.py", b"")])
    projects.update(project["id"], contract)
    prepared = projects.prepare(project["id"])
    mission = Missions(store, Campaigns(store)).launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    return root, prepare_project(root, launch)


def test_application_commands_reach_the_frozen_protocol(application, tmp_path):
    _, _, _, _, contract = application
    root, config = frozen_application(application, tmp_path, sleep_contract(
        contract, holdout_benchmark_command='./program "$(cat holdout.txt)"', tuned_build_command=TUNED_BUILD))
    runner = ["{python}", "{trusted}/project_protocol.py"]
    assert config["protocol"]["holdout_benchmarks"] == [
        runner + ["holdout", "{trusted}", "{worktree}", "{build}", "{phase}"]]
    assert config["protocol"]["tuned_reference_build"] == runner + [
        "tuned-build", "{trusted}", "{worktree}", "{build}", "{phase}"]
    assert config["protocol"]["search_remeasure"] == 3
    statement = config["forest"]["statement"]
    assert "holdout_benchmark_command" not in statement and '"tuned_build_command"' in statement
    _, plain = frozen_application(application, tmp_path / "plain", sleep_contract(contract))
    assert "holdout_benchmarks" not in plain["protocol"] and "tuned_reference_build" not in plain["protocol"]


@pytest.mark.skipif(platform.system() != "Linux" or not shutil.which("cc"),
                    reason="The project runner needs an ELF executable and a C compiler")
def test_application_runner_times_holdout_and_tuned_reference(application, tmp_path):
    from hpc_forest.core import protected_manifest
    from hpc_forest.evaluator import ProjectEvaluator, create_evaluator
    from hpc_forest.gitops import git, initialize_source
    from hpc_forest.remeasure import holdout_verdict

    _, _, _, _, contract = application
    root, config = frozen_application(application, tmp_path, sleep_contract(
        contract, holdout_benchmark_command='./program "$(cat holdout.txt)"', tuned_build_command=TUNED_BUILD))
    config["protocol"].update(confirmation_repetitions=3, timeout_seconds=20)
    config["target_id"] = "remeasure-app-" + tmp_path.name
    campaign = tmp_path / "campaign"
    trusted = campaign / "trusted"
    shutil.copytree(root / "validation", trusted)
    base = initialize_source(root / "source", campaign / "repo")
    (campaign / "repo/src/main.cpp").write_text("0.02\n0.45\n")
    git(campaign / "repo", "commit", "-qam", "faster here, slower on the holdout")
    winner = git(campaign / "repo", "rev-parse", "HEAD")
    evaluator = create_evaluator(campaign, config, protected_manifest(trusted), "remeasure-app")
    assert isinstance(evaluator, ProjectEvaluator)
    plan = []
    for name, commit in (("baseline-e1", base), ("winner", winner)):
        path = campaign / "worktrees" / name
        git(campaign / "repo", "worktree", "add", "--detach", str(path), commit)
        plan.append({"id": name, "commit": commit, "worktree": str(path), "baseline": name == "baseline-e1"})
    record = evaluator.remeasure(plan[0], plan[1], 1)
    assert len(record["winner_times"]) == 3 and record["output_verification"] == "verified"
    holdout = record["holdouts"][0]
    assert holdout["status"] == "measured" and holdout["output_verification"] == "verified"
    assert min(holdout["winner_times"]) > max(holdout["reference_times"])
    assert holdout_verdict(record) == (False, True)
    tuned = record["tuned_reference"]
    assert tuned["status"] == "measured" and tuned["output_verification"] == "verified"
    assert tuned["tuned_gain"] > 0 and tuned["gain"] > 0
    assert max(tuned["winner_times"]) < min(tuned["tuned_times"]) < max(tuned["reference_times"])


def test_application_can_drop_printed_durations_before_comparing_outputs(application, tmp_path):
    from hpc_forest.evaluator import Evaluator, ProjectEvaluator, ignored_lines
    from hpc_forest.webapp.projects import TIME_LINES

    _, _, _, _, contract = application
    assert validate_contract(contract)["output_ignore_pattern"] == ""
    with pytest.raises(AppError, match="lignes ignorées"):
        validate_contract(contract | {"output_ignore_pattern": "(unclosed"})
    _, config = frozen_application(application, tmp_path, sleep_contract(
        contract, output_ignore_pattern=TIME_LINES))
    assert config["app_protocol"]["output_ignore"] == TIME_LINES
    _, plain = frozen_application(application, tmp_path / "plain", sleep_contract(contract))
    assert "output_ignore" not in plain["app_protocol"]

    runs = [b"energie = 8235.4966\nTemps de calcul : 1.27 s\n",
            b"energie = 8235.4966\nTemps de calcul : 1.31 s\n",
            b"energie = 8235.5100\nTemps de calcul : 1.30 s\n"]
    assert ignored_lines(runs[0], TIME_LINES) == b"energie = 8235.4966\n"
    assert ignored_lines(runs[0], None) == runs[0]
    evaluator = object.__new__(ProjectEvaluator)
    evaluator.workload = None
    samples = []
    for index, output in enumerate(runs):
        build = tmp_path / f"build-{index}"
        build.mkdir()
        (build / "benchmark-run.log").write_bytes(output)
        evaluator.config = {"app_protocol": {"output_ignore": TIME_LINES}}
        samples.append(evaluator._sample_output((None, {"build": str(build)}), 0))
    # The original's printed duration no longer hides a changed physical result.
    assert Evaluator._same_output(samples[0], samples[1])
    assert not Evaluator._same_output(samples[0], samples[2])
