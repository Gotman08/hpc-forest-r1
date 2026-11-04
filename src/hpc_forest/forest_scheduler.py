"""Independent ask/generate/measure/tell loops for Mother's research trees.

Only generation runs on worker threads. The controller owns every registry and
TreeQuest update, and admits at most one unfinished trial per research tree.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue

from hpc_forest.search.binary import SearchExhausted

from .adaptive_budget import admit, record_timing
from .core import BudgetExhausted, ForestError
from .forest import research_roles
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


class IndependentRun:
    """One epoch of N independent trees; only the main thread touches it."""

    def __init__(self, controller, epoch, baseline, max_rounds):
        self.controller, self.db, self.epoch = controller, controller.db, epoch
        self.epoch_id, self.baseline = epoch["id"], baseline
        self.roles = research_roles(self.db, self.epoch_id)
        query = "SELECT count(*) AS n FROM trials WHERE epoch=? AND role=?"
        self.counts = {role: self.db.one(query, (self.epoch_id, role))["n"] for role in self.roles}
        self.limits = ({role: self.counts[role] + max_rounds for role in self.roles}
                       if max_rounds is not None else {})
        self.completed, self.pending, self.exhausted = SimpleQueue(), {}, set()
        self.fatal = self.first_started = None
        self.first_remaining = set()
        self.runtime = {"policy": "independent-v1", "parallelism": len(self.roles),
                        "one_pending_trial_per_tree": True, "status": "running"}

    def start(self):
        if wave_interrupted(self.db, self.epoch_id):
            raise ForestError("An interrupted initial research wave cannot replay "
                              "its model invocations")
        self.db.set(f"research_scheduler:{self.epoch_id}", self.runtime)

    def publish(self):
        # Completion timestamps are supplied by workers, without accessing SQLite.
        self.db.set(f"research_pending:{self.epoch_id}", [
            node_entry(future, mission.role, mission.id, started)
            for future, (mission, _, started) in self.pending.items()])

    def in_flight(self, role):
        return any(m.role == role for m, _, _ in self.pending.values())

    def eligible(self, role):
        return (role not in self.exhausted and not self.in_flight(role)
                and (not self.limits or self.counts[role] < self.limits[role]))

    def submit(self, pool, mission, context, slot):
        started = time.time()
        future = pool.submit(generate_node, self.controller, mission, context)
        self.pending[future] = (mission, slot, started)
        self.counts[mission.role] += 1
        future.add_done_callback(self.completed.put)
        self.db.event("research_node_submitted", {"experiment_id": mission.id, "role": mission.role,
                      "ordinal": mission.ordinal, "submitted_at": started})
        self.publish()

    def start_wave(self, pool):
        batch = prepare_wave(self.controller, self.epoch, self.roles,
                             ForestError("Initial research tree has no generation context"))
        self.first_started, self.first_remaining = time.monotonic(), set(self.roles)
        claim_wave(self.db, self.epoch_id, batch)
        for mission, context, slot in batch:
            self.submit(pool, mission, context, slot)

    def refill(self, pool, preferred=None):
        if stop_requested(self.controller):
            return
        ordered = ([preferred] if preferred else []) + [r for r in self.roles if r != preferred]
        for role in ordered:
            if not self.eligible(role):
                continue
            self.publish()
            if not self.admit_role(pool, role):
                return  # Drain the other admitted models rather than cancelling their trials.

    def admit_role(self, pool, role):
        """Admit one node of an idle tree; False when a setup failure ends this refill."""
        slot = None
        try:
            admit(self.db, [role])
            slot = self.db.reserve("search", "role:" + role)
            mission, context, slot = self.controller._new_mission(role, self.epoch, slot)
        except SearchExhausted as exc:
            release(self.db, slot)
            self.exhausted.add(role)
            self.db.event("tree_exhausted", {"role": role, "reason": str(exc)})
            return True
        except BudgetExhausted:
            release(self.db, slot)
            return True  # A shorter idle tree can still fit; retry after another result.
        except (ForestError, OSError, ValueError) as exc:
            failure, settled = setup_failed(self.controller, role, slot, exc, self.baseline)
            if settled:
                self.counts[role] += 1
            # Protocol 2 stops only once its breaker trips; this tree waits for another result.
            self.fatal = self.fatal or failure
            return False
        if not context:
            self.counts[role] += 1
            self.exhausted.add(role)
            return True
        self.submit(pool, mission, context, slot)
        return True

    def settle(self, pool, future):
        mission, slot, _ = self.pending[future]
        generated, started, finished = future.result()
        record_timing(self.db, "generation:" + mission.role, finished - started)
        # All other completed generations are visible to the queue forecast.
        self.publish()
        node_fatal = self.controller._complete_generation(mission, slot, generated, self.baseline)
        self.pending.pop(future)
        self.publish()
        self.db.event("research_node_settled", {"experiment_id": mission.id, "role": mission.role,
                      "ordinal": mission.ordinal, "settled_at": time.time()})
        self.db.set(f"plan_cursor:{self.epoch_id}",
                    min(self.counts[r] - int(self.in_flight(r)) for r in self.roles))
        self.time_first_wave(mission.role)
        self.controller._notify_progress()
        self.fatal = self.fatal or node_fatal
        if not self.fatal:
            self.refill(pool, mission.role)

    def time_first_wave(self, role):
        if role in self.first_remaining:
            self.first_remaining.remove(role)
            if not self.first_remaining:
                # Kept as an observation of the initial cohort, never as a barrier.
                record_timing(self.db, f"research_wave:{len(self.roles)}",
                              time.monotonic() - self.first_started)

    def final_status(self):
        if self.fatal:
            return self.fatal
        if stop_requested(self.controller):
            self.runtime["stop_reason"] = "operator_stop"
            return "search_complete"
        if self.limits and all(self.counts[r] >= self.limits[r] or r in self.exhausted
                               for r in self.roles):
            return "checkpointed"
        if len(self.exhausted) == len(self.roles):
            return "search_complete"
        self.db.event("budget_stop",
                      {"reason": "No independent research node fits before finalization"})
        return "budget_exhausted"

    def finish(self):
        status = self.final_status()
        self.runtime.update(status=status, settled_nodes_by_tree=self.counts)
        self.db.set(f"research_scheduler:{self.epoch_id}", self.runtime)
        self.db.set("status", status)


def run_research(controller, epoch, baseline, max_rounds=None):
    """Start all N trees together, then refill each as soon as its score is known.

    max_rounds is the existing explicit checkpoint boundary, never a campaign
    quota. A normal run has no per-tree node, depth, cycle or token limit.
    """
    run = IndependentRun(controller, epoch, baseline, max_rounds)
    run.start()
    try:
        with ThreadPoolExecutor(max_workers=len(run.roles),
                                thread_name_prefix="forest-tree") as pool:
            if wave_due(controller, run.counts, max_rounds):
                run.start_wave(pool)
            else:
                run.refill(pool)
            while run.pending:
                run.settle(pool, run.completed.get())
        run.finish()
    finally:
        # ThreadPoolExecutor has drained every admitted generation before assembly.
        run.db.set(f"research_pending:{run.epoch_id}", [])
