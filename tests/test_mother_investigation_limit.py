"""Mother's investigation informs the plan within a share of the mission; it must not replace the search."""
import copy
import json
import time
from types import SimpleNamespace

import pytest
from test_diagnostics import diagnostic_campaign  # noqa: F401

from hpc_forest import mother
from hpc_forest.core import InfrastructureError
from hpc_forest.registry import Registry
from hpc_forest.support.budgets import FINISH_STARTED

REPORT = dict.fromkeys(mother.INVESTIGATION_SCHEMA["required"], "Measured evidence")


def limited(db, wall_seconds, forest=None):
    return SimpleNamespace(db=db, config={"budget": {"wall_seconds": wall_seconds}, "forest": forest or {}})


def test_limit_is_a_quarter_of_the_mission_and_survives_a_resume(db):
    db.set("deadline", time.time() + 7200)
    controller = limited(db, 3600)
    limit = mother.investigation_limit(controller, 1)
    assert (limit["share"], limit["seconds"], limit["skipped"]) == (0.25, 900, False)
    assert limit["expires_at"] == pytest.approx(time.time() + 900, abs=5)
    controller.config["budget"]["wall_seconds"] = 60
    assert mother.investigation_limit(controller, 1) == limit
    assert mother.investigation_limit(controller, 2)["skipped"]


@pytest.mark.parametrize("minutes,skipped", [(15, True), (20, True), (27, True), (28, False), (60, False)])
def test_short_missions_plan_without_an_investigation(db, minutes, skipped):
    db.set("deadline", time.time() + minutes * 60)
    limit = mother.investigation_limit(limited(db, minutes * 60), 1)
    assert limit["skipped"] is skipped
    assert limit["seconds"] == pytest.approx(minutes * 15, abs=1)


def test_the_remaining_deadline_bounds_the_limit(db):
    db.set("deadline", time.time() + 100)
    limit = mother.investigation_limit(limited(db, 3600), 1)
    assert limit["seconds"] <= 100 and limit["skipped"]


def test_a_configured_share_replaces_the_quarter(db):
    db.set("deadline", time.time() + 7200)
    assert mother.investigation_limit(limited(db, 3600, {"investigation_share": 0.5}), 1)["seconds"] == 1800


@pytest.mark.parametrize("share", [0, -0.1, 1.5, "0.25", True, None])
def test_an_invalid_share_is_refused(db, share):
    with pytest.raises(InfrastructureError, match="investigation_share"):
        mother.investigation_limit(limited(db, 3600, {"investigation_share": share}), 1)
    assert db.get("investigation_limit:1") is None


def capture(monkeypatch, data):
    published = []
    def publish(_, request):
        published.append(copy.deepcopy(request))
        return "a" * 64
    monkeypatch.setattr("hpc_forest.mother.mailbox.publish_request", publish)
    monkeypatch.setattr("hpc_forest.mother.mailbox.wait_response", lambda *_: {
        "usage": {"token_accounting": "exact", "tokens": 17, "llm_calls": 1}, "data": data})
    return published


def test_a_limited_investigation_expires_at_its_limit_and_is_told_so(mother_setup, monkeypatch):
    controller, mission, context = mother_setup
    published = capture(monkeypatch, REPORT)
    expires = time.time() + 500
    result = mother.plan_for(controller, mission, {**context, "deadline_policy": FINISH_STARTED,
                                                   "investigation_expires_at": expires}, "investigation")
    assert result["status"] == "complete"
    request = published[0]
    assert request["expires_at"] == expires and "deadline_policy" not in request
    hint = json.loads(request["messages"][1]["content"])["investigation_time_limit_as_data"]
    assert 490 <= hint["seconds"] <= 500 and "without this report" in hint["policy"]


def test_an_expired_limit_publishes_nothing(mother_setup, monkeypatch):
    controller, mission, context = mother_setup
    published = capture(monkeypatch, REPORT)
    result = mother.plan_for(controller, mission, {**context, "deadline_policy": FINISH_STARTED,
                                                   "investigation_expires_at": time.time() - 1}, "investigation")
    assert result["status"] == "not_invoked_expired" and published == []


def test_other_mother_calls_still_finish_once_started(mother_setup, monkeypatch):
    controller, mission, context = mother_setup
    published = capture(monkeypatch, {"analysis": "Evidence", "A": "a", "B": "b", "C": "c", "G": "g"})
    mother.plan_for(controller, mission, {**context, "deadline_policy": FINISH_STARTED,
                                          "investigation_expires_at": time.time() + 500}, "preparation")
    request = published[0]
    assert request["expires_at"] is None and request["deadline_policy"] == FINISH_STARTED
    assert "investigation_time_limit_as_data" not in json.loads(request["messages"][1]["content"])


@pytest.fixture
def forest(diagnostic_campaign):  # noqa: F811
    root, config = diagnostic_campaign
    db = Registry(root / "registry.sqlite3")
    epoch = db.one("SELECT * FROM epochs")
    baseline = json.loads(db.one("SELECT payload FROM evaluations")["payload"])
    controller = SimpleNamespace(root=root, config=config, db=db)
    yield controller, epoch, baseline
    db.close()


def plan_with(monkeypatch, investigation):
    calls = []
    def plan(controller, mission, context, phase):
        calls.append((phase, copy.deepcopy(context)))
        if phase == "investigation":
            return investigation
        return {"status": "complete", "request_sha256": phase, "slot_id": "fixture",
                "plan": {"analysis": "From evidence", "G": "Integrate",
                         "children": [{"subject": "Model subject", "objective": "Model objective"}]}}
    monkeypatch.setattr(mother, "plan_for", plan)
    monkeypatch.setattr(mother, "publish_forest", lambda *args: None)
    return calls


def events(db, kind):
    return [json.loads(row["payload"]) for row in db.rows("SELECT payload FROM events WHERE kind=?", (kind,))]


def test_a_short_mission_skips_the_investigation_and_still_plans(forest, monkeypatch):
    controller, epoch, baseline = forest
    controller.config = {**controller.config, "budget": {**controller.config["budget"], "wall_seconds": 1200}}
    calls = plan_with(monkeypatch, REPORT)
    selected = mother.prepare_forest(controller, epoch, baseline)
    assert [phase for phase, _ in calls] == ["preparation"]
    assert "investigation" not in calls[0][1] and selected["parallelism"] == 1
    assert events(controller.db, "mother_investigation_skipped")[0]["seconds"] == 300
    assert controller.db.get(f"investigation:{epoch['id']}") is None


def test_an_investigation_stopped_by_its_limit_leaves_the_plan_to_mother(forest, monkeypatch):
    controller, epoch, baseline = forest
    now = time.time()
    controller.db.set(f"investigation_limit:{epoch['id']}", {"seconds": 400.0, "started_at": now - 370,
                      "expires_at": now + 30, "skipped": False})
    calls = plan_with(monkeypatch, {"status": "interrupted_not_replayed"})
    mother.prepare_forest(controller, epoch, baseline)
    assert [phase for phase, _ in calls] == ["investigation", "preparation"]
    assert calls[0][1]["investigation_expires_at"] == now + 30
    assert "investigation" not in calls[1][1]
    assert events(controller.db, "mother_investigation_stopped_at_limit")[0]["status"] == "interrupted_not_replayed"


@pytest.mark.parametrize("status", ["model_or_interface_failure", "invalid_model_plan", "interrupted_not_replayed"])
def test_an_investigation_failing_before_its_limit_still_stops_the_mission(forest, monkeypatch, status):
    controller, epoch, baseline = forest
    controller.db.set(f"investigation_limit:{epoch['id']}", {"seconds": 600.0, "started_at": time.time(),
                      "expires_at": time.time() + 600, "skipped": False})
    calls = plan_with(monkeypatch, {"status": status})
    with pytest.raises(InfrastructureError, match="Mother investigation incomplete: " + status):
        mother.prepare_forest(controller, epoch, baseline)
    assert [phase for phase, _ in calls] == ["investigation"]
