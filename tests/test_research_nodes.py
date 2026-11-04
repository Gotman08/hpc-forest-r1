"""Steps shared by both research schedulers, in isolation."""
import json
from concurrent.futures import Future
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_forest.backends import Generated
from hpc_forest.core import BudgetExhausted, ForestError, InfrastructureError, Mission
from hpc_forest.registry import Registry
from hpc_forest.research_nodes import (
    claim_wave,
    generate_node,
    node_entry,
    prepare_wave,
    release,
    setup_failed,
    wave_due,
    wave_interrupted,
)

BASELINE = {"id": "baseline-e1"}


class Ledger(Registry):
    """In-memory registry recording the order of writes, settlements and wave admissions."""

    def __init__(self, wave=None):
        super().__init__(Path(":memory:"))
        self.calls, self.wave = [], wave

    def set(self, key, value):
        self.calls.append(("set", key))
        super().set(key, value)

    def event(self, kind, payload):
        self.calls.append(("event", kind, payload))
        super().event(kind, payload)

    def settle_tokens(self, slot, used, **kwargs):
        self.calls.append(("settle_tokens", slot, used))

    def reserve_research_wave(self, roles, cursor):
        self.calls.append(("reserve_research_wave", roles, cursor))
        if isinstance(self.wave, Exception):
            raise self.wave
        return self.wave


class Controller:
    def __init__(self, db, contexts=None, fatal=None, failure="infrastructure_error"):
        self.db, self.calls = db, db.calls
        self.contexts, self.fatal, self.failure = contexts or {}, fatal, failure
        self.search = SimpleNamespace(
            recover_pending=lambda: self.calls.append(("recover_pending",)))

    def _new_mission(self, role, epoch, slot):
        self.calls.append(("new_mission", role, epoch["id"], slot))
        context = self.contexts.get(role, {"role": role})
        if isinstance(context, Exception):
            raise context
        return mission(role), context, slot

    def _complete_generation(self, mission, slot, generated, baseline):
        self.calls.append(("complete", mission, slot, generated, baseline))
        return self.fatal

    def infrastructure_failure(self):
        self.calls.append(("infrastructure_failure",))
        return self.failure


def mission(role):
    return Mission(id=role + "-1", tree_id="e1:" + role, trial_id="1", epoch=1, role=role,
                   base_commit="base", parent_id=None, delegation_parent="root", depth=1, ordinal=1,
                   worktree="wt", sources=["s"], transformations={"TILE": 8})


def admitted(db, role, slot):
    """A pending trial, as left by a setup failure after the search admitted it."""
    with db.connection:
        db.connection.execute(
            "INSERT INTO epochs(id,base_commit,protocol_id,created) VALUES(1,'b','p',1)")
        db.connection.execute("INSERT INTO slots(id,phase,purpose,tokens_reserved,created) "
                              "VALUES(?,'search',?,0,1)", (slot, "role:" + role))
        db.connection.execute("INSERT INTO trees(id,epoch,role,checkpoint,sha256,version) "
                              "VALUES(?,1,?,'','','')", ("e1:" + role, role))
        db.connection.execute("INSERT INTO trials VALUES(?,?,'1',1,?,?,?,'','pending',NULL,1)",
                              (role + "-1", "e1:" + role, role, slot,
                               json.dumps(asdict(mission(role)))))
    return mission(role)


def test_setup_failure_settles_its_admitted_trial_before_reporting_it():
    db = Ledger()
    abandoned = admitted(db, "T1", "slot-1")
    controller = Controller(db, fatal="infrastructure_error")
    error = InfrastructureError("Context setup failed")
    assert setup_failed(controller, "T1", "slot-1", error, BASELINE) == (
        "infrastructure_error", True)
    assert db.calls == [
        ("complete", abandoned, "slot-1", Generated(
            0, {"llm_calls": 0, "generation_not_started": "setup_failure"},
            error="Context setup failed", infrastructure_error=True), BASELINE),
        ("event", "research_setup_failed", {"role": "T1", "reason": "Context setup failed"}),
    ]


def test_setup_failure_without_a_trial_releases_its_slot_then_counts_the_failure():
    db = Ledger()
    controller = Controller(db, failure=None)
    error = ValueError("Malformed context")
    assert setup_failed(controller, "T2", "slot-2", error, BASELINE) == (None, False)
    assert db.calls == [
        ("settle_tokens", "slot-2", 0), ("infrastructure_failure",),
        ("event", "research_setup_failed", {"role": "T2", "reason": "Malformed context"})]
    db.calls.clear()
    controller.failure = "infrastructure_error"
    assert setup_failed(controller, "T2", None, OSError("No worktree"), BASELINE) == (
        "infrastructure_error", False)
    assert db.calls == [("infrastructure_failure",),
                        ("event", "research_setup_failed", {"role": "T2", "reason": "No worktree"})]


def test_release_settles_only_a_reserved_slot():
    db = Ledger()
    release(db, None)
    release(db, "slot-1")
    assert db.calls == [("settle_tokens", "slot-1", 0)]


def test_prepared_wave_returns_every_context_without_cleanup():
    db = Ledger(wave={"T1": "s1", "T2": "s2"})
    controller = Controller(db)
    batch = prepare_wave(controller, {"id": 1}, ["T1", "T2"], ForestError("No context"))
    assert batch == [(mission("T1"), {"role": "T1"}, "s1"), (mission("T2"), {"role": "T2"}, "s2")]
    assert db.calls == [("reserve_research_wave", ["T1", "T2"], 0),
                        ("new_mission", "T1", 1, "s1"), ("new_mission", "T2", 1, "s2")]


@pytest.mark.parametrize("failure", [{}, InfrastructureError("Setup failed"),
                                     ValueError("Bad context"), OSError("No worktree")])
def test_wave_setup_failure_abandons_every_slot_before_raising(failure):
    db = Ledger(wave={"T1": "s1", "T2": "s2", "T3": "s3"})
    controller = Controller(db, contexts={"T2": failure})
    empty = InfrastructureError("Initial tree has no context")
    with pytest.raises(type(failure) if failure else InfrastructureError) as raised:
        prepare_wave(controller, {"id": 1}, ["T1", "T2", "T3"], empty)
    assert raised.value is (failure or empty)
    assert db.calls == [("reserve_research_wave", ["T1", "T2", "T3"], 0),
                        ("new_mission", "T1", 1, "s1"), ("new_mission", "T2", 1, "s2"),
                        ("recover_pending",), ("settle_tokens", "s1", 0),
                        ("settle_tokens", "s2", 0), ("settle_tokens", "s3", 0)]


@pytest.mark.parametrize("refusal", [BudgetExhausted("Search admission is permanently closed"),
                                     ForestError("An interrupted research wave cannot replay")])
def test_wave_admission_refusal_propagates_without_any_cleanup(refusal):
    db = Ledger(wave=refusal)
    with pytest.raises(type(refusal)) as raised:
        prepare_wave(Controller(db), {"id": 1}, ["T1", "T2"], ForestError("No context"))
    assert raised.value is refusal
    assert db.calls == [("reserve_research_wave", ["T1", "T2"], 0)]


def test_unexpected_wave_error_is_not_mistaken_for_a_setup_failure():
    db = Ledger(wave={"T1": "s1"})
    controller = Controller(db, contexts={"T1": KeyError("bug")})
    with pytest.raises(KeyError):
        prepare_wave(controller, {"id": 1}, ["T1"], ForestError("No context"))
    assert db.calls == [("reserve_research_wave", ["T1"], 0), ("new_mission", "T1", 1, "s1")]


def test_claim_marks_the_wave_dispatched():
    db = Ledger()
    assert not wave_interrupted(db, 1)
    db.set("forest_wave:1:0", {"roles": ["T1", "T2"]})
    assert wave_interrupted(db, 1)
    claim_wave(db, 1, [(mission("T1"), {}, "s1"), (mission("T2"), {}, "s2")])
    assert not wave_interrupted(db, 1)
    claim = db.get("research_initial_dispatch:1")
    assert claim["mission_ids"] == ["T1-1", "T2-1"] and isinstance(claim["claimed_at"], float)


def test_wave_due_consults_an_operator_stop_last(tmp_path):
    db = Ledger()
    config = {"app_protocol": "forest-app-v1", "problem": "app-m1", "codex": {"session_id": "s"}}
    controller = SimpleNamespace(db=db, config=config, root=tmp_path / "campaign")
    assert wave_due(controller, {"T1": 0, "T2": 0}, None) and wave_due(controller, {"T1": 0}, 2)
    (tmp_path / "stop-request.json").write_text(json.dumps({
        "schema": "forest-operator-stop-v1", "mission_id": "m1", "session_id": "s",
        "requested_at": 1.0}), encoding="utf-8")
    # A started forest or a zero-round checkpoint never accepts the request here.
    assert not wave_due(controller, {"T1": 0, "T2": 1}, None)
    assert not wave_due(controller, {"T1": 0}, 0)
    assert db.get("operator_stop:1") is None
    assert not wave_due(controller, {"T1": 0}, None)
    assert db.get("operator_stop:1")["policy"] == "drain_then_confirm"


def test_node_entry_moves_to_evaluation_once_generated():
    future = Future()
    entry = {"role": "T1", "mission_id": "T1-1", "started_at": 5.0}
    assert node_entry(future, "T1", "T1-1", 5.0) == {**entry, "phase": "generation"}
    future.set_result((Generated(3), 5.0, 9.0))
    assert node_entry(future, "T1", "T1-1", 5.0) == {**entry, "phase": "evaluation",
                                                     "generation_finished_at": 9.0}


def test_generate_node_returns_the_failure_with_worker_timestamps():
    calls = []

    class Backend:
        def generate(self, mission, context, config, root):
            calls.append((mission, context, config, root))
            if context.get("fail"):
                raise InfrastructureError("Model unavailable")
            return Generated(5)

    controller = SimpleNamespace(backend=Backend(), config={"seed": 1}, root=Path("campaign"))
    generated, started, finished = generate_node(controller, "T1-1", {})
    assert generated == Generated(5) and started <= finished
    failed, started, finished = generate_node(controller, "T1-2", {"fail": True})
    assert isinstance(failed, InfrastructureError) and str(failed) == "Model unavailable"
    assert started <= finished
    assert calls == [("T1-1", {}, {"seed": 1}, Path("campaign")),
                     ("T1-2", {"fail": True}, {"seed": 1}, Path("campaign"))]
