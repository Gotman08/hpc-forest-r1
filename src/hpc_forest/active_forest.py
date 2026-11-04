"""Owner of the persisted per-epoch active forest record, metadata 'active_forest:{epoch}'.

Engine code builds the record's key, encodes it and issues SQL for it only here; the web
app's lenient batch read composes f"{NAME}:{epoch}" itself. forest.py holds the initial
plan. The record stays the stored plain dict, legacy shapes included: the TypedDicts
document it. NotRequired keys are absent until a writer adds them, and '| None' is a
stored null.
"""
# No 'from __future__ import annotations': TypedDict would then not see Required and NotRequired,
# so every key would follow its class's total and the total=False classes would lose their
# Required keys.
import json
from typing import Any, Literal, NotRequired, Required, TypedDict

from .active_settings import VERSION
from .core import canonical

NAME = "active_forest"


class Child(TypedDict, total=False):
    role: Required[str]
    subject: str
    objective: str
    stop_condition: str
    base_commit: str
    base_source_id: str
    source_ids: list[str]
    kind: Literal["research", "intermediate_integration", "refinement"]
    experiment_budget_seconds: float
    control_decision_id: str
    cost_role: str
    refinement_trials: int


class Advice(TypedDict):
    decision_id: str
    interpretation: dict[str, Any]


class Analyst(TypedDict, total=False):
    watermark: list[str]
    last_job: str
    status: Literal["running", "complete", "unavailable"]
    report_id: str
    report: dict[str, Any]
    reviewed_ids: list[str]
    coverage: dict[str, Any]


class ActionResult(TypedDict, total=False):
    id: Required[str]
    action: Required[dict[str, Any]]
    status: Required[Literal["applied", "rejected"]]
    reason: str
    created_tree: str
    existing_tree: str
    base_source_id: str
    search_root: str
    policy: str
    closure_deferred: str
    closure_pending: bool
    closure_confirmed: bool
    resumed_roles: list[str]
    unavailable_analyses: list[str]
    hypotheses_reviewed: int


class Receipt(TypedDict):
    snapshot_id: str
    plan_revision: int
    resulting_revision: int
    actions: list[ActionResult]
    applied_at: float
    newer_evidence_ids: list[str]


class Closing(TypedDict):
    id: str
    requested_at: float
    evidence_ids: list[str]
    implicit: NotRequired[bool]


class Protection(TypedDict):
    source_id: str
    remaining: int
    reason: Literal["first_correct", "measured_progress"]
    admissions: list[str]
    reserved_seconds: NotRequired[float]
    unrelated_admissions: NotRequired[list[str]]


class ClosureEntry(TypedDict, total=False):
    decision_id: str
    closure_deferred: str
    closing_request: str
    closure_pending: bool
    closure_confirmed: bool
    resumed_roles: list[str]
    unavailable_analyses: list[str]
    evidence_ids: list[str]
    hypotheses_reviewed: int


class Lifecycle(TypedDict):
    closing: Closing | None
    review_revision: int
    protections: dict[str, Protection]
    protected_seconds_reserved: float
    protection_limit_seconds: float | None
    observed_ids: list[str]
    idle_review_key: str | None
    closure_history: list[ClosureEntry]
    idle_recoveries: NotRequired[list[str]]


class ActiveForest(TypedDict):
    version: str
    revision: int
    children: list[Child]
    suspended: list[str]
    imports: dict[str, list[str]]
    advice: dict[str, Advice]
    analysts: dict[str, Analyst]
    jobs: list[str]
    decisions: dict[str, Receipt]
    mother_watermark: str | None
    closed: bool
    mother_reports: NotRequired[dict[str, str | None]]
    mother_evidence_ids: NotRequired[list[str]]
    lifecycle: NotRequired[Lifecycle]


Event = tuple[str, str, float]  # kind, canonical payload, created


def key(epoch) -> str:
    return f"{NAME}:{epoch}"


def default() -> ActiveForest:
    """A new unsaved record, with fresh containers on every call."""
    return {"version": VERSION, "revision": 0, "children": [], "suspended": [], "imports": {},
            "advice": {}, "analysts": {}, "jobs": [], "decisions": {}, "mother_watermark": None,
            "closed": False}


def state(db, epoch) -> ActiveForest:
    """The stored value unchanged, decoded afresh on every call."""
    return db.get(key(epoch), default())


def read(connection, epoch, missing=None):
    """The stored value, or missing when absent, through a raw read-only sqlite3 connection."""
    row = connection.execute("SELECT value FROM metadata WHERE key=?", (key(epoch),)).fetchone()
    return json.loads(row[0]) if row else missing


def event(kind, payload, created) -> Event:
    """An events row; like Registry.event, the payload is frozen when called."""
    return kind, canonical(payload), created


def save(db, epoch, current: ActiveForest, *events: Event) -> None:
    """Write the record and its events in one transaction (Registry.set/event commit each)."""
    with db.connection:
        db.connection.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                              (key(epoch), canonical(current)))
        db.connection.executemany("INSERT INTO events(kind,payload,created) VALUES(?,?,?)", events)


def lifecycle(current) -> Lifecycle:
    return current.setdefault("lifecycle", {"closing": None, "review_revision": 0,
        "protections": {}, "protected_seconds_reserved": 0.0, "protection_limit_seconds": None,
        "observed_ids": [], "idle_review_key": None, "closure_history": []})


def closing(current) -> Closing | None:
    """Read-only: never adds the lifecycle key."""
    return current.get("lifecycle", {}).get("closing")


def protections(current) -> dict[str, Protection]:
    """Read-only: never adds the lifecycle key."""
    return current.get("lifecycle", {}).get("protections", {})


def children(db, epoch, current: ActiveForest | None = None) -> list[Child]:
    """Initial plan trees, then the trees created by decisions (of current when given)."""
    initial = db.get(f"forest_plan:{epoch}", {}).get("children", [])
    return [*initial, *(state(db, epoch) if current is None else current)["children"]]


def imports(db, epoch, role) -> list[str]:
    return state(db, epoch)["imports"].get(role, [])
