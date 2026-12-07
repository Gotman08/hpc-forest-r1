"""best-graft-v1: greedy targeted grafts on the fastest measured program, then confirmation.

Offline native Mother turns only. TreeQuest AB-MCTS-A, git, C compilation, correctness checks
and the independent confirmation are real; speed fixtures replace the measured times of named
trees, never their correctness.
"""
import copy
import json
import re
import statistics
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import treequest
from test_mother_conversation import NativeFixture, persistent_settings, receipt_for, request_for
from test_mother_forest import AMPLE_SECONDS

from hpc_forest import codex_mailbox as mailbox
from hpc_forest import codex_process, completion
from hpc_forest.adaptive_budget import forecast, record_timing
from hpc_forest.codex_conversation import first_turn
from hpc_forest.codex_mailbox import make_request
from hpc_forest.completion import (
    GRAFT_RULE,
    _lineage,
    finalize,
    graft_decision,
    graft_plan,
    graft_verdict,
)
from hpc_forest.config import validate
from hpc_forest.control_versions import contracts, verify
from hpc_forest.controller import Controller, create_workspace, select_confirmed_program
from hpc_forest.core import (
    BudgetExhausted,
    ForestError,
    InfrastructureError,
    Mission,
    Outcome,
    baseline_experiment,
)
from hpc_forest.evaluator import Evaluator
from hpc_forest.forest import BEST_GRAFT
from hpc_forest.independent_budget import assembly_admission, graft_steps
from hpc_forest.integration_contract import limits
from hpc_forest.performance_evidence import profile, thread_decomposition, timing_profile
from hpc_forest.reporting import _graft_lines, assembly_loss, graft_mechanism, package, report
from hpc_forest.search import unpack
from hpc_forest.support.sources import committed_source_snapshot


def graft_config(tmp_path):
    config = persistent_settings(tmp_path)
    config["forest"]["integration"] = BEST_GRAFT
    return config


class GraftFixture(NativeFixture):
    """Research turns of NativeFixture; each graft turn edits the exact base it receives."""

    def __init__(self, count):
        super().__init__(count)
        self.invalid_steps, self.reopen, self.grafts = set(), True, []

    def process(self, argv, output, log, timeout, **kwargs):
        request = json.loads((output / "request.json").read_text(encoding="utf8"))
        if request.get("meta_role") != "mother-final-assembly":
            return super().process(argv, output, log, timeout, **kwargs)
        self.calls.append(copy.deepcopy(request))
        turn = request["conversation"]
        assert turn["phase"] == "assembly" and "resume" in argv
        payload, source = kwargs["stdin"].split("\n\nCURRENT SOURCE AS DATA:\n", 1)
        payload = json.loads(payload)
        graft = payload["context_as_data"]["integration_graft"]
        self.grafts.append({"graft": graft, "payload": payload, "source": source,
                            "system": request["messages"][0]["content"]})
        if self.reopen:
            # Time remains after the research: optional steps are admitted, never forced.
            self.controller.db.set("deadline", time.time() + AMPLE_SECONDS)
        content = source.split("--- BEGIN FILE src/params.h ---\n", 1)[1].split(
            "\n--- END FILE src/params.h ---", 1)[0]
        content = re.sub(r"#define TILE \d+", f"#define TILE {70 + graft['step']}", content)
        content = content.replace("#define SIMD 0", "#define SIMD 1")
        if graft["step"] in self.invalid_steps:
            content += "\nint offline_graft_failure = ;\n"
        value = {"hypothesis": f"Offline graft {graft['step']}", "transformations": ["Offline graft"],
                 "sources_kept": payload["integration_source_ids"], "notes": "Offline fixture",
                 "files": [{"path": "src/params.h", "content": content}]}
        (output / "agent-result.json").write_text(json.dumps(value))
        log.write_text("\n".join(json.dumps(event) for event in [
            {"type": "thread.started", "thread_id": turn["thread_id"]},
            {"type": "turn.completed", "usage": {"input_tokens": 2 * (turn["turn"] + 1),
                                                "output_tokens": turn["turn"] + 1}}]))
        return SimpleNamespace(returncode=0, timed_out=False, log=str(log))


def graft_campaign(tmp_path, monkeypatch, count):
    config = graft_config(tmp_path)
    config["target_id"] = str(tmp_path)  # Its own target lock, not the host's.
    mailbox.initialize_channel(Path(config["codex"]["mailbox_dir"]), config["codex"]["session_id"],
                               "offline graft fixture")
    fixture = GraftFixture(count)
    monkeypatch.setattr(codex_process, "run_process", fixture.process)
    monkeypatch.setattr(codex_process, "shutil", SimpleNamespace(which=lambda _: "codex.exe"))
    monkeypatch.setattr(codex_process, "check_dependencies", lambda *args: {
        "completion": {"policy": "finish-started", "token_policy": "observe-only"}})

    def receive(channel, request, sha):
        return codex_process.run_codex(request, sha, tmp_path / "native-worker" / request["nonce"],
                                       tmp_path / "offline-gate", set())

    monkeypatch.setattr(mailbox, "wait_response", receive)
    root = create_workspace(tmp_path / "campaign", config)
    fixture.controller = Controller(root)
    return root, fixture.controller, fixture


def timed(controller, monkeypatch, factors, *, infrastructure=(), fresh=None):
    """Deterministic times for named trees; build, correctness and commits stay real.

    A graft's fresh paired series is also real (builds, checks, interleaved runs); only its
    times are replaced, by the tree's factors or by those of `fresh`, with a small spread.
    """
    evaluate, remeasure = controller._evaluate_mission, Evaluator.remeasure
    trees, centers = {}, {}

    def measured(mission, baseline):
        outcome = evaluate(mission, baseline)
        tree = mission.tree_id.split(":", 1)[1]
        trees[mission.id] = tree
        centers["reference"] = baseline.get("median_seconds") or baseline["mean_seconds"]
        if tree in infrastructure:
            return Outcome("infrastructure_error", commit=outcome.commit, tree_hash=outcome.tree_hash,
                           reason="Offline evaluator failure")
        if outcome.correct is not True or tree not in factors:
            return outcome
        center = baseline.get("median_seconds") or baseline["mean_seconds"]
        times = [center * factor for factor in factors[tree]]
        middle = statistics.median(times)
        return replace(outcome, times=times, mean_seconds=statistics.mean(times),
                       median_seconds=middle, score=1 / (1 + middle / center))

    def series(identity, count):
        tree = trees.get(identity)
        values = (fresh or {}).get(tree) or factors.get(tree) or [1.0]
        factor = statistics.median(values)
        return [centers["reference"] * factor * (1 + 0.002 * (index % 3 - 1)) for index in range(count)]

    def remeasured(self, reference, winner, epoch, **kwargs):
        record = remeasure(self, reference, winner, epoch, **kwargs)
        count = len(record["reference_times"])
        return {**record, "reference_times": series(reference["id"], count),
                "winner_times": series(winner["id"], count) if record["winner_times"] else []}

    monkeypatch.setattr(controller, "_evaluate_mission", measured)
    monkeypatch.setattr(Evaluator, "remeasure", remeasured)


def rewards(db, tree_id):
    row = db.one("SELECT checkpoint,sha256 FROM trees WHERE id=?", (tree_id,))
    return dict(unpack(row["checkpoint"], row["sha256"])[0].all_rewards_store)


def test_policy_is_strictly_validated_versioned_and_absent_by_default(tmp_path, db):
    config = graft_config(tmp_path)
    validate(config)
    assert contracts(config) == {"integration": BEST_GRAFT}
    for integration in (None, "pairwise"):
        other = persistent_settings(tmp_path)
        if integration:
            other["forest"]["integration"] = integration
        validate(other)
        assert "integration" not in contracts(other)
    assert "integration" not in persistent_settings(tmp_path)["forest"]
    single = copy.deepcopy(config)
    del single["forest"]["conversation"]
    with pytest.raises(ForestError, match="^Best-graft integration requires the persistent Mother"):
        validate(single)
    unknown = copy.deepcopy(config)
    unknown["forest"]["integration"] = "best-graft-v2"
    with pytest.raises(ForestError, match="^Pairwise or memory-guided integration requires"):
        validate(unknown)
    # A campaign recorded without this contract is never resumed under best-graft-v1.
    db.set("control_contracts", {})
    with pytest.raises(InfrastructureError, match="contract changed"):
        verify(db, config)
    db.set("control_contracts", contracts(config))
    verify(db, config)


def test_verdict_uses_the_protocol_center_and_twice_the_relative_spread():
    base = {"times": [1.0, 1.0, 1.0], "mean_seconds": 1.0, "median_seconds": 1.0}

    def result(*times, correct=True):
        return {"correct": correct, "times": list(times), "mean_seconds": statistics.mean(times),
                "median_seconds": statistics.median(times)}

    kept = graft_verdict(base, result(0.96, 0.96, 0.96), 0.03)
    assert kept["decision"] == "kept" and kept["threshold"] == 0.03
    assert kept["gain"] == pytest.approx(0.04) and kept["statistic"] == "median"
    noisy = {"times": [0.9, 1.0, 1.1], "mean_seconds": 1.0, "median_seconds": 1.0}
    held = graft_verdict(noisy, result(0.85), 0.03)
    assert held["threshold"] == pytest.approx(0.2) and held["decision"] == "rejected"
    assert held["reason"] == "below_threshold" and held["gain"] == pytest.approx(0.15)
    # One fast outlier moves the mean, not the median the protocol decides on.
    assert graft_verdict(base, result(0.1, 1.2, 1.2), 0.03)["reason"] == "not_faster"
    assert graft_verdict(base, {"correct": False, "score": 0.0, "times": []}, 0.03)["reason"] == "incorrect"
    duplicate = graft_verdict(base, {"status": "duplicate", "correct": None}, 0.03)
    assert duplicate["reason"] == "duplicate_without_new_measurement" and "gain" not in duplicate
    legacy = graft_verdict({"times": [2.0], "mean_seconds": 2.0},
                           {"correct": True, "times": [1.0], "mean_seconds": 1.0}, 0.03)
    assert legacy["statistic"] == "mean" and legacy["gain"] == pytest.approx(0.5)


def test_only_the_fresh_paired_series_decides_a_graft():
    base = {"times": [1.0, 1.0, 1.0], "mean_seconds": 1.0, "median_seconds": 1.0}
    screen = graft_verdict(base, {"correct": True, "times": [0.6], "mean_seconds": 0.6, "median_seconds": 0.6},
                           0.03)
    assert screen["decision"] == "kept"

    def fresh(reference, winner):
        from hpc_forest.support.gains import gain, gain_lower_bound
        return {"reference_times": reference, "winner_times": winner, "gain": gain(reference, winner),
                "lower_bound": gain_lower_bound(reference, winner, seed=7)}

    kept = graft_decision(screen, fresh([1.0, 1.01, 0.99, 1.0, 1.0], [0.8, 0.81, 0.79, 0.8, 0.8]), 0.03)
    assert kept["decision"] == "kept" and kept["reason"] == "lower_bound_reaches_minimum_gain"
    assert kept["gain"] == pytest.approx(0.2) and kept["base_seconds"] == 1.0 and kept["result_seconds"] == 0.8
    # The search samples said 40 %; the fresh series says 1 %: the base stays.
    curse = graft_decision(screen, fresh([1.0, 1.0, 1.0, 1.0, 1.0], [0.99, 0.99, 0.99, 0.99, 0.99]), 0.03)
    assert curse["decision"] == "rejected" and curse["reason"] == "lower_bound_below_minimum_gain"
    # A noisy fresh series bounds a real-looking gain below the minimum.
    noisy = graft_decision(screen, fresh([1.0, 0.7, 1.3, 1.0, 0.8], [0.9, 0.6, 1.2, 0.95, 0.7]), 0.03)
    assert noisy["gain"] > 0.03 and noisy["decision"] == "rejected"
    wrong = graft_decision(screen, {"reference_times": [1.0, 1.0], "winner_times": [],
                                    "winner_status": "incorrect"}, 0.03)
    assert wrong["reason"] == "remeasure_incorrect" and wrong["result_seconds"] is None
    lost = graft_decision(screen, {"error": "InfrastructureError: offline"}, 0.03)
    assert lost["decision"] == "rejected" and lost["reason"] == "remeasure_unavailable"
    # Nothing to remeasure: incorrect, unmeasured, duplicate or slower on the search samples.
    slower = graft_verdict(base, {"correct": True, "times": [1.2], "mean_seconds": 1.2, "median_seconds": 1.2},
                           0.03)
    assert graft_decision(slower, None, 0.03)["reason"] == "not_faster"
    assert graft_decision(slower, None, 0.03)["remeasurement"] is None


def record(identity, tree, seconds, *, parent=None, base=None, sources=(), kind="research",
           role=None, phase="search", times=None, correct=True, code=None):
    times = times or [seconds]
    return {"id": identity, "tree_id": "e1:" + tree, "role": role or tree, "epoch": 1, "kind": kind,
            "parent_id": parent, "base_source_id": base, "sources": list(sources), "budget_phase": phase,
            "commit": "c-" + identity, "tree_hash": code or "h-" + identity,
            "hypothesis": "hypothesis " + identity, "transformations": {"retained": [identity]},
            "correct": correct, "status": "valid" if correct else "incorrect", "times": times,
            "mean_seconds": statistics.mean(times), "median_seconds": statistics.median(times)}


def test_queue_takes_other_tree_leaders_then_registry_ideas_and_lineage_marks_known_ideas():
    reference = {"id": "baseline-e1", "role": "baseline", "commit": "base", "baseline": True,
                 "correct": True, "times": [10.0], "mean_seconds": 10.0, "median_seconds": 10.0,
                 "transformations": {}}
    rows = [
        record("a1", "T1", 8.0),
        record("a2", "T1", 5.0, parent="a1"),
        record("a3", "T1", 8.1, parent="a1"),
        record("a4", "T1", 9.5, parent="a2"),
        record("a5", "T1", 6.5, parent="a2", code="h-b2"),  # Same code as b2: retested once.
        record("b1", "T2", 4.0),
        record("b2", "T2", 6.0, parent="b1"),
        record("c1", "T3", 7.0, times=[1.0, 7.0, 7.0]),  # Fast by its mean, not by its median.
        record("d1", "T4", 9.0, correct=False),
        record("d2", "T4", 7.5, parent="d1"),
        record("m1", "Gm1", 4.5, kind="intermediate_integration", base="b1", sources=["b1", "a2"]),
        record("g1", "G-graft-1", 3.0, role="G", phase="postprocess", base="b1", sources=["b1", "m1"]),
    ]
    records = {row["id"]: row for row in rows}
    archive = [row for row in rows if row["correct"]]
    base, queue = graft_plan(archive, records, reference, 0.03)
    assert base["id"] == "b1"
    assert [(item["id"], item["category"]) for item in queue] == [
        ("m1", "tree_best"), ("a2", "tree_best"), ("c1", "tree_best"), ("d2", "tree_best"),
        ("a1", "registry_idea"), ("a3", "registry_idea"), ("b2", "registry_idea"), ("a4", "registry_idea")]
    effects = {item["id"]: item["effect_on_own_base"] for item in queue}
    assert effects["a1"]["own_base_id"] == "baseline-e1" and effects["a1"]["effect"] == "beneficial"
    assert effects["a3"]["own_base_id"] == "a1" and effects["a3"]["effect"] == "neutral"
    assert effects["b2"]["effect"] == effects["a4"]["effect"] == "deleterious"
    assert effects["d2"] == {"own_base_id": "d1", "status": "unavailable"}
    entry = next(item for item in queue if item["id"] == "a2")
    assert entry["hypothesis"] == "hypothesis a2" and entry["transformations"] == {"retained": ["a2"]}
    assert entry["seconds"] == 5.0 and entry["commit"] == "c-a2"
    # A graft contains its base, its retained candidate and everything they descend from.
    assert _lineage(records, "g1") == {"g1", "b1", "m1", "a2", "a1"}
    assert _lineage(records, "b1") == {"b1"}
    assert graft_plan([], records, reference, 0.03) == (reference, [])


def test_steps_reservations_and_both_forecasts_share_the_integration_limits(db, tmp_path):
    config = graft_config(tmp_path)
    config["memory"] = {"assembly_rounds": 4}
    db.set("config", config)
    db.set("current_epoch", 1)
    db.set("mother_enabled", True)
    db.set("forest_plan:1", {"children": [{"role": f"T{i}"} for i in range(1, 6)]})
    record_timing(db, "baseline", 1)
    record_timing(db, "mission:G", 8)
    bounds = limits(config, 5)
    assert graft_steps(config, 5) == {"limit": bounds["code_slots"], "reserved": 1,
                                      "code_calls_per_step": bounds["code_calls_per_round"]}
    assert bounds["code_slots"] == 4
    prediction = forecast(db)
    # Before any observation, a graft's paired remeasure costs two reference runs per repetition.
    protocol = config["protocol"]
    remeasure = 2 * max(1, protocol["confirmation_repetitions"] / protocol["repetitions"])
    assert prediction["integration_steps"] == 1 and prediction["integration_seconds"] == 8 + remeasure
    record_timing(db, "graft_remeasure", 5)
    assert forecast(db)["integration_seconds"] == 8 + 5
    db.set("research_scheduler:1", {"policy": "independent-v1"})
    independent = forecast(db)
    assert independent["integration_steps"] == 1 and independent["integration_step_limit"] == 4
    assert independent["selection_call_seconds"] == 0 and independent["selection_calls_per_round"] == 0
    admission = assembly_admission(db)
    assert admission["round_required_seconds"] == admission["finish_seconds"] and admission["can_start_round"]
    # A guarded active search reserves the same two code turns as memory-guided-v1.
    guarded = copy.deepcopy(config)
    guarded["forest"]["active"] = {"mode": "full", "closure_guards": True}
    assert graft_steps(guarded, 5)["reserved"] == 2
    db.set("config", guarded)
    assert forecast(db)["integration_steps"] == 2
    db.set("config", config)
    for purpose in ("postprocess:e1:graft:2", "postprocess:e1:merge:1", "postprocess:e1:memory:code:1"):
        with pytest.raises(ForestError, match="Best-graft integration reservations"):
            db.reserve("postprocess", purpose)
    for step in range(1, 5):
        db.reserve("postprocess", f"postprocess:e1:graft:{step}")
    with pytest.raises(BudgetExhausted, match="slot limit"):
        db.reserve("postprocess", "postprocess:e1:graft:5")
    # Other policies keep their forecast keys and contracts.
    pairwise = copy.deepcopy(config)
    pairwise["forest"]["integration"] = "pairwise"
    db.set("config", pairwise)
    assert not {"selection_call_seconds", "integration_step_limit"} & set(forecast(db))
    assert forecast(db)["integration_steps"] == 4


def test_graft_prompt_is_added_only_to_graft_turns(tmp_path):
    config = graft_config(tmp_path)
    worktree = tmp_path / "worktree"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src/main.c").write_text("int main(void) { return 0; }\n")
    mission = Mission("m", "e1:G-graft-1", "1", 1, "G", "base", None, "R/G", 1, 1, str(worktree),
                      budget_phase="postprocess")
    context = {"mother_assembly": True, "deadline": None, "deadline_policy": "finish-started",
               "budget_phase": "postprocess", "sources": [],
               "mother_conversation": receipt_for(request_for(first_turn()), "a" * 64)}
    plain = make_request(mission, context, config)["messages"][0]["content"]
    graft = make_request(mission, {**context, "integration_graft": {"step": 1}}, config)["messages"][0]["content"]
    assert "greedy improvement" not in plain and "greedy improvement" in graft
    assert graft.startswith(plain) and "pairwise reduction" not in graft


def diagnostic(details):
    return {"path": "logs/e1/x/confirmation/1/sample-0.log",
            "preview": json.dumps({"correct": True, "details": details})}


def searched(root, identity, tree, details, *, seconds=1.0, phase="search"):
    """An archive row whose search sample publishes these configurations in its log."""
    path = Path(root) / "logs" / "e1" / identity / "search" / "attempt-001" / "sample-0.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"correct": True, "seconds": seconds, "details": details}))
    return {"id": identity, "tree_id": "e1:" + tree, "budget_phase": phase, "tree_hash": "h-" + identity,
            "correct": True, "mean_seconds": seconds, "median_seconds": seconds,
            "logs": [str(path), str(path.with_name("check.log"))]}


def test_lost_factor_divides_the_best_kernel_and_thread_factors_by_the_retained_gain(db, tmp_path):
    def timings(one, four):
        return [{"n": 64, "threads": 1, "seconds": one}, {"n": 64, "threads": 4, "seconds": four}]

    reference = profile([diagnostic(timings(8.0, 8.0))])
    kernel = thread_decomposition(profile([diagnostic(timings(1.0, 1.0))]), reference)
    assert kernel["threads"] == 4 and kernel["kernel_gain"] == pytest.approx(8)
    assert kernel["thread_factor"] == pytest.approx(1)
    assert thread_decomposition(profile([diagnostic(timings(8.0, 2.0))]), reference)["thread_factor"] == pytest.approx(2)
    assert thread_decomposition(profile([diagnostic([{"n": 64, "seconds": 1.0}])]), reference) is None
    assert assembly_loss(tmp_path, db, 1) == {"status": "unavailable", "reason": "no_confirmed_program"}

    db.record_evaluation("baseline-e1", 1, "search", searched(tmp_path, "baseline-e1", "baseline", timings(8.0, 8.0)))
    rows = [searched(tmp_path, "kernel", "T1", timings(1.0, 1.0)), searched(tmp_path, "threads", "T2", timings(8.0, 2.0)),
            searched(tmp_path, "final", "T3", timings(4.0, 2.0))]
    db.archive = lambda *args: rows
    db.set("best_confirmed", {"experiment_id": "final", "epoch": 1, "statistic": "median",
                              "median_seconds": 2.0, "reference_median_seconds": 8.0})
    loss = assembly_loss(tmp_path, db, 1)
    assert loss["status"] == "available" and loss["retained_gain"] == pytest.approx(4)
    assert loss["best_kernel_gain"] == {"id": "kernel", "value": pytest.approx(8)}
    assert loss["best_thread_factor"] == {"id": "threads", "value": pytest.approx(2)}
    assert loss["lost_factor"] == pytest.approx(8 * 2 / 4)
    assert {finalist["id"] for finalist in loss["finalists"]} == {"kernel", "threads", "final"}


def timings(one, four):
    return [{"n": 64, "threads": 1, "seconds": one}, {"n": 64, "threads": 4, "seconds": four}]


def test_lost_factor_reads_every_tree_leader_even_outside_the_confirmation_plan(db, tmp_path):
    db.record_evaluation("baseline-e1", 1, "search",
                         searched(tmp_path, "baseline-e1", "baseline", timings(24.0, 24.0), seconds=24.0))
    rows = [
        # The two fastest programs: the only research programs a confirmation plan would hold.
        searched(tmp_path, "merged", "Gm1", timings(4.8, 1.6), seconds=2.77),
        searched(tmp_path, "balanced", "T3", timings(4.0, 2.0), seconds=2.83),
        # Strong only in K, then only in sqrt(P): slower overall, outside the plan, and what an assembly loses.
        searched(tmp_path, "kernel-only", "T1", timings(3.0, 3.0), seconds=3.0),
        searched(tmp_path, "threads-only", "T2", timings(24.0, 6.0), seconds=12.0),
        # A slower program of a tree is not its finalist, even with a larger K.
        searched(tmp_path, "slower", "T1", timings(2.0, 8.0), seconds=4.0),
        # The assembly's own programs are not its inputs, even with the largest K.
        searched(tmp_path, "rejected-g", "G-graft-1", timings(2.4, 9.6), seconds=4.8, phase="postprocess"),
        searched(tmp_path, "final-g", "G-graft-2", timings(3.6, 1.8), seconds=2.55, phase="postprocess"),
    ]
    db.archive = lambda *args: rows
    db.set("confirmation_plan:1", [{"id": "baseline-e1", "baseline": True}, {"id": "merged"}, {"id": "balanced"},
                                   {"id": "final-g", "mandatory_final_g": True}])
    db.set("best_confirmed", {"experiment_id": "final-g", "epoch": 1, "statistic": "median",
                              "median_seconds": 2.4, "reference_median_seconds": 24.0})
    loss = assembly_loss(tmp_path, db, 1)
    assert loss["status"] == "available"
    assert {finalist["id"]: finalist["tree_id"] for finalist in loss["finalists"]} == {
        "merged": "e1:Gm1", "balanced": "e1:T3", "kernel-only": "e1:T1", "threads-only": "e1:T2"}
    assert loss["best_kernel_gain"] == {"id": "kernel-only", "value": pytest.approx(8)}
    assert loss["best_thread_factor"] == {"id": "threads-only", "value": pytest.approx(2)}
    assert loss["retained_id"] == "final-g" and loss["retained_gain"] == pytest.approx(10)
    # The plan's own programs, K = 6.67 of final-g and sqrt(P) = 1.73 of merged, would read only 1.15.
    assert loss["lost_factor"] == pytest.approx(8 * 2 / 10)
    db.archive = lambda *args: rows[-2:]
    assert assembly_loss(tmp_path, db, 1) == {"status": "unavailable", "reason": "no_finalist"}
    assert "aucun programme correct mesuré avant l'assemblage" in "\n".join(
        _graft_lines({}, {"status": "unavailable", "reason": "no_finalist"}))


def test_lost_factor_finds_a_moved_campaign_and_names_the_logs_it_cannot_read(db, tmp_path):
    origin = tmp_path / "cluster" / "campaign"
    db.record_evaluation("baseline-e1", 1, "search",
                         searched(origin, "baseline-e1", "baseline", timings(8.0, 8.0), seconds=8.0))
    rows = [searched(origin, "kernel", "T1", timings(1.0, 1.0)), searched(origin, "threads", "T2", timings(8.0, 2.0))]
    db.archive = lambda *args: rows
    db.set("best_confirmed", {"experiment_id": "kernel", "epoch": 1, "statistic": "median",
                              "median_seconds": 1.0, "reference_median_seconds": 8.0})
    assert Path(rows[0]["logs"][0]).is_absolute()  # As the evaluator records them.
    in_place = assembly_loss(origin, db, 1)
    assert in_place["status"] == "available" and in_place["lost_factor"] == pytest.approx(2)
    moved = tmp_path / "moved"
    origin.rename(moved)
    assert assembly_loss(moved, db, 1) == in_place
    # Paths recorded by another system find the same file; none leaves the campaign.
    relative = "logs/e1/threads/search/attempt-001/sample-0.log"
    for recorded in ("/scratch/campaign/" + relative, "C:\\campaign\\" + relative.replace("/", "\\"),
                     "/scratch/logs/campaign/" + relative, relative):
        found = timing_profile(moved, {"logs": [recorded]})
        assert found["unavailable_logs"] == 0 and len(found["configurations"]) == 2, recorded
    outside = tmp_path / "outside" / "sample-0.log"
    outside.parent.mkdir()
    outside.write_text(json.dumps({"correct": True, "details": timings(1.0, 1.0)}))
    for recorded in (str(outside), "/scratch/logs/../../outside/sample-0.log", "/scratch/sample-0.log"):
        escaped = timing_profile(moved, {"logs": [recorded]})
        assert escaped["unavailable_logs"] == 1 and escaped["configurations"] == [], recorded
    # A sample that cannot be read whole says nothing about the protocol's configurations.
    log = moved / relative
    content = log.read_text()
    log.write_text(content + " " * 16001)
    assert timing_profile(moved, {"logs": [relative]})["unavailable_logs"] == 1
    log.write_text(content)
    log.unlink()
    missing = assembly_loss(moved, db, 1)
    assert missing == {"status": "unavailable", "reason": "timing_logs_unavailable", "program_ids": ["threads"]}
    text = "\n".join(_graft_lines({}, missing))
    assert "journaux d'échantillons absents ou illisibles pour `threads`" in text
    assert "le protocole n'enregistre pas" not in text
    (moved / "logs/e1/baseline-e1/search/attempt-001/sample-0.log").unlink()
    assert assembly_loss(moved, db, 1)["program_ids"] == ["baseline-e1", "threads"]


def test_mechanism_counters_tell_how_far_the_grafts_went():
    def step(category, effect, decision="rejected"):
        verdict = {"decision": decision, "remeasurement": {"gain": 0.1}, "screen": {"decision": "kept"}} \
            if decision else None
        return {"step": 1, "base_id": "base", "verdict": verdict,
                "candidate": {"category": category, "effect_on_own_base": {"effect": effect}} if category else None}

    queue = [{"category": "tree_best"}] * 2 + [{"category": "registry_idea"}] * 5
    post = {"candidate_queue": queue, "steps": [
        step("tree_best", "beneficial", "kept"), step("registry_idea", "beneficial"),
        step("registry_idea", "neutral", "kept"), step("registry_idea", "deleterious"),
        # A failed step measured nothing, and an idea without its own measure is no retest.
        step("registry_idea", "neutral", None), {**step("registry_idea", None), "candidate": {
            "category": "registry_idea", "effect_on_own_base": {"status": "unavailable"}}},
        step(None, None)]}
    counters = graft_mechanism(post)
    assert counters == {"tree_bests_queued": 2, "tree_bests_attempted": 1, "registry_ideas_queued": 5,
                        "registry_ideas_attempted": 4, "registry_ideas_retested": 2, "grafts_kept": 2,
                        "grafts_remeasured": 6, "screen_gains_rejected_by_remeasure": 4}
    assert set(graft_mechanism({}).values()) == {0}
    text = "\n".join(_graft_lines(post, {"status": "unavailable", "reason": "no_thread_configurations"}))
    assert ("Mécanisme : meilleurs d'autres arbres essayés 1/2 ; idées du registre essayées 4/5, "
            "dont neutres ou délétères 2 ; greffes gardées 2 ; greffes remesurées 6, dont gains des "
            "échantillons de recherche rejetés par la remesure 4.") in text


@pytest.mark.parametrize("guards", [False, True])
def test_both_arms_of_a_pair_reserve_the_same_search_window(db, tmp_path, guards):
    variant = graft_config(tmp_path)
    variant["memory"] = {"mode": "active"}
    variant["forest"]["active"] = {"mode": "full", "closure_guards": guards}
    witness = copy.deepcopy(variant)
    witness["forest"]["integration"] = "memory-guided-v1"
    db.set("current_epoch", 1)
    db.set("mother_enabled", True)
    db.set("forest_plan:1", {"children": [{"role": f"T{i}"} for i in range(1, 6)]})
    db.set("research_scheduler:1", {"policy": "active-independent-v1"})
    record_timing(db, "baseline", 1)
    record_timing(db, "mission:G", 8)
    db.set("config", witness)
    control = forecast(db)
    db.set("config", variant)
    arm = forecast(db)
    steps = 2 if guards else 1
    assert control["selection_seconds"] == (2 + steps - 1) * 30 and "witness_selection_seconds" not in control
    assert arm["witness_selection_seconds"] == control["selection_seconds"]
    for key in ("integration_steps", "integration_seconds", "reserve_seconds", "search_admission_deadline"):
        assert arm[key] == control[key], key
    # The seconds keep the search window aligned; they never become a selection turn of the variant.
    assert arm["selection_call_seconds"] == arm["selection_calls_per_round"] == 0
    admission = assembly_admission(db)
    assert admission["round_required_seconds"] == admission["finish_seconds"]


def test_greedy_grafts_keep_only_measured_gains_and_confirm_the_last_g(tmp_path, monkeypatch, need_compiler):
    root, controller, fixture = graft_campaign(tmp_path, monkeypatch, 4)
    fixture.invalid_steps = {2}
    # T2 is the fastest by its mean, not by the protocol's median: T3 is the initial base.
    timed(controller, monkeypatch, {"T1": [0.8], "T2": [0.1, 0.95, 0.95], "T3": [0.7], "T4": [0.9],
                                    "G-graft-1": [0.45, 0.5, 0.55], "G-graft-3": [0.3]},
          fresh={"G-graft-3": [0.495]})
    graft, before = completion._best_graft, {}

    def observed(controller, epoch, baseline, state):
        before.update(trees={row["id"]: row["sha256"] for row in controller.db.rows("SELECT id,sha256 FROM trees")},
                      results={row["id"]: row["result"] for row in controller.db.rows("SELECT id,result FROM trials")})
        return graft(controller, epoch, baseline, state)

    monkeypatch.setattr(completion, "_best_graft", observed)
    with controller:
        state = controller.run()
        post = state["postprocess"]
        db = controller.db
        assert isinstance(controller.search.algo, treequest.ABMCTSA)
        assert post["status"] == "complete" and post["integration_policy"] == BEST_GRAFT
        research = {row["role"]: row for row in db.archive(1) if row["role"] != "G"}
        assert set(research) == {"T1", "T2", "T3", "T4"}
        assert post["initial_base_id"] == research["T3"]["id"]
        assert [item["id"] for item in post["candidate_queue"]] == [research[r]["id"] for r in ("T1", "T4", "T2")]
        steps = post["steps"]
        assert len(steps) == post["limits"]["limit"] == 3 and "stop_decision" not in post
        assert db.costs("postprocess")["slots"] == 3
        first, second, third = steps
        assert (first["base_id"], first["candidate_id"]) == (research["T3"]["id"], research["T1"]["id"])
        # The search samples only screen a graft; its fresh paired series against the base decides.
        assert first["verdict"]["rule"] == GRAFT_RULE and first["verdict"]["decision"] == "kept"
        assert first["verdict"]["screen"]["threshold"] == pytest.approx(0.2)
        assert first["verdict"]["reason"] == "lower_bound_reaches_minimum_gain"
        assert first["verdict"]["lower_bound"] >= 0.03 and first["verdict"]["threshold"] == 0.03
        fresh = first["verdict"]["remeasurement"]
        assert (fresh["base_id"], fresh["graft_id"]) == (research["T3"]["id"], first["mission_id"])
        assert len(fresh["reference_times"]) == len(fresh["winner_times"]) == \
            controller.config["protocol"]["confirmation_repetitions"]
        # The real interleaved series ran in its own phase for both programs.
        for identity in (research["T3"]["id"], first["mission_id"]):
            assert list((root / "logs/e1" / identity / "graft").glob("attempt-*/sample-0.log"))
        assert first["base_after_id"] == first["mission_id"]
        assert (second["base_id"], second["candidate_id"]) == (first["mission_id"], research["T4"]["id"])
        result = json.loads(db.one("SELECT result FROM trials WHERE id=?", (second["mission_id"],))["result"])
        assert result["correct"] is False and result["score"] == 0.0
        assert second["verdict"]["reason"] == "incorrect" and second["base_after_id"] == first["mission_id"]
        assert second["verdict"]["remeasurement"] is None  # An incorrect graft is never remeasured.
        assert (third["base_id"], third["candidate_id"]) == (first["mission_id"], research["T2"]["id"])
        # Winner's curse caught: 40 % on the search samples, about 1 % on the fresh paired series.
        assert third["verdict"]["screen"]["decision"] == "kept" and third["verdict"]["decision"] == "rejected"
        assert third["verdict"]["reason"] == "lower_bound_below_minimum_gain"
        assert third["verdict"]["gain"] == pytest.approx(0.01, abs=0.005)
        assert third["verdict"]["lower_bound"] < 0.03
        assert post["base_id"] == third["base_after_id"] == first["mission_id"]
        commits = {row["id"]: row["commit"] for row in db.archive(1)}
        for number, step in enumerate(steps, 1):
            mission = json.loads(db.one("SELECT mission FROM trials WHERE id=?", (step["mission_id"],))["mission"])
            # A new program in its own G tree: null TreeQuest parent, distinct base and sources.
            assert mission["tree_id"] == f"e1:G-graft-{number}" and mission["parent_id"] is None
            assert mission["delegation_parent"] == "R/G" and mission["budget_phase"] == "postprocess"
            assert mission["base_source_id"] == step["base_id"] and mission["base_commit"] == commits[step["base_id"]]
            assert mission["sources"] == step["input_ids"] == [step["base_id"], step["candidate_id"]]
            assert mission["source_commits"] == [commits[identity] for identity in mission["sources"]]
            score = json.loads(db.one("SELECT result FROM trials WHERE id=?", (step["mission_id"],))["result"])["score"]
            assert rewards(db, mission["tree_id"]) == {"G": [score]}
        # No score is copied: the research trees and their results are untouched by assembly.
        for row in db.rows("SELECT id,sha256 FROM trees WHERE role NOT LIKE 'G-%'"):
            assert before["trees"][row["id"]] == row["sha256"]
        for identity, result in before["results"].items():
            assert db.one("SELECT result FROM trials WHERE id=?", (identity,))["result"] == result
        # The original Mother, one turn per graft, the exact base and complete source files.
        original = state["forest_plan"]["conversation"]
        assemblies = [call for call in fixture.calls if call.get("meta_role") == "mother-final-assembly"]
        assert [call["conversation"]["turn"] for call in assemblies] == [1, 2, 3]
        assert {call["conversation"]["thread_id"] for call in assemblies} == {original["thread_id"]}
        for item, step in zip(fixture.grafts, steps, strict=True):
            context = item["payload"]["context_as_data"]
            assert item["graft"]["base"]["id"] == step["base_id"] and "integration_pair" not in context
            assert item["graft"]["candidate"]["id"] == step["candidate_id"]
            assert [source["id"] for source in context["sources"]] == step["input_ids"]
            for source in context["sources"]:
                assert "diff" not in source
                assert source["files"] == committed_source_snapshot(root / "repo", source["commit"])
            base_files = committed_source_snapshot(root / "repo", commits[step["base_id"]])
            assert base_files["src/params.h"] in item["source"]
            assert "greedy improvement" in item["system"] and "pairwise reduction" not in item["system"]
        # The mandatory confirmation goes to the kept graft, not to the later rejected attempts.
        assert post["mission_id"] == first["mission_id"] and post["outcome"]["commit"] == commits[first["mission_id"]]
        with pytest.raises(BudgetExhausted, match="slot limit"):
            db.reserve("postprocess", "postprocess:e1:graft:4")
        controller.confirm()
        final = controller.status()["final_g_confirmation"]
        assert final["status"] == "confirmed" and final["experiment_id"] == first["mission_id"]
        plan = [candidate["id"] for candidate in db.get("confirmation_plan:1")]
        # The rejected graft is the fastest on its search samples; it never reopens its verdict at
        # the confirmation, so it cannot be retained over the kept graft.
        assert first["mission_id"] in plan and third["mission_id"] not in plan
        assert db.get("best_confirmed")["experiment_id"] != third["mission_id"]
        valid = [row for row in db.evaluations("confirmation", 1) if row["outcome"]["correct"] is True]
        _, winner, _ = select_confirmed_program(valid, baseline_experiment(1), controller.config)
        assert db.get("best_confirmed")["experiment_id"] in {winner["experiment_id"], baseline_experiment(1)}
        calls = len(fixture.calls)
        controller.run()
        controller.confirm()
        assert len(fixture.calls) == calls
    report(root)
    package(root, root / "submission.zip")
    payload = json.loads((root / "report/experiments.json").read_text(encoding="utf-8"))
    assert payload["postprocess"]["steps"] == post["steps"]
    label = payload["forest_integration"]
    assert label["policy"] == label["control_contract"] == BEST_GRAFT and label["steps"] == 3
    assert label["initial_base_id"] == research["T3"]["id"] and label["final_base_id"] == first["mission_id"]
    assert label["assembly_loss"] == {"status": "unavailable", "reason": "no_thread_configurations"}
    text = (root / "report/rapport.md").read_text(encoding="utf-8")
    assert "`best-graft-v1`" in text and "| gardé (borne basse à 95 % au moins égale au gain minimal) |" in text
    assert "non gardé (incorrect)" in text and "non gardé (borne basse à 95 % sous le gain minimal)" in text
    assert "greffes remesurées 2, dont gains des échantillons de recherche rejetés par la remesure 1." in text
    assert "Facteur perdu à l'assemblage : indisponible" in text


@pytest.mark.parametrize("count", [1, 2])
def test_one_graft_without_candidate_or_time_then_the_final_g_is_confirmed(
    tmp_path, monkeypatch, need_compiler, count,
):
    root, controller, fixture = graft_campaign(tmp_path, monkeypatch, count)
    fixture.reopen = count == 2
    with controller:
        post = controller.run()["postprocess"]
        assert post["status"] == "complete" and len(post["steps"]) == 1
        step = post["steps"][0]
        mission = json.loads(controller.db.one("SELECT mission FROM trials WHERE id=?",
                                               (step["mission_id"],))["mission"])
        if count == 1:
            # No other program: the step still makes one targeted change of the base itself.
            assert step["candidate"] is None and step["input_ids"] == [post["initial_base_id"]]
            assert mission["sources"] == [post["initial_base_id"]]
            assert post["stop_decision"]["controller_budget_stop"] is True
        else:
            assert step["candidate"]["category"] == "tree_best" and len(step["input_ids"]) == 2
            assert post["stop_decision"]["reason"] == "No remaining candidate outside the current base"
        assert mission["base_source_id"] == post["initial_base_id"] and mission["parent_id"] is None
        # The final G is the final base: the graft when kept, else the initial measured base,
        # never a rejected attempt.
        kept = step["verdict"]["decision"] == "kept"
        assert post["mission_id"] == post["base_id"] == (step["mission_id"] if kept else post["initial_base_id"])
        assert post["outcome"]["correct"] is True
        controller.confirm()
        final = controller.status()["final_g_confirmation"]
        assert final["status"] == "confirmed" and final["experiment_id"] == post["mission_id"]
        assert final["outcome"]["commit"] == post["outcome"]["commit"]


def test_without_a_kept_graft_the_initial_base_is_the_confirmed_final_g(tmp_path, monkeypatch, need_compiler):
    # ROMEO job 852125: no graft was faster, and the mandatory confirmation went to the last
    # rejected attempt instead of the base that the assembly delivered.
    _, controller, _ = graft_campaign(tmp_path, monkeypatch, 3)
    timed(controller, monkeypatch, {"T1": [0.8], "T2": [0.6], "T3": [0.9],
                                    "G-graft-1": [0.7], "G-graft-2": [0.65], "G-graft-3": [0.75]})
    with controller:
        post = controller.run()["postprocess"]
        assert post["status"] == "complete" and len(post["steps"]) >= 2
        assert {step["verdict"]["reason"] for step in post["steps"]} == {"not_faster"}
        assert post["mission_id"] == post["base_id"] == post["initial_base_id"]
        assert post["outcome"]["correct"] is True
        controller.confirm()
        epoch = controller.epoch()["id"]
        plan = controller.db.get(f"confirmation_plan:{epoch}")
        assert post["initial_base_id"] in {candidate["id"] for candidate in plan}
        assert not any(candidate.get("mandatory_final_g") for candidate in plan)
        final = controller.status()["final_g_confirmation"]
        assert final["status"] == "confirmed" and final["experiment_id"] == post["initial_base_id"]
        assert final["eligible_for_promotion"] is True


def test_infrastructure_failure_keeps_the_score_absent_and_the_last_completed_final_g(
    tmp_path, monkeypatch, need_compiler,
):
    root, controller, fixture = graft_campaign(tmp_path, monkeypatch, 3)
    timed(controller, monkeypatch, {"T1": [0.8], "T2": [0.6], "T3": [0.9], "G-graft-1": [0.4]},
          infrastructure={"G-graft-2"})
    with controller:
        post = controller.run()["postprocess"]
        assert post["status"] == "failed" and len(post["steps"]) == 2
        first, failed = post["steps"]
        assert first["verdict"]["decision"] == "kept"
        assert failed["status"] == "failed" and "verdict" not in failed
        row = controller.db.one("SELECT state,result FROM trials WHERE id=?", (failed["mission_id"],))
        assert row["state"] == "infrastructure_error" and json.loads(row["result"])["score"] is None
        assert rewards(controller.db, "e1:G-graft-2") == {}  # No tell: the ask was rolled back.
        assert post["mission_id"] == post["base_id"] == first["mission_id"]
        calls = len(fixture.calls)
        controller.run()
        assert len(fixture.calls) == calls
        controller.confirm()
        final = controller.status()["final_g_confirmation"]
        assert final["status"] == "confirmed" and final["experiment_id"] == first["mission_id"]


def test_infrastructure_failure_at_the_last_allowed_step_keeps_the_kept_graft_as_final_g(
    tmp_path, monkeypatch, need_compiler,
):
    _, controller, fixture = graft_campaign(tmp_path, monkeypatch, 4)
    timed(controller, monkeypatch, {"T1": [0.8], "T2": [0.6], "T3": [0.9], "T4": [0.95],
                                    "G-graft-1": [0.4], "G-graft-2": [0.3]}, infrastructure={"G-graft-3"})
    with controller:
        post = controller.run()["postprocess"]
        assert post["status"] == "failed" and len(post["steps"]) == post["limits"]["limit"] == 3
        _, kept, failed = post["steps"]
        assert kept["verdict"]["decision"] == "kept" and failed["status"] == "failed" and "verdict" not in failed
        # The failed last attempt never replaces the kept graft as the confirmed final G.
        assert post["mission_id"] == post["base_id"] == kept["mission_id"]
        assert post["outcome"]["correct"] is True
        row = controller.db.one("SELECT state,result FROM trials WHERE id=?", (failed["mission_id"],))
        assert row["state"] == "infrastructure_error" and json.loads(row["result"])["score"] is None
        assert rewards(controller.db, "e1:G-graft-3") == {}
        calls = len(fixture.calls)
        controller.run()
        assert len(fixture.calls) == calls
        controller.confirm()
        assert controller.status()["final_g_confirmation"]["experiment_id"] == kept["mission_id"]


def test_an_interruption_at_the_last_allowed_step_keeps_the_kept_graft_as_final_g(
    tmp_path, monkeypatch, need_compiler,
):
    _, controller, _ = graft_campaign(tmp_path, monkeypatch, 4)
    timed(controller, monkeypatch, {"T1": [0.8], "T2": [0.6], "T3": [0.9], "T4": [0.95],
                                    "G-graft-1": [0.4], "G-graft-2": [0.3]})
    mission = completion._mission

    def killed(controller, epoch, baseline, state, **kwargs):
        made = mission(controller, epoch, baseline, state, **kwargs)
        if kwargs["merge"]["step"] == kwargs["merge"]["max_steps"]:
            raise KeyboardInterrupt("job killed during the last Mother turn")
        return made

    monkeypatch.setattr(completion, "_mission", killed)
    with controller:
        with pytest.raises(KeyboardInterrupt):
            controller.run()
        post = finalize(controller, controller.epoch(), controller._baseline(controller.epoch()))
        assert post["status"] == "interrupted" and len(post["steps"]) == post["limits"]["limit"] == 3
        _, kept, last = post["steps"]
        assert kept["verdict"]["decision"] == "kept" and last["status"] == "interrupted"
        # The attempt was persisted before the kill, but never in place of the kept graft.
        assert last["final"] is False
        assert post["mission_id"] == post["base_id"] == kept["mission_id"]
        controller.confirm()
        assert controller.status()["final_g_confirmation"]["experiment_id"] == kept["mission_id"]


def test_interrupted_graft_loop_is_never_replayed(tmp_path, monkeypatch, need_compiler):
    _, controller, fixture = graft_campaign(tmp_path, monkeypatch, 3)
    integrate = completion._integrate

    def interrupt(controller, epoch, baseline, state, **kwargs):
        if len(state["steps"]) == 1:
            raise KeyboardInterrupt("offline interruption between two Mother turns")
        return integrate(controller, epoch, baseline, state, **kwargs)

    monkeypatch.setattr(completion, "_integrate", interrupt)
    with controller:
        with pytest.raises(KeyboardInterrupt):
            controller.run()
        before, costs = len(fixture.calls), controller.db.costs()
        post = finalize(controller, controller.epoch(), controller._baseline(controller.epoch()))
        assert post["status"] == "interrupted" and len(post["steps"]) == 1
        assert post["mission_id"] == post["base_id"]
        assert len(fixture.calls) == before and controller.db.costs() == costs
        controller.run()
        assert len(fixture.calls) == before


def test_a_failed_remeasure_keeps_the_base_and_changes_no_score(tmp_path, monkeypatch, need_compiler):
    _, controller, fixture = graft_campaign(tmp_path, monkeypatch, 3)
    timed(controller, monkeypatch, {"T1": [0.8], "T2": [0.6], "T3": [0.9], "G-graft-1": [0.4], "G-graft-2": [0.3]})
    remeasure, calls = Evaluator.remeasure, []

    def failing(self, reference, winner, epoch, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise InfrastructureError("offline target lost during the fresh series")
        return remeasure(self, reference, winner, epoch, **kwargs)

    monkeypatch.setattr(Evaluator, "remeasure", failing)
    with controller:
        post = controller.run()["postprocess"]
        first, second = post["steps"][:2]
        assert first["verdict"]["reason"] == "remeasure_unavailable" and first["base_after_id"] == first["base_id"]
        assert "offline target lost" in first["verdict"]["remeasurement"]["error"]
        score = json.loads(controller.db.one("SELECT result FROM trials WHERE id=?",
                                             (first["mission_id"],))["result"])["score"]
        assert rewards(controller.db, "e1:G-graft-1") == {"G": [score]}  # Its search score stays.
        # The loop goes on from the unchanged base; each series has its own seed and phase.
        assert second["base_id"] == first["base_id"] and second["verdict"]["decision"] == "kept"
        assert [call["phase"] for call in calls] == ["graft", "graft"]
        assert calls[0]["seed"] != calls[1]["seed"]
        assert controller.db.get("timing_samples")["graft_remeasure"]


def test_reserved_steps_run_even_late_and_only_optional_steps_need_an_admission(
    tmp_path, monkeypatch, need_compiler,
):
    _, controller, fixture = graft_campaign(tmp_path, monkeypatch, 3)
    fixture.reopen = False  # The controller deadline has passed when the grafts start.
    timed(controller, monkeypatch, {"T1": [0.8], "T2": [0.6], "T3": [0.9], "G-graft-1": [0.4]})
    graft_steps_of = completion.independent_budget.graft_steps

    def two_reserved(config, width):
        return {**graft_steps_of(config, width), "reserved": 2}

    monkeypatch.setattr(completion.independent_budget, "graft_steps", two_reserved)
    with controller:
        post = controller.run()["postprocess"]
        assert post["status"] == "complete" and post["limits"]["limit"] == 3
        # Both reserved steps ran past the deadline; the optional third needed time it lacked.
        assert len(post["steps"]) == 2 and all(step.get("verdict") for step in post["steps"])
        assert post["stop_decision"]["controller_budget_stop"] is True
        assert post["mission_id"] == post["steps"][0]["mission_id"] == post["base_id"]
        controller.confirm()
        assert controller.status()["final_g_confirmation"]["experiment_id"] == post["mission_id"]
