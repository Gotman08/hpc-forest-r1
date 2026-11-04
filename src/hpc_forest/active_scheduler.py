"""Live evidence/decision loop with independent research trees and explicit capacity."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import SimpleQueue

from hpc_forest.search.binary import SearchExhausted

from . import active_control as controls
from . import active_lifecycle as lifecycle
from .active_contract import enabled, settings
from .active_snapshot import watermark
from .active_state import children, state
from .adaptive_budget import admit, record_timing
from .core import BudgetExhausted, ForestError, InfrastructureError
from .operator_control import stop_requested
from .research_nodes import (
    claim_wave,
    generate_node,
    node_entry,
    prepare_wave,
    release,
    setup_failed,
    wave_due,
    wave_interrupted,
)


def due(db, epoch, role, cfg):
    if lifecycle.analysis_needed(db, epoch, role):
        return "progress_or_closure_review"
    previous = state(db, epoch)["analysts"].get(role, {}).get("watermark", [])
    done = watermark(db, epoch, role)
    fresh = set(done) - set(previous)
    if len(fresh) >= cfg["analysis_every"]:
        return "completed_trials"
    if not fresh:
        return None
    results = [(row["id"], json.loads(row["result"] or "{}")) for row in db.rows(
        "SELECT id,result FROM trials WHERE epoch=? AND role=? AND state<>'pending'", (epoch, role))]
    old = [v["mean_seconds"] for identity, v in results if identity not in fresh
           and v.get("correct") is True and v.get("mean_seconds")]
    base = db.one("SELECT payload FROM evaluations WHERE experiment_id=? AND phase='search'", (f"baseline-e{epoch}",))
    if base:
        old.append(json.loads(base["payload"])["mean_seconds"])
    if old and any(v.get("correct") is True and v.get("mean_seconds")
                   and v["mean_seconds"] < min(old) * (1 - cfg["surprise_gain"])
                   for identity, v in results if identity in fresh):
        return "measured_gain_surprise"
    # A newly observed failure category is informative after the first report.
    statuses = {v.get("status") for identity, v in results if identity not in fresh}
    if previous and any(v.get("correct") is not True and v.get("status") not in statuses
                        for identity, v in results if identity in fresh):
        return "new_failure_category"
    return None


def analyst_order(db, epoch):
    """Serve never-observed/least-recently observed trees before a new report."""
    current = state(db, epoch)
    positions = {identity: index for index, identity in enumerate(current["jobs"])}
    return sorted(children(db, epoch), key=lambda child: (
        not lifecycle.analysis_needed(db, epoch, child["role"]),
        positions.get(current["analysts"].get(child["role"], {}).get("last_job"), -1)))


def mother_due(db, epoch, cfg):
    """Batch ordinary reports; never delay a drained closure or idle recovery."""
    current = state(db, epoch)
    reviewed = set(current.get("mother_evidence_ids", []))
    if any(p.get("remaining", 0) and p["source_id"] not in reviewed
           for p in current.get("lifecycle", {}).get("protections", {}).values()):
        return True
    if current["mother_watermark"] == controls.report_watermark(current):
        return False
    if current.get("lifecycle", {}).get("closing"):
        return True
    seen = current.get("mother_reports", {})
    fresh = [role for role, item in current["analysts"].items()
             if item.get("report_id") and item["report_id"] != seen.get(role)]
    if not fresh:
        return False
    unavailable = db.get(f"active_unavailable:{epoch}", {})
    available = [c for c in children(db, epoch) if c.get("kind") != "intermediate_integration"
                 and c["role"] not in current["suspended"] and c["role"] not in unavailable]
    batch_size = min(cfg.get("mother_every_reports", 2), max(1, len(available)))
    new_trials = set(watermark(db, epoch)) - set(current.get("mother_evidence_ids", []))
    return len(fresh) >= batch_size or len(new_trials) >= cfg["analysis_every"]


def pending_entry(future, item):
    if item["kind"] == "research":
        entry = node_entry(future, item["role"], item["mission"].id, item["started"])
    else:
        entry = {"role": item["role"], "started_at": item["started"], "phase": "generation",
                 "job_id": item["job"]["id"]}
    return {**entry, "kind": item["kind"]}


class ActiveRun:
    """One epoch of independent trees plus analyst/Mother calls; only the main thread touches it."""

    def __init__(self, controller, epoch, baseline, max_rounds):
        self.controller, self.db, self.epoch = controller, controller.db, epoch
        self.epoch_id, self.baseline, self.max_rounds = epoch["id"], baseline, max_rounds
        self.cfg = settings(controller.config)
        self.initial_children = self.db.get(f"forest_plan:{self.epoch_id}")["children"]
        self.width = len(self.initial_children)
        self.completed, self.pending, self.exhausted = SimpleQueue(), {}, set()
        self.counts, self.limits, self.waiting = {}, {}, []
        self.fatal = None
        workers = self.cfg["control_workers"]
        self.runtime = {"policy": "active-independent-v1", "mode": self.cfg["mode"],
                        "research_workers": self.width, "control_workers": workers,
                        "parallelism": self.width + workers, "one_pending_trial_per_tree": True,
                        "status": "running"}

    def capped(self, role):
        return role in self.limits and self.counts[role] >= self.limits[role]

    def at_checkpoint(self):
        return self.max_rounds is not None and all(
            r in self.exhausted or self.capped(r) for r in self.counts if not r.startswith("Gm"))

    def open_roles(self):
        return [r for r in self.counts if not r.startswith("Gm")
                and r not in self.exhausted and not self.capped(r)]

    def start(self):
        self.waiting = controls.recover(self.controller, self.epoch_id)
        self.refresh()
        self.publish()
        self.db.set(f"research_scheduler:{self.epoch_id}", self.runtime)
        lifecycle.initialize(self.db, self.epoch_id)
        for identity in watermark(self.db, self.epoch_id):
            lifecycle.observe(self.db, self.epoch_id, identity)

    def refresh(self):
        for index, child in enumerate(children(self.db, self.epoch_id)):
            if child["role"] not in self.counts:
                self.add_tree(index, child)

    def add_tree(self, index, child):
        role = child["role"]
        seed_source = child.get("base_source_id") if child.get("kind") == "refinement" else None
        self.controller.search.initialize(
            self.epoch_id, role, self.controller.config["seed"] + self.epoch_id * 101 + index,
            root_source_id=seed_source)
        self.counts[role] = len(watermark(self.db, self.epoch_id, role))
        if child.get("kind") == "intermediate_integration":
            # One requested combination is one independently evaluated program.
            self.limits[role] = 1
        elif child.get("kind") == "refinement":
            self.limits[role] = child["refinement_trials"]
        elif self.max_rounds is not None:
            self.limits[role] = self.counts[role] + self.max_rounds

    def publish(self):
        self.db.set(f"active_unavailable:{self.epoch_id}", {
            role: "exhausted" if role in self.exhausted else "checkpoint_limit"
            for role in self.counts if role in self.exhausted or self.capped(role)})
        self.db.set(f"research_pending:{self.epoch_id}",
                    [pending_entry(future, item) for future, item in self.pending.items()])

    def submit(self, pool, mission, context, slot):
        future = pool.submit(generate_node, self.controller, mission, context)
        self.pending[future] = {"kind": "research", "role": mission.role, "mission": mission,
                                "slot": slot, "started": time.time()}
        self.counts[mission.role] += 1
        future.add_done_callback(self.completed.put)
        self.db.event("research_node_submitted", {"experiment_id": mission.id, "role": mission.role,
            "ordinal": mission.ordinal, "control_decision_id": mission.control_decision_id})
        self.publish()

    def start_wave(self, pool):
        if wave_interrupted(self.db, self.epoch_id):
            raise InfrastructureError("Interrupted initial wave cannot replay model calls")
        roles = [c["role"] for c in self.initial_children]
        batch = prepare_wave(self.controller, self.epoch, roles,
                             InfrastructureError("Initial tree has no context"))
        claim_wave(self.db, self.epoch_id, batch)
        for mission, context, slot in batch:
            self.submit(pool, mission, context, slot)

    def dispatch_controls(self, pool):
        current = state(self.db, self.epoch_id)
        if self.controls_closed(current):
            for job in self.waiting:
                controls.stop_unadmitted(self.controller, job)
            self.waiting = []
            return
        active = [item["job"] for item in self.pending.values() if item["kind"] == "control"]
        capacity = self.cfg["control_workers"] - len(active)
        busy = [*active, *self.waiting]  # Taken before Mother is queued.
        if self.mother_wanted(current, busy):
            self.queue_mother()
        self.queue_analysts(busy, capacity)
        self.start_calls(pool, capacity)

    def controls_closed(self, current):
        return (current["closed"] or self.db.get(f"active_mother_broken:{self.epoch_id}")
                or self.fatal or self.at_checkpoint() or stop_requested(self.controller))

    def mother_wanted(self, current, busy):
        return (enabled(self.controller.config, "steering")
                and not any(j["kind"] == "mother" for j in busy)
                and (any(a.get("report_id") for a in current["analysts"].values())
                     or current.get("lifecycle", {}).get("closing"))
                and lifecycle.ready_for_mother(self.db, self.epoch_id)
                and mother_due(self.db, self.epoch_id, self.cfg))

    def queue_mother(self):
        try:
            admit(self.db, ["@mother"])
            self.waiting.insert(0, controls.create(self.controller, self.epoch_id, "mother"))
        except BudgetExhausted:
            pass

    def queue_analysts(self, busy, capacity):
        for child in analyst_order(self.db, self.epoch_id):
            role = child["role"]
            if (child.get("kind") == "intermediate_integration"
                    or any(j["role"] == role for j in [*busy, *self.waiting])):
                continue
            reason = due(self.db, self.epoch_id, role, self.cfg)
            if reason and len(self.waiting) < capacity:
                self.queue_analyst(role, reason)

    def queue_analyst(self, role, reason):
        try:
            admit(self.db, ["@analyst:" + role])
            job = controls.create(self.controller, self.epoch_id, "analyst", role)
            job["trigger"] = reason
            controls.save(self.controller, job)
            self.waiting.append(job)
        except BudgetExhausted:
            pass

    def start_calls(self, pool, capacity):
        while self.waiting and capacity > 0:
            job = self.waiting.pop(0)
            dispatch = controls.admit_call(self.controller, job)
            if dispatch is None:
                continue
            request, sha, directory = dispatch
            self.submit_call(pool, job, request, sha, directory)
            capacity -= 1

    def submit_call(self, pool, job, request, sha, directory):
        channel = Path(self.controller.config["codex"]["mailbox_dir"])
        future = pool.submit(controls.exchange, channel, request, sha, directory)
        self.pending[future] = {"kind": "control", "role": job["budget_role"], "job": job,
                                "started": job["calls"][-1]["started_at"]}
        future.add_done_callback(self.completed.put)
        self.publish()

    def refill(self, pool):
        self.refresh()
        current = state(self.db, self.epoch_id)
        if self.admissions_closed(current):
            return
        running = {item["role"] for item in self.pending.values() if item["kind"] == "research"}
        # Newly created experiments receive a fair admission; established trees
        # retain independent AB-MCTS state rather than a shared node selector.
        for role in sorted(self.counts, key=lambda r: (self.counts[r], list(self.counts).index(r))):
            if len(running) >= self.width:
                break
            if self.admissible(role, running, current) and not self.admit_role(pool, role, running):
                return

    def admissions_closed(self, current):
        if (current["closed"] or self.fatal or self.db.get(f"active_mother_broken:{self.epoch_id}")
                or stop_requested(self.controller)):
            return True
        # Finish admitted work before reviewing closure.
        return lifecycle.guarded(self.db) and current.get("lifecycle", {}).get("closing")

    def admissible(self, role, running, current):
        if (role in running or role in self.exhausted or role in current["suspended"]
                or self.capped(role)):
            return False
        if any(c.get("kind") == "refinement" and c.get("cost_role") == role
               and c["role"] not in self.exhausted and c["role"] not in current["suspended"]
               and self.counts.get(c["role"], 0) < self.limits.get(c["role"], 0)
               for c in children(self.db, self.epoch_id)):
            return False  # Spend this family's follow-up on its explicitly selected lineage.
        # If no analyst fits, keep the final reserve; idle review records why.
        return not lifecycle.waiting_for_analysis(self.db, self.epoch_id, role)

    def admit_role(self, pool, role, running):
        """Admit one node of an idle tree; False when a setup failure ends this refill."""
        slot = None
        try:
            admit(self.db, [role])
            slot = self.db.reserve("search", "role:" + role)
            mission, context, slot = self.controller._new_mission(role, self.epoch, slot)
        except SearchExhausted:
            release(self.db, slot)
            self.exhausted.add(role)
            self.publish()
            return True
        except BudgetExhausted:
            release(self.db, slot)
            return True
        except (ForestError, OSError, ValueError) as exc:
            failure, _ = setup_failed(self.controller, role, slot, exc, self.baseline)
            # Protocol 2 stops only once its breaker trips; this tree waits for another result.
            self.fatal = self.fatal or failure
            return False
        if not context:
            self.counts[role] += 1
            self.exhausted.add(role)
            return True
        lifecycle.admitted(self.db, self.epoch_id, role, mission.id)
        self.submit(pool, mission, context, slot)
        running.add(role)
        return True

    def settle(self, pool, future):
        item = self.pending[future]
        if item["kind"] == "control":
            self.settle_call(item, future)
        else:
            self.settle_node(item, future)
        self.pending.pop(future)
        self.publish()
        self.controller._notify_progress()
        self.dispatch_controls(pool)
        self.refill(pool)

    def settle_call(self, item, future):
        response, finished = future.result()
        controls.finish_call(self.controller, item["job"], response, finished)
        if item["job"]["status"] == "ready":
            self.waiting.append(item["job"])

    def settle_node(self, item, future):
        generated, started, finished = future.result()
        record_timing(self.db, "generation:" + item["role"], finished - started)
        self.publish()
        node_fatal = self.controller._complete_generation(item["mission"], item["slot"], generated,
                                                          self.baseline)
        self.fatal = self.fatal or node_fatal
        self.db.event("research_node_settled", {"experiment_id": item["mission"].id,
            "role": item["role"], "settled_at": time.time()})
        lifecycle.observe(self.db, self.epoch_id, item["mission"].id)

    def revive(self, pool):
        """With nothing in flight, try one idle review, then one idle recovery."""
        checkpoint = self.at_checkpoint()
        if (not self.fatal and not checkpoint and not stop_requested(self.controller)
                and lifecycle.idle_review(self.db, self.epoch_id)):
            self.dispatch_controls(pool)
            self.refill(pool)
        if (not self.pending and not self.fatal and not checkpoint
                and not stop_requested(self.controller)
                and lifecycle.resume_after_idle_review(self.db, self.epoch_id, self.open_roles())):
            self.refill(pool)
        return bool(self.pending)

    def final_status(self, current, research):
        if self.fatal:
            return self.fatal
        if stop_requested(self.controller):
            self.runtime["stop_reason"] = "operator_stop"
            return "search_complete"
        if current["closed"]:
            return "search_complete"
        if self.max_rounds is not None and all(
                self.counts[r] >= self.limits[r] or r in self.exhausted for r in research):
            return "checkpointed"
        if lifecycle.guarded(self.db):
            return self.guarded_stop(research)
        return "budget_exhausted"

    def guarded_stop(self, research):
        """Without a reviewed closure, stop only once no research tree can be admitted."""
        from .independent_budget import forecast_independent

        if all(r in self.exhausted for r in research):
            self.runtime["stop_reason"] = "all_trees_exhausted"
            return "search_complete"
        if any(forecast_independent(self.db, [r])["can_admit"]
               for r in research if r not in self.exhausted):
            self.runtime.update(status="infrastructure_error",
                                stop_reason="unresolved_control_stall")
            self.db.set(f"research_scheduler:{self.epoch_id}", self.runtime)
            self.db.set("status", "infrastructure_error")
            raise InfrastructureError("Active control stalled with admissible research; "
                                      "no reviewed closure may be inferred")
        self.runtime["stop_reason"] = "final_reserve_or_deadline"
        return "budget_exhausted"

    def finish(self):
        if self.db.get(f"active_mother_broken:{self.epoch_id}"):
            self.db.set("status", "infrastructure_error")
            raise InfrastructureError("Mother steering lost its native receipt; "
                                      "cannot replace or replay her conversation")
        current = state(self.db, self.epoch_id)
        research = [c["role"] for c in children(self.db, self.epoch_id)
                    if c.get("kind") != "intermediate_integration"]
        status = self.final_status(current, research)
        if current["closed"]:
            self.runtime["stop_reason"] = ("reviewed_closure" if lifecycle.guarded(self.db)
                                           else "mother_closure")
        self.runtime.update(status=status, settled_nodes_by_tree=self.counts)
        self.db.set(f"research_scheduler:{self.epoch_id}", self.runtime)
        self.db.set("status", status)


def run_research(controller, epoch, baseline, max_rounds=None):
    run = ActiveRun(controller, epoch, baseline, max_rounds)
    run.start()
    try:
        with ThreadPoolExecutor(max_workers=run.width + run.cfg["control_workers"],
                                thread_name_prefix="forest-active") as pool:
            if wave_due(controller, run.counts, max_rounds):
                run.start_wave(pool)
            else:
                run.dispatch_controls(pool)
                run.refill(pool)
            while run.pending or run.revive(pool):
                run.settle(pool, run.completed.get())
        run.finish()
    finally:
        run.db.set(f"research_pending:{run.epoch_id}", [])
