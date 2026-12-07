"""Bounded Mother planning: one planning turn, then the critique only within the Mother budget.

ROMEO job 852740 read 140 past missions: before the first tree trial, ablation v5 (90 min,
DeepSeek at max effort) spent a median 22 min, investigation 9.1, plan 7.4, critique 4.1.
"""
import copy
import json
import time
from types import SimpleNamespace

import pytest
from test_best_graft_application import application as application_fixture
from test_diagnostics import diagnostic_campaign  # noqa: F401
from test_memory import memory_db as memory_fixture
from test_mother_conversation import persistent_settings
from test_mother_review import review_fixture

from hpc_forest import mother
from hpc_forest.config import validate
from hpc_forest.core import ForestError, InfrastructureError
from hpc_forest.forest import MOTHER_SHARE, mother_budget
from hpc_forest.mother import prepare_forest
from hpc_forest.mother_review import critique_forecast
from hpc_forest.registry import Registry
from hpc_forest.support.budgets import FINISH_STARTED
from hpc_forest.webapp.execution import freeze_bundle
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.runner_support import extract_verified, prepare_project

memory_db = memory_fixture
application = application_fixture


def events(db, kind):
    return [json.loads(row["payload"]) for row in db.rows("SELECT payload FROM events WHERE kind=?", (kind,))]


def test_complete_planning_has_no_mother_budget(db):
    assert mother_budget(db, {"forest": {}, "budget": {"wall_seconds": 3600}}) is None


def test_the_budget_counts_from_the_mission_start(db):
    db.set("started", 1000.0)
    config = {"forest": {"mother_planning": "bounded"}, "budget": {"wall_seconds": 5400}}
    assert mother_budget(db, config) == {"share": MOTHER_SHARE, "seconds": 540.0,
                                         "started_at": 1000.0, "expires_at": 1540.0}
    config["forest"]["mother_share"] = 0.2
    assert mother_budget(db, config)["expires_at"] == 2080.0


@pytest.mark.parametrize("forest,message", [
    ({"mother_planning": "short"}, "mother_planning"),
    ({"mother_planning": "bounded", "mother_share": 0}, "mother_share"),
    ({"mother_planning": "bounded", "mother_share": 1.5}, "mother_share"),
    ({"mother_planning": "bounded", "mother_share": "0.1"}, "mother_share"),
])
def test_invalid_settings_are_refused(memory_db, forest, message):
    _, _, _, root = memory_db
    config = persistent_settings(root)
    config["forest"].update(forest)
    with pytest.raises(ForestError, match=message):
        validate(config)


def test_bounded_planning_requires_the_persistent_conversation(memory_db):
    _, _, _, root = memory_db
    config = persistent_settings(root)
    validate({**config, "forest": {**config["forest"], "mother_planning": "bounded"}})
    config["forest"].pop("conversation")
    config["forest"]["mother_planning"] = "bounded"
    with pytest.raises(ForestError, match="persistent Mother"):
        validate(config)


@pytest.fixture
def forest(diagnostic_campaign):  # noqa: F811
    root, config = diagnostic_campaign
    db = Registry(root / "registry.sqlite3")
    epoch = db.one("SELECT * FROM epochs")
    baseline = json.loads(db.one("SELECT payload FROM evaluations")["payload"])
    config = copy.deepcopy(config)
    config["forest"]["mother_planning"] = "bounded"
    controller = SimpleNamespace(root=root, config=config, db=db)
    yield controller, epoch, baseline
    db.close()


def plan_with(monkeypatch):
    calls = []
    def plan(controller, mission, context, phase):
        calls.append((phase, copy.deepcopy(context)))
        return {"status": "complete", "request_sha256": phase, "slot_id": "fixture",
                "plan": {"analysis": "From evidence", "G": "Integrate",
                         "children": [{"subject": "Model subject", "objective": "Model objective"}]}}
    monkeypatch.setattr(mother, "plan_for", plan)
    monkeypatch.setattr(mother, "publish_forest", lambda *args: None)
    return calls


def test_bounded_planning_has_no_investigation_turn_and_gives_the_plan_the_preflight(forest, monkeypatch):
    controller, epoch, baseline = forest
    controller.db.set("started", time.time() - 30)
    calls = plan_with(monkeypatch)
    selected = prepare_forest(controller, epoch, baseline)
    assert [phase for phase, _ in calls] == ["preparation"] and selected["parallelism"] == 1
    context = calls[0][1]
    assert context["diagnostic_preflight"] is True and "investigation" not in context
    assert context["mother_budget"]["seconds"] == pytest.approx(
        MOTHER_SHARE * controller.config["budget"]["wall_seconds"])
    assert events(controller.db, "mother_investigation_skipped") == [{"reason": "bounded_planning"}]
    assert controller.db.get(f"investigation_limit:{epoch['id']}") is None


def capture(monkeypatch, data):
    published = []
    def publish(_, request):
        published.append(copy.deepcopy(request))
        return "a" * 64
    monkeypatch.setattr("hpc_forest.mother.mailbox.publish_request", publish)
    monkeypatch.setattr("hpc_forest.mother.mailbox.wait_response", lambda *_: {
        "usage": {"token_accounting": "exact", "tokens": 17, "llm_calls": 1}, "data": data})
    return published


PLAN = {"analysis": "Evidence", "A": "a", "B": "b", "C": "c", "G": "g"}


def test_the_plan_is_told_its_remaining_budget_and_still_finishes(mother_setup, monkeypatch):
    controller, mission, context = mother_setup
    published = capture(monkeypatch, PLAN)
    budget = {"share": 0.1, "seconds": 540, "started_at": time.time() - 40, "expires_at": time.time() + 500}
    result = mother.plan_for(controller, mission, {**context, "deadline_policy": FINISH_STARTED,
                                                   "mother_budget": budget}, "preparation")
    assert result["status"] == "complete"
    request = published[0]
    assert request["expires_at"] is None and request["deadline_policy"] == FINISH_STARTED
    hint = json.loads(request["messages"][1]["content"])["planning_time_limit_as_data"]
    assert 490 <= hint["seconds"] <= 500 and "taken from measured trials" in hint["policy"]


def test_complete_planning_carries_no_time_hint(mother_setup, monkeypatch):
    controller, mission, context = mother_setup
    published = capture(monkeypatch, PLAN)
    mother.plan_for(controller, mission, {**context, "deadline_policy": FINISH_STARTED}, "preparation")
    assert "planning_time_limit_as_data" not in json.loads(published[0]["messages"][1]["content"])


def test_the_critique_forecast_uses_past_pages_then_half_the_plan(db):
    db.set("config", {"completion": {"initial_model_seconds": 120}})
    assert critique_forecast(db) == 120
    db.set("timing_samples", {"mother": [800.0, 400.0]})
    assert critique_forecast(db) == 200
    db.set("timing_samples", {"mother": [400.0], "mother_review": [90.0, 110.0, 300.0]})
    assert critique_forecast(db) == 110


def bounded_review(memory_db, monkeypatch, remaining):
    """The plan took 200 s, so a critique page is forecast at 100 s."""
    controller, original, calls = review_fixture(memory_db, monkeypatch)
    controller.config["forest"]["mother_planning"] = "bounded"
    controller.db.set("config", controller.config)
    budget = MOTHER_SHARE * controller.config["budget"]["wall_seconds"]
    controller.db.set("started", time.time() - (budget - remaining))
    controller.db.set("timing_samples", {"mother": [200.0]})
    return controller, calls


def test_a_critique_that_would_overrun_the_mother_budget_is_skipped(memory_db, monkeypatch):
    controller, calls = bounded_review(memory_db, monkeypatch, remaining=60)
    plan = prepare_forest(controller, {"id": 1, "base_commit": "base", "protocol_id": "p"}, {})
    assert calls == [] and plan["review_coverage"]["stop_reason"] == "mother_budget"
    assert plan["review_coverage"]["model_calls"] == 0 and plan["parallelism"] == 3
    admission = events(controller.db, "mother_budget_admission")[0]
    assert admission["can_review"] is False and admission["forecast_seconds"] == 100


def test_a_critique_within_the_mother_budget_still_runs(memory_db, monkeypatch):
    controller, calls = bounded_review(memory_db, monkeypatch, remaining=1000)
    plan = prepare_forest(controller, {"id": 1, "base_commit": "base", "protocol_id": "p"}, {})
    assert len(calls) == 2 and plan["review_coverage"]["model_calls"] == 2
    assert all(entry["can_review"] for entry in events(controller.db, "mother_budget_admission"))


def test_the_application_selects_bounded_planning_without_changing_the_default(application, tmp_path):
    store, settings, projects, default_prepared, missions = application
    assert "mother_planning" not in default_prepared["contract"]["contract"]
    mission = missions.launch(default_prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert "mother_planning" not in launch
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    control = prepare_project(root, launch)
    assert "mother_planning" not in control["forest"]
    project = store.get(default_prepared["project_id"])
    with pytest.raises(AppError, match="Mother"):
        projects.update(project["id"], {**project["contract"], "mother_planning": "short"})
    explicit = projects.update(project["id"], {**project["contract"], "mother_planning": "complete"})
    assert "mother_planning" not in explicit["contract"]
    chosen = projects.update(project["id"], {**project["contract"], "mother_planning": "bounded"})
    assert chosen["contract"]["mother_planning"] == "bounded"
    body = {key: value for key, value in chosen["contract"].items() if key != "mother_planning"}
    assert projects.update(project["id"], body)["contract"]["mother_planning"] == "bounded"
    prepared = projects.prepare(project["id"])
    mission = missions.launch(prepared["id"])
    bundle, launch = freeze_bundle(store, mission, settings)
    assert launch["mother_planning"] == "bounded"
    root = tmp_path / ("forest-app-" + mission["id"])
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert config["forest"]["mother_planning"] == "bounded"
    # The models never read the controller's planning mode: same statement, same other settings.
    assert {key: value for key, value in config["forest"].items() if key != "mother_planning"} == control["forest"]
    validate(config)
    tampered = tmp_path / "tampered"
    extract_verified(bundle, tampered)
    with pytest.raises(InfrastructureError, match="Mother planning"):
        prepare_project(tampered, {key: value for key, value in launch.items() if key != "mother_planning"})
