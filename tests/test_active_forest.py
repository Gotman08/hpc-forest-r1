"""The persisted active forest record: one owner, unchanged bytes, pinned shape."""
import copy
import re
import sqlite3
import types
import typing
from pathlib import Path
from typing import Any, Literal

import pytest
from test_active_architecture import action, campaign, decision, reply, report_data, trial  # noqa: F401
from test_active_corrections import analyze, close, corrected, descendant  # noqa: F401

from hpc_forest import (
    active_contract,
    active_forest,
    active_lifecycle,
    active_settings,
    active_state,
)
from hpc_forest import active_control as controls
from hpc_forest.active_forest import (
    NAME,
    ActionResult,
    ActiveForest,
    Child,
    Closing,
    Lifecycle,
    Protection,
    children,
    closing,
    default,
    event,
    imports,
    key,
    lifecycle,
    protections,
    read,
    save,
    state,
)
from hpc_forest.active_settings import VERSION
from hpc_forest.active_snapshot import freeze
from hpc_forest.active_state import apply
from hpc_forest.core import canonical, digest
from hpc_forest.registry import Registry
from hpc_forest.search import Search

# A v5 engine record (protections without reserved_seconds or unrelated_admissions,
# an implicit closing, a null report id) plus an unknown key: all round-trip untouched.
LEGACY = {"version": "hpc-forest-active-v5-batched-exploration", "revision": 3,
          "children": [{"role": "T3", "subject": "s", "objective": "o", "stop_condition": "c",
                        "base_commit": "b", "base_source_id": "x", "source_ids": ["x"],
                        "kind": "research", "experiment_budget_seconds": 12,
                        "control_decision_id": "j:0"}],
          "suspended": ["T2"], "imports": {"T3": ["x"]}, "advice": {}, "analysts": {},
          "jobs": ["j"], "decisions": {}, "mother_watermark": "w", "closed": False,
          "mother_reports": {"T1": None}, "mother_evidence_ids": ["x"], "unknown": [1, 2],
          "lifecycle": {"closing": {"id": "idle-w", "requested_at": 1.5, "evidence_ids": ["x"],
                                    "implicit": True},
                        "review_revision": 2, "protections": {"T1": {
                            "source_id": "x", "remaining": 1, "reason": "measured_progress",
                            "admissions": ["y"]}},
                        "protected_seconds_reserved": 3.0, "protection_limit_seconds": 60,
                        "observed_ids": ["x"], "idle_review_key": "w", "closure_history": []}}


@pytest.fixture
def registry(tmp_path):
    db = Registry(tmp_path / "registry.sqlite3")
    yield db
    db.close()


def stored(db):
    row = db.one("SELECT value FROM metadata WHERE key=?", (key(1),))
    return row and row["value"]


def test_absent_record_reads_as_a_fresh_unsaved_default(registry):
    fresh = {"version": VERSION, "revision": 0, "children": [], "suspended": [], "imports": {},
             "advice": {}, "analysts": {}, "jobs": [], "decisions": {}, "mother_watermark": None,
             "closed": False}
    assert NAME == "active_forest" and key(1) == "active_forest:1"
    assert state(registry, 1) == default() == fresh
    assert stored(registry) is None
    first = state(registry, 1)
    for name in ("children", "suspended", "jobs"):
        first[name].append({"role": "T9"})
    for name in ("imports", "advice", "analysts", "decisions"):
        first[name]["T9"] = {}
    assert state(registry, 1) == default() == fresh  # No container is shared between calls.
    registry.set(key(1), None)  # Registry.get semantics: a stored null stays null.
    assert state(registry, 1) is None


def test_legacy_record_round_trips_byte_for_byte(registry):
    with registry.connection:
        registry.connection.execute("INSERT INTO metadata VALUES(?,?)", (key(1), canonical(LEGACY)))
    current = state(registry, 1)
    assert current == LEGACY
    assert lifecycle(current) is current["lifecycle"] and current == LEGACY
    save(registry, 1, current)
    assert stored(registry) == canonical(LEGACY)
    assert registry.rows("SELECT * FROM events") == []
    assert state(registry, 1) is not state(registry, 1)


def test_save_commits_the_record_and_its_events_together(registry):
    receipt = {"snapshot_id": "s", "actions": []}
    save(registry, 1, LEGACY, event("active_decision", receipt, 4.5))
    assert stored(registry) == canonical(LEGACY)
    assert registry.rows("SELECT kind,payload,created FROM events") == [
        {"kind": "active_decision", "payload": canonical(receipt), "created": 4.5}]
    with pytest.raises(sqlite3.ProgrammingError):
        save(registry, 1, {**LEGACY, "revision": 99}, ("broken", "{}"))
    assert state(registry, 1) == LEGACY
    assert len(registry.rows("SELECT * FROM events")) == 1


def test_event_rows_freeze_their_payload_when_created():
    payload = {"role": "T1"}
    row = event("active_decision", payload, 4.5)
    payload["role"] = "T2"
    assert row == ("active_decision", '{"role":"T1"}', 4.5)
    assert event("active_decision", payload, 5.0) == ("active_decision", '{"role":"T2"}', 5.0)


def test_apply_commits_its_receipt_with_its_decision_event(campaign):  # noqa: F811
    c = campaign
    one = trial(c, "T1", 8)
    snap = freeze(c, 1)
    choice = decision(snap, action("branch", sources=[one.id]))
    before, rows = stored(c.db), "SELECT kind,payload,created FROM events WHERE kind='active_decision'"
    c.db.connection.execute("CREATE TEMP TRIGGER refuse BEFORE INSERT ON events WHEN "
                            "NEW.kind='active_decision' BEGIN SELECT RAISE(ABORT, 'refused'); END")
    with pytest.raises(sqlite3.IntegrityError, match="refused"):
        apply(c.db, 1, "grow", snap, choice)
    assert stored(c.db) == before and c.db.rows(rows) == []  # Refusing the event refused the record.
    c.db.connection.execute("DROP TRIGGER refuse")
    receipt = apply(c.db, 1, "grow", snap, choice)
    assert state(c.db, 1)["decisions"]["grow"] == receipt
    assert c.db.rows(rows) == [{"kind": "active_decision", "payload": canonical(receipt),
                                "created": receipt["applied_at"]}]
    assert apply(c.db, 1, "grow", snap, choice) == receipt and len(c.db.rows(rows)) == 1


def test_lifecycle_accessors_never_reshape_a_record():
    current = default()
    assert closing(current) is None and protections(current) == {} and "lifecycle" not in current
    life = lifecycle(current)
    assert lifecycle(current) is life is current["lifecycle"]
    assert life == {"closing": None, "review_revision": 0, "protections": {},
                    "protected_seconds_reserved": 0.0, "protection_limit_seconds": None,
                    "observed_ids": [], "idle_review_key": None, "closure_history": []}
    partial = {"lifecycle": {"closing": {"id": "idle-review"}}}
    assert closing(partial) == {"id": "idle-review"} and protections(partial) == {}
    assert closing(LEGACY) is LEGACY["lifecycle"]["closing"]
    assert protections(LEGACY) is LEGACY["lifecycle"]["protections"]


def test_children_are_plan_trees_then_decided_trees(registry):
    registry.set("forest_plan:1", {"children": [{"role": "T1"}]})
    assert children(registry, 1) == [{"role": "T1"}]
    assert children(registry, 2) == []
    current = {**default(), "children": [{"role": "T2"}], "imports": {"T2": ["x"]}}
    assert children(registry, 1, current) == [{"role": "T1"}, {"role": "T2"}]
    assert children(registry, 1) == [{"role": "T1"}]
    save(registry, 1, current)
    assert children(registry, 1) == [{"role": "T1"}, {"role": "T2"}]
    assert imports(registry, 1, "T2") == ["x"] and imports(registry, 1, "T1") == []


def test_unstarted_budget_counts_decided_trees_without_a_trial_in_the_epoch(db):
    search = Search(db)
    search.ask(search.initialize(1, "T2", 23), ["T2"], 1, "base", 1, "unused",
               db.reserve("search", "T2"))
    current = {"children": [{"role": "T1", "experiment_budget_seconds": 12},
                            {"role": "T2", "experiment_budget_seconds": 30}, {"role": "T3"}]}
    # T2 started a trial and T3 promised no budget; a trial counts only in its own epoch.
    assert active_state._unstarted_seconds(db, 1, current) == 12
    assert active_state._unstarted_seconds(db, 2, current) == 42
    assert active_state._unstarted_seconds(db, 1, {"children": []}) == 0


def test_raw_read_only_connection_reads_the_same_record(registry, tmp_path):
    save(registry, 1, LEGACY)
    connection = sqlite3.connect((tmp_path / "registry.sqlite3").as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        assert read(connection, 1) == LEGACY
        assert read(connection, 2) is None
        assert read(connection, 2, {"children": []}) == {"children": []}
    finally:
        connection.close()


def test_schema_pins_required_and_optional_keys():
    assert ActiveForest.__required_keys__ == set(default())
    assert ActiveForest.__optional_keys__ == {"lifecycle", "mother_reports", "mother_evidence_ids"}
    assert Lifecycle.__required_keys__ == set(lifecycle({}))
    assert Lifecycle.__optional_keys__ == {"idle_recoveries"}
    assert Protection.__optional_keys__ == {"reserved_seconds", "unrelated_admissions"}
    assert Closing.__optional_keys__ == {"implicit"}
    assert Child.__required_keys__ == {"role"}
    assert ActionResult.__required_keys__ == {"id", "action", "status"}


def test_old_import_paths_reach_the_owners():
    for name in ("VERSION", "MODES", "DEFAULT", "settings", "enabled"):
        assert getattr(active_contract, name) is getattr(active_settings, name)
    assert active_settings.VERSION == "hpc-forest-active-v7-lineage-refinement"
    for name in ("key", "state", "children", "imports"):
        assert getattr(active_state, name) is getattr(active_forest, name)
    assert active_lifecycle.lifecycle is active_forest.lifecycle


def previous_report_watermark(current):
    life = current.get("lifecycle", {})
    return digest({"reports": {role: item.get("report_id") for role, item in current["analysts"].items()
                   if item.get("report_id")},
                   "closure": {"request": life["closing"], "revision": life.get("review_revision", 0)}
                   if life.get("closing") else None})


@pytest.mark.parametrize("life", [None, {"closing": None, "review_revision": 4},
                                  {"closing": {"id": "c", "requested_at": 1.0, "evidence_ids": []},
                                   "review_revision": 4},
                                  {"closing": {"id": "idle-review"}}])
def test_report_watermark_digest_is_unchanged(life):
    current = {**default(), "analysts": {"T1": {"report_id": "r1"}, "T2": {"status": "running"}}}
    if life is not None:
        current["lifecycle"] = life
    assert controls.report_watermark(current) == previous_report_watermark(current)


def outcome(function, *args):
    try:
        return function(*args)
    except (AttributeError, KeyError, TypeError) as exc:
        return type(exc), str(exc)


def test_malformed_lifecycles_fail_as_before(registry):
    """The lifecycle is read where it always was, so the same exception wins."""
    for current in (None, {"lifecycle": None}, {"lifecycle": "s", "analysts": []}):
        assert outcome(controls.report_watermark, current) == outcome(previous_report_watermark, current)
    save(registry, 1, {"analysts": {}, "lifecycle": None})
    with pytest.raises(AttributeError, match="'NoneType' object has no attribute 'get'"):
        active_state.context(registry, types.SimpleNamespace(epoch=1, role="T1", id="unknown"))


def test_only_the_owner_names_or_writes_the_record():
    owner = Path(active_forest.__file__)
    for path in owner.parent.rglob("*.py"):
        if path != owner:
            text = path.read_text(encoding="utf8")
            assert not re.search(r"[\"']active_forest\b", text), path
            assert "set(key(" not in text, path


def conforms(value, hint, path="record"):
    """required <= keys <= declared for every TypedDict, recursively, with the declared types."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if typing.is_typeddict(hint):
        keys_conform(value, hint, path)
    elif origin is types.UnionType:
        if value is not None:
            conforms(value, next(arg for arg in args if arg is not type(None)), path)
        assert value is not None or type(None) in args, path
    elif origin in (list, dict):
        assert type(value) is origin, path
        for name, item in (enumerate(value) if origin is list else value.items()):
            conforms(item, args[-1], f"{path}[{name}]" if origin is list else f"{path}.{name}")
    elif origin is Literal:
        assert value in args, (path, value)
    elif hint is float:
        assert type(value) in (int, float), (path, value)
    elif hint is not Any:
        assert type(value) is hint, (path, value)


def keys_conform(value, hint, path):
    assert type(value) is dict, path
    declared = hint.__required_keys__ | hint.__optional_keys__
    assert hint.__required_keys__ <= set(value) <= declared, (path, sorted(set(value) ^ declared))
    hints = typing.get_type_hints(hint)
    for name, item in value.items():
        conforms(item, hints[name], f"{path}.{name}")


@pytest.mark.parametrize("drift", [
    lambda r: r.update(unknown=1), lambda r: r.pop("jobs"), lambda r: r.update(revision="3"),
    lambda r: r.update(closed=None), lambda r: r["children"][0].pop("role"),
    lambda r: r["lifecycle"]["closing"].update(extra=1),
    lambda r: r["lifecycle"]["protections"]["T1"].update(reason="other")])
def test_conformance_check_rejects_schema_drift(drift):
    conforms(default(), ActiveForest)
    record = copy.deepcopy(LEGACY)
    del record["unknown"]
    conforms(record, ActiveForest)
    drift(record)
    with pytest.raises(AssertionError):
        conforms(record, ActiveForest)


def test_unguarded_engine_writes_conform_to_the_schema(campaign):  # noqa: F811
    c = campaign
    one, two = trial(c, "T1", 8), trial(c, "T2", 7)
    reply(c, controls.create(c, 1, "analyst", "T1"), report_data(one.id))
    failed = controls.create(c, 1, "analyst", "T2")
    failed["maximum"] = 1
    reply(c, failed, report_data("fabricated"))
    mother = controls.create(c, 1, "mother")
    trial(c, "T1", 9)
    controls.refresh_queued(c, mother)
    snap = freeze(c, 1)
    grown = apply(c.db, 1, "grow", snap, decision(snap, action("branch", sources=[one.id]),
        action("integrate", sources=[one.id, two.id]), action("refine", "T1", sources=[one.id]),
        action("share", "T2", [one.id]), action("continue", "T1"), action("suspend", "T2")))
    snap = freeze(c, 1)
    ended = apply(c.db, 1, "end", snap, decision(snap, action("resume", "T2"), action("close")))
    assert {item["status"] for item in grown["actions"] + ended["actions"]} == {"applied"}
    current = state(c.db, 1)
    assert current["analysts"]["T2"]["status"] == "unavailable"
    assert current["mother_reports"] == {"T1": current["analysts"]["T1"]["report_id"], "T2": None}
    assert [child["kind"] for child in current["children"]] == [
        "research", "intermediate_integration", "refinement"]
    assert current["closed"] and "lifecycle" not in current
    conforms(current, ActiveForest)


def test_guarded_engine_writes_conform_to_the_schema(corrected):  # noqa: F811
    c = corrected
    good = trial(c, "T1")
    active_lifecycle.observe(c.db, 1, good.id)
    analyze(c, "T1")
    close(c, "request")
    assert close(c, "review")["actions"][0]["closure_deferred"] == "protected_experiments"
    descendant(c, good, 0)
    controls.create(c, 1, "mother")
    current = state(c.db, 1)
    current["suspended"] = ["T1", "T2"]
    save(c.db, 1, current)
    assert active_lifecycle.idle_review(c.db, 1)
    assert active_lifecycle.resume_after_idle_review(c.db, 1, ["T1", "T2"])
    c.db.set("active_unavailable:1", {"T1": "exhausted"})
    close(c, "final-request")
    assert close(c, "final")["actions"][0]["closure_confirmed"]
    current = state(c.db, 1)
    life = current["lifecycle"]
    assert current["closed"] and life["idle_recoveries"] and life["protections"]["T1"]["admissions"]
    assert [len(entry) for entry in life["closure_history"]] == [3, 4, 5]
    conforms(current, ActiveForest)
