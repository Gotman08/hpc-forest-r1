"""Characterization of what both research schedulers decide, on deterministic fakes.

Only run_research is used, through its public signature. The trace keeps the effects
the schedulers own: their metadata keys and events, slot reservations and releases,
the roles they admit, their controller/search/control calls and the lifecycle calls
they make. Writes made inside collaborators are not recorded.
Workers finish in submission order: only submitted work takes a ticket, and only its
settlement releases the next one.

After an intended scheduler change: python tests/test_scheduler_trace.py --write
"""
from __future__ import annotations

import copy
import difflib
import json
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from hpc_forest import active_control, active_lifecycle, active_scheduler, forest_scheduler
from hpc_forest.active_snapshot import watermark
from hpc_forest.backends import Generated
from hpc_forest.core import BudgetExhausted, ForestError, InfrastructureError, Mission
from hpc_forest.registry import Registry
from hpc_forest.search.binary import SearchExhausted

FIXTURE = Path(__file__).with_name("fixtures") / "scheduler_traces.json"
# spy() records a lifecycle call only when its caller's module is listed here. List every
# module the schedulers delegate lifecycle calls to: moving a call elsewhere drops it from the
# trace and fails the comparison although behaviour is unchanged.
SCHEDULERS = {"hpc_forest.forest_scheduler", "hpc_forest.active_scheduler",
              "hpc_forest.research_nodes"}
KEYS = ("research_scheduler:", "research_pending:", "active_unavailable:",
        "research_initial_dispatch:", "plan_cursor:")
EVENTS = {"research_node_submitted", "research_node_settled", "research_setup_failed",
          "tree_exhausted", "budget_stop"}
LIFECYCLE = ("initialize", "observe", "admitted", "idle_review", "resume_after_idle_review")
READ_RESULTS = ("idle_review", "resume_after_idle_review")  # The others are discarded.
CONTROLS = ("recover", "create", "save", "admit_call", "exchange", "finish_call", "stop_unadmitted")
EMPTY_STATE = {"version": "fixture", "revision": 0, "children": [], "suspended": [], "imports": {},
               "advice": {}, "analysts": {}, "jobs": [], "decisions": {}, "mother_watermark": None,
               "closed": False}


def norm(value):
    if isinstance(value, dict):
        return {k: norm(v) for k, v in sorted(value.items()) if not k.endswith("_at")}
    if isinstance(value, list | tuple):
        return [norm(v) for v in value]
    return "<float>" if isinstance(value, float) else value


class Gate:
    """Ticket n is released after n settlements of ticketed work, so completions follow
    submissions. A trial settled without being submitted, after a setup failure, has none."""

    def __init__(self):
        self.cv = threading.Condition()
        self.tickets, self.settled = {}, 0

    def assign(self, name):
        with self.cv:
            self.tickets[name] = len(self.tickets)
            self.cv.notify_all()

    def settle(self, name):
        with self.cv:
            if name in self.tickets:
                self.settled += 1
                self.cv.notify_all()

    def wait(self, name):
        with self.cv:
            if not self.cv.wait_for(lambda: self.settled >= self.tickets.get(name, 1e9), 10):
                raise TimeoutError("Never released: " + name)


class Run:
    def __init__(self, spec, root):
        self.spec, self.root, self.script = spec, root, spec.get("script", {})
        self.trace, self.generated, self.exchanged, self.slots = [], [], [], {}
        self.gate, self.tick = Gate(), 1000.0

    def log(self, *item):
        self.trace.append(list(item))

    def slot(self, slot):
        return self.slots.setdefault(slot, f"slot{len(self.slots) + 1}") if slot else slot

    def clock(self):
        self.tick += 1
        return self.tick


class Recorder(Registry):
    def __init__(self, run):
        super().__init__(Path(":memory:"))
        self.run = run

    def set(self, key, value):
        if key.startswith("research_pending:"):
            self.run.log("set", key, [[e["role"], e.get("mission_id", e.get("job_id")),
                                       e.get("kind")] for e in value])
        elif key == "status" or key.startswith(KEYS):
            self.run.log("set", key, norm(value))
        super().set(key, value)

    def event(self, kind, payload):
        if kind in EVENTS:
            self.run.log("event", kind, norm(payload))
            if kind == "research_node_submitted":
                self.run.gate.assign(payload["experiment_id"])
        elif kind == "adaptive_admission":
            self.run.log("admit", payload["pending_roles"])
        super().event(kind, payload)

    def reserve(self, phase, purpose, tokens=0, **kwargs):
        slot = super().reserve(phase, purpose, tokens, **kwargs)
        self.run.log("reserve", phase, purpose, self.run.slot(slot))
        return slot

    def settle_tokens(self, slot, used, **kwargs):
        self.run.log("settle_tokens", self.run.slot(slot), used)
        super().settle_tokens(slot, used, **kwargs)

    def reserve_research_wave(self, roles, cursor):
        self.run.log("reserve_research_wave", list(roles), cursor)
        failure = self.run.script.get("wave")
        if failure:
            raise failure("Scripted wave admission failure")
        slots = {role: Registry.reserve(self, "search", "role:" + role) for role in roles}
        Registry.set(self, f"forest_wave:1:{cursor}", {"roles": list(roles), "slots": slots})
        self.run.log("wave_slots", {role: self.run.slot(slot) for role, slot in slots.items()})
        return slots


class Search:
    def __init__(self, run):
        self.run = run

    def initialize(self, epoch, role, seed, root_source_id=None):
        self.run.log("search.initialize", epoch, role, seed, root_source_id)

    def recover_pending(self):
        self.run.log("search.recover_pending")


class Backend:
    def __init__(self, run):
        self.run = run

    def generate(self, mission, context, config, root):
        self.run.gate.wait(mission.id)
        self.run.generated.append([mission.id, context, root == self.run.root])
        if self.run.script.get("raise:" + mission.id):
            raise InfrastructureError("Offline generation failure " + mission.id)
        return Generated(3, {"llm_calls": 1})


FAILURES = {"exhausted": SearchExhausted, "budget": BudgetExhausted, "setup": InfrastructureError,
            "value": ValueError, "oserror": OSError}


class Controller:
    def __init__(self, run, db, config):
        self.run, self.db, self.config, self.root = run, db, config, run.root
        self.search, self.backend = Search(run), Backend(run)
        self.attempts, self.completions = {}, 0

    def mission(self, role):
        ordinal = self.db.one("SELECT count(*) AS n FROM trials WHERE epoch=1 AND role=?",
                              (role,))["n"] + 1
        current = self.db.get("active_forest:1", EMPTY_STATE)
        plan = [*self.db.get("forest_plan:1")["children"], *current["children"]]
        child = next((c for c in plan if c["role"] == role), {})
        return Mission(id=f"{role}-{ordinal}", tree_id=f"e1:{role}", trial_id=str(ordinal), epoch=1,
                       role=role, base_commit="base", parent_id=None, delegation_parent="root",
                       depth=1, ordinal=ordinal, worktree=f"wt/{role}-{ordinal}",
                       control_decision_id=child.get("control_decision_id"))

    def insert(self, mission, slot, status, result=None):
        with self.db.connection:
            self.db.connection.execute(
                "INSERT OR IGNORE INTO trees(id,epoch,role,checkpoint,sha256,version) "
                "VALUES(?,1,?,'','','')", (mission.tree_id, mission.role))
            self.db.connection.execute(
                "INSERT INTO trials VALUES(?,?,?,1,?,?,?,'',?,?,?)",
                (mission.id, mission.tree_id, mission.trial_id, mission.role, slot,
                 json.dumps(asdict(mission)), status, result and json.dumps(result),
                 self.run.clock()))

    def _new_mission(self, role, epoch, slot=None):
        n = self.attempts[role] = self.attempts.get(role, 0) + 1
        self.run.log("new_mission", role, epoch["id"], self.run.slot(slot), n)
        default = self.run.script.get("default", "ok" if n <= 2 else "exhausted")
        outcome = self.run.script.get(f"{role}#{n}", default)
        mission = self.mission(role)
        if outcome in FAILURES:
            raise FAILURES[outcome](f"Scripted {outcome} for {role}")
        if outcome == "empty":
            self.insert(mission, slot, "completed", {"status": "depth_limited", "correct": None,
                                                     "mean_seconds": None})
            return mission, {}, slot
        self.insert(mission, slot, "pending")
        if outcome == "setup_pending":
            raise InfrastructureError(f"Scripted setup failure after admitting {role}")
        return mission, {"role": role, "ordinal": mission.ordinal}, slot

    def _complete_generation(self, mission, slot, generated, baseline):
        failed = isinstance(generated, Exception)
        self.run.log("complete", mission.id, self.run.slot(slot), baseline["id"],
                     f"{type(generated).__name__}: {generated}" if failed else
                     [generated.tokens, generated.usage, generated.error,
                      generated.infrastructure_error])
        seconds = round(2.0 / (1 + 0.25 * mission.ordinal), 4)
        result = ({"status": "infrastructure_error", "correct": None, "mean_seconds": None,
                   "score": None} if failed or generated.infrastructure_error else
                  {"status": "valid", "correct": True, "mean_seconds": seconds,
                   "score": round(1 / seconds, 4), "commit": "c-" + mission.id,
                   "times": [seconds, seconds]})
        with self.db.connection:
            self.db.connection.execute("UPDATE trials SET state='completed', result=? WHERE id=?",
                                       (json.dumps(result), mission.id))
        self.completions += 1
        for hook, *args in self.run.spec.get("hooks", {}).get(self.completions, []):
            HOOKS[hook](self, *args)
        self.run.gate.settle(mission.id)
        fatal = self.run.script.get("fatal:" + mission.id)
        return self.run.script.get("exception_fatal", "infrastructure_error") if failed else fatal

    def infrastructure_failure(self):
        self.run.log("infrastructure_failure")
        return self.run.script.get("infra", "infrastructure_error")

    def _notify_progress(self):
        self.run.log("notify_progress")


def edit_state(controller, change):
    current = controller.db.get("active_forest:1", copy.deepcopy(EMPTY_STATE))
    change(current)
    controller.db.set("active_forest:1", current)


def stop_file(controller, session="sess"):
    (controller.root.parent / "stop-request.json").write_text(json.dumps({
        "schema": "forest-operator-stop-v1", "mission_id": "m1", "session_id": session,
        "requested_at": 1.0}), encoding="utf-8")


HOOKS = {
    "deadline": lambda c: c.db.set("deadline", time.time() - 5),
    "stop": lambda c: c.db.set("operator_stop:1", {"policy": "drain_then_confirm"}),
    "stop_file": stop_file,
    "broken": lambda c: c.db.set("active_mother_broken:1", {"reason": "receipt lost"}),
    "closed": lambda c: edit_state(c, lambda s: s.update(closed=True)),
    "suspend": lambda c, *roles: edit_state(c, lambda s: s["suspended"].extend(roles)),
    "child": lambda c, child: edit_state(c, lambda s: s["children"].append(child)),
}


class Controls:
    """active_control and the analyst/Mother triggers, persisted as raw active_forest JSON."""

    def __init__(self, run, spec):
        self.run, self.spec, self.count = run, spec, 0

    def job(self, epoch, kind, role):
        self.count += 1
        identity = f"job{self.count}-{kind}" + (f"-{role}" if role else "")
        return {"id": identity, "epoch": epoch, "kind": kind, "role": role, "status": "ready",
                "budget_role": "@" + kind + (":" + role if role else ""), "calls": []}

    def recover(self, controller, epoch):
        self.run.log("controls.recover", epoch)
        jobs = [self.job(epoch, kind, role) for kind, role in self.spec.get("recovered", [])]
        for job in jobs:
            self.persist(controller, job, [])
        return jobs

    def persist(self, controller, job, seen):
        def change(current):
            current["jobs"].append(job["id"])
            if job["kind"] == "analyst":
                current["analysts"][job["role"]] = {**current["analysts"].get(job["role"], {}),
                                                    "watermark": seen, "last_job": job["id"],
                                                    "status": "running"}
            else:
                current["mother_reports"] = {r: a["report_id"]
                                             for r, a in current["analysts"].items()
                                             if a.get("report_id")}
                current["mother_evidence_ids"] = seen
                current["mother_watermark"] = active_control.report_watermark(current)
        edit_state(controller, change)

    def create(self, controller, epoch, kind, role=None):
        job = self.job(epoch, kind, role)
        self.run.log("controls.create", epoch, kind, role, job["id"])
        self.persist(controller, job, watermark(controller.db, epoch, role))
        return job

    def save(self, controller, job):
        self.run.log("controls.save", job["id"], job.get("trigger"))

    def admit_call(self, controller, job):
        number = len(job["calls"]) + 1
        denied = f"{job['id']}#{number}" in self.spec.get("deny", [])
        self.run.log("controls.admit_call", job["id"], number, denied)
        if denied:
            self.stop_unadmitted(controller, job)
            return None
        job["calls"].append({"number": number, "started_at": self.run.clock()})
        job["status"] = "running"
        self.run.gate.assign(f"{job['id']}#{number}")
        request = {"job": job["id"], "number": number}
        return request, f"sha-{job['id']}-{number}", f"calls/{job['id']}"

    def exchange(self, channel, request, sha, directory):
        self.run.gate.wait(f"{request['job']}#{request['number']}")
        self.run.exchanged.append([channel.name, request, sha, directory])
        return {"reply": request["job"], "number": request["number"]}, time.time()

    def finish_call(self, controller, job, response, finished):
        self.run.log("controls.finish_call", job["id"], response)
        if len(job["calls"]) < self.spec.get("reads", 1):
            job["status"] = "ready"
        else:
            job["status"] = "complete"
            if job["kind"] == "analyst":
                done = active_lifecycle.ids(controller.db, job["epoch"], job["role"])
                edit_state(controller, lambda s: s["analysts"][job["role"]].update(
                    report_id="report-" + job["id"], status="complete", reviewed_ids=done))
            elif self.spec.get("mother_closes"):
                edit_state(controller, lambda s: s.update(closed=True))
        self.run.gate.settle(f"{job['id']}#{response['number']}")

    def stop_unadmitted(self, controller, job):
        self.run.log("controls.stop_unadmitted", job["id"])
        job["status"] = "unavailable"

    def due(self, db, epoch, role, cfg):
        seen = db.get("active_forest:1", EMPTY_STATE)["analysts"].get(role, {}).get("watermark", [])
        reason = "completed_trials" if set(watermark(db, epoch, role)) - set(seen) else None
        self.run.log("due", role, reason)
        return reason

    def mother_due(self, db, epoch, cfg):
        current = db.get("active_forest:1", EMPTY_STATE)
        seen = current.get("mother_reports", {})
        fresh = sorted(r for r, a in current["analysts"].items()
                       if a.get("report_id") and a["report_id"] != seen.get(r))
        self.run.log("mother_due", fresh)
        return bool(fresh)


def spy(run, name, function):
    def call(*args, **kwargs):
        result = function(*args, **kwargs)
        if sys._getframe(1).f_globals.get("__name__") in SCHEDULERS:
            run.log("lifecycle." + name, [a for a in args[1:] if not isinstance(a, dict)],
                    result if name in READ_RESULTS else None)
        return result
    return call


def configure(spec):
    return {"roles": spec.get("roles", ["T1", "T2"]), "seed": 7, "problem": "app-m1",
            "forest": {"policy": "fixed", "active": {
                "mode": spec.get("mode", "local"),
                "control_workers": spec.get("control_workers", 1),
                "analysis_every": 1000, "closure_guards": spec.get("guards", False)}},
            "completion": {"policy": "finish-started", "reserve_policy": "adaptive",
                           "initial_model_seconds": 1},
            "budget": {"tokens": None, "search_slots": None, "confirmation_slots": 1,
                       "wall_seconds": 3600},
            "protocol": {"repetitions": 2, "confirmation_repetitions": 2, "warmups": 0},
            "codex": {"mailbox_dir": "mailbox", "session_id": "sess"},
            **({"app_protocol": "forest-app-v1"} if spec.get("app") else {})}


def final(run, db):
    keep = EVENTS | {"operator_stop_accepted"}
    events = [row["kind"] for row in db.rows("SELECT kind FROM events ORDER BY id")
              if row["kind"] in keep]
    keys = ("status", "plan_cursor:1", "research_scheduler:1", "research_pending:1",
            "active_unavailable:1", "operator_stop:1")
    metadata = {key: norm(value) for key in keys if (value := db.get(key)) is not None}
    timing = {stage: len(values) for stage, values in db.get("timing_samples", {}).items()}
    return {"events": events, "metadata": metadata, "timing": timing}


def run_scenario(name, root, patch):
    kind, spec = SCENARIOS[name]
    run = Run(spec, root / "campaign")
    run.root.mkdir(parents=True)
    config = configure(spec)
    db = Recorder(run)
    controller = Controller(run, db, config)
    Registry.set(db, "config", config)
    Registry.set(db, "current_epoch", 1)
    with db.connection:
        db.connection.execute(
            "INSERT INTO epochs(id,base_commit,protocol_id,created) VALUES(1,'base','p',1)")
    Registry.set(db, "forest_plan:1", {"children": [{"role": role, "objective": "o" + role}
                                                    for role in spec.get("plan", config["roles"])]})
    for key, value in spec.get("metadata", {}).items():
        Registry.set(db, key, value)
    for role in spec.get("trials", []):
        mission = controller.mission(role)
        slot = Registry.reserve(db, "search", "role:" + role)
        Registry.settle_tokens(db, slot, 0)
        controller.insert(mission, slot, "completed", {"status": "valid", "correct": True,
                                                       "mean_seconds": 1.5, "score": 0.7,
                                                       "commit": "c0"})
    if spec.get("stop_file"):
        stop_file(controller)
    for function in LIFECYCLE:
        patch(active_lifecycle, function, spy(run, function, getattr(active_lifecycle, function)))
    if "controls" in spec:
        fakes = Controls(run, spec["controls"])
        for function in CONTROLS:
            patch(active_control, function, getattr(fakes, function))
        if spec["controls"].get("fake_due", True):
            patch(active_scheduler, "due", fakes.due)
            patch(active_scheduler, "mother_due", fakes.mother_due)
    scheduler = forest_scheduler if kind == "forest" else active_scheduler
    try:
        result = scheduler.run_research(controller, {"id": 1, "base_commit": "base"},
                                        {"id": "baseline-e1"}, max_rounds=spec.get("max_rounds"))
        outcome = ["returned", result]
    except Exception as exc:
        outcome = ["raised", type(exc).__name__, str(exc)]
    try:
        return {"outcome": outcome, "trace": run.trace, "generated": run.generated,
                "exchanged": run.exchanged, "final": final(run, db)}
    finally:
        db.close()


GM1 = {"role": "Gm1", "kind": "intermediate_integration", "objective": "merge",
       "control_decision_id": "d-gm1", "source_ids": ["T1-1", "T2-1"], "base_source_id": "T1-1"}
T3 = {"role": "T3", "kind": "refinement", "objective": "refine", "control_decision_id": "d-t3",
      "cost_role": "T1", "base_source_id": "T1-1", "refinement_trials": 2}
STOP = {"operator_stop:1": {"policy": "drain_then_confirm"}}
STEERING = {"mode": "steering", "controls": {}}
GUARDED = {"mode": "steering", "guards": True, "controls": {"fake_due": False}}
BOTH = {
    "drain_two_rounds": {},
    "checkpoint_2": {"max_rounds": 2, "script": {"default": "ok"}},
    "checkpoint_0": {"max_rounds": 0},
    "deadline_expiry": {"hooks": {1: [("deadline",)]}},
    "setup_fatal": {"script": {"T1#2": "setup"}},
    "setup_breaker_open": {"script": {"T1#2": "setup", "infra": None}},
    "setup_pending_row": {"script": {"T1#2": "setup_pending", "infra": None}},
    # T1-2 is settled without a ticket while T2-1 and T3-1 still wait for theirs.
    "setup_pending_three_trees": {"roles": ["T1", "T2", "T3"],
                                  "script": {"T1#2": "setup_pending", "infra": None}},
    "setup_value_error": {"script": {"T2#2": "value", "T1#3": "oserror", "infra": None}},
    "exhausted_one": {"script": {"T1#2": "exhausted", "T2#3": "ok"}},
    "empty_context": {"script": {"T1#2": "empty"}},
    "budget_new_mission": {"script": {"T2#2": "budget", "T2#3": "ok"}},
    "fatal_completion": {"script": {"fatal:T1-1": "infrastructure_error"}},
    "generation_raises": {"script": {"raise:T2-1": True, "exception_fatal": None}},
    "generation_raises_fatal": {"script": {"raise:T1-1": True}},
    "stop_before_start": {"metadata": STOP},
    "stop_mid_run": {"hooks": {1: [("stop",)]}},
    "stop_file_mid_run": {"app": True, "hooks": {2: [("stop_file",)]}},
    "stop_file_resume": {"app": True, "stop_file": True, "trials": ["T1", "T2"]},
    "stop_file_foreign": {"app": True, "hooks": {1: [("stop_file", "other")]},
                          "trials": ["T1", "T2"], "script": {"T1#1": "ok", "T2#1": "exhausted"}},
    # A fatal result is checked before the operator: this stop request is never accepted.
    "stop_file_after_fatal": {"app": True, "hooks": {1: [("stop_file",)]},
                              "script": {"fatal:T1-1": "infrastructure_error"}},
    "interrupted_wave": {"metadata": {"forest_wave:1:0": {"roles": ["T1", "T2"], "slots": {}}}},
    "wave_setup_failure": {"script": {"T2#1": "setup"}},
    "wave_empty_context": {"script": {"T1#1": "empty"}},
    "wave_reserve_closed": {"script": {"wave": BudgetExhausted}},
    "wave_reserve_refused": {"script": {"wave": ForestError}},
    "resume_existing": {"max_rounds": 1, "script": {"default": "ok"}, "trials": ["T1", "T1", "T2"]},
    "three_roles": {"roles": ["T1", "T2", "T3"],
                    "script": {"T1#2": "budget", "T1#3": "ok", "T3#2": "budget"}},
    "zero_roles": {"roles": []},
    # Final status precedence: an operator stop, then the checkpoint, then exhausted trees.
    "stop_at_checkpoint": {"max_rounds": 1, "script": {"default": "ok"},
                           "hooks": {2: [("stop",)]}},
    "stop_file_at_checkpoint": {"app": True, "max_rounds": 1, "script": {"default": "ok"},
                                "hooks": {2: [("stop_file",)]}},
    "exhausted_at_checkpoint": {"max_rounds": 2,
                                "script": {"T1#2": "exhausted", "T2#2": "exhausted"}},
}
ACTIVE = {
    "mother_broken": {"hooks": {1: [("broken",)]}},
    "closed": {"hooks": {1: [("closed",)]}},
    "closed_with_new_child": {"hooks": {1: [("child", T3), ("closed",)]}},
    "suspended": {"hooks": {1: [("suspend", "T2")]}, "script": {"T1#3": "ok"}},
    "dynamic_children": {"hooks": {1: [("child", GM1), ("child", T3)]}, "script": {"T1#3": "ok"}},
    "dynamic_checkpoint": {"max_rounds": 1, "script": {"default": "ok"},
                           "hooks": {1: [("child", GM1), ("child", T3)]}},
    "controls_mother": {**STEERING, "script": {"T1#3": "ok"}},
    "controls_two_reads_two_workers": {**STEERING, "control_workers": 2, "controls": {"reads": 2},
                                       "script": {"T1#3": "ok", "T2#3": "ok"}},
    "controls_recovered_then_stop": {
        **STEERING, "hooks": {1: [("stop",)]}, "trials": ["T1", "T2"],
        "controls": {"recovered": [("analyst", "T1"), ("analyst", "T2"), ("mother", None)]}},
    "controls_denied_then_stop": {
        **STEERING, "hooks": {3: [("stop",)]}, "script": {"default": "ok"},
        "controls": {"deny": ["job1-analyst-T1#1", "job3-analyst-T2#1"]}},
    "controls_checkpoint": {**STEERING, "max_rounds": 1, "controls": {"reads": 2},
                            "script": {"default": "ok"}},
    "controls_deadline": {**STEERING, "hooks": {2: [("deadline",)]}, "script": {"default": "ok"}},
    "controls_mother_closes": {**STEERING, "controls": {"mother_closes": True},
                               "script": {"default": "ok"}},
    "guarded_idle_review": GUARDED,
    "guarded_idle_recovery": {**GUARDED, "hooks": {2: [("suspend", "T1", "T2")]},
                              "script": {"T1#3": "ok", "T2#3": "ok"}},
    "guarded_control_stall": {**GUARDED, "hooks": {2: [("suspend", "T1", "T2")]},
                              "script": {"T1#1": "ok", "T2#1": "ok", "default": "budget"}},
    "guarded_closed": {**GUARDED, "hooks": {2: [("closed",)]}},
    "guarded_deadline": {**GUARDED, "hooks": {1: [("deadline",)]}},
    # Final status precedence: stop, closure, checkpoint, guarded review; a closure names
    # the stop reason last.
    "closed_with_stop": {"hooks": {1: [("closed",), ("stop",)]}},
    "closed_at_checkpoint": {"max_rounds": 1, "script": {"default": "ok"},
                             "hooks": {2: [("closed",)]}},
    # Closure and checkpoint skip every earlier stop check: the final status accepts the request.
    "closed_stop_file_at_checkpoint": {"app": True, "max_rounds": 1, "script": {"default": "ok"},
                                       "hooks": {2: [("closed",), ("stop_file",)]}},
    "guarded_checkpoint": {**GUARDED, "max_rounds": 1, "script": {"default": "ok"}},
}
SCENARIOS = {**{"forest_" + k: ("forest", v) for k, v in BOTH.items()},
             **{"active_" + k: ("active", v) for k, v in {**BOTH, **ACTIVE}.items()}}


def dumps(traces):
    def field(name, value):
        if name == "trace" and value:
            lines = ",\n".join("   " + json.dumps(item, sort_keys=True) for item in value)
            return f"  {json.dumps(name)}: [\n{lines}\n  ]"
        return f"  {json.dumps(name)}: {json.dumps(value, sort_keys=True)}"
    blocks = [f" {json.dumps(name)}: {{\n"
              + ",\n".join(field(k, v) for k, v in sorted(item.items())) + "\n }"
              for name, item in sorted(traces.items())]
    return "{\n" + ",\n".join(blocks) + "\n}\n"


def lines(item):
    return dumps({"scenario": json.loads(json.dumps(item))}).splitlines()


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_scheduler_trace_matches_recorded_behaviour(name, tmp_path, monkeypatch):
    expected = json.loads(FIXTURE.read_text(encoding="utf-8")).get(name)
    assert expected is not None, ("Record new scenarios with: "
                                  "python tests/test_scheduler_trace.py --write")
    actual = json.loads(json.dumps(run_scenario(name, tmp_path, monkeypatch.setattr)))
    if actual != expected:
        diff = "\n".join(difflib.unified_diff(lines(expected), lines(actual), "recorded", "current",
                                              lineterm=""))
        pytest.fail(f"{name} changed scheduler-owned behaviour:\n{diff}")


def write():
    traces = {}
    for name in sorted(SCENARIOS):
        with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
            traces[name] = run_scenario(name, Path(directory), patch.setattr)
    FIXTURE.write_bytes(dumps(json.loads(json.dumps(traces))).encode("utf-8"))
    print(f"{len(traces)} scenarios written to {FIXTURE}")


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python tests/test_scheduler_trace.py --write")
    write()
