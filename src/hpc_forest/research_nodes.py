"""Steps shared by both research schedulers: one node, the initial wave, a setup failure.

generate_node is the only function here that runs on a worker thread, and it never uses
controller.db. The backend it calls opens its own short-lived registry connections on that
thread: the Codex mailbox's persistent-Mother check, investigation grants, and the node
harness's duplicate-cache and memory reads. Opening a writable Registry briefly takes the
write lock.
"""
from __future__ import annotations

import json
import time

from .backends import Generated
from .core import ForestError, Mission
from .operator_control import stop_requested


def generate_node(controller, mission, context):
    started = time.time()
    try:
        generated = controller.backend.generate(mission, context, controller.config,
                                                controller.root)
    except Exception as exc:
        generated = exc
    return generated, started, time.time()


def node_entry(future, role, mission_id, started):
    """One research_pending entry; completion timestamps come from the worker, not SQLite."""
    entry = {"role": role, "mission_id": mission_id, "started_at": started, "phase": "generation"}
    if future.done():
        _, _, finished = future.result()
        entry.update(phase="evaluation", generation_finished_at=finished)
    return entry


def release(db, slot):
    if slot:
        db.settle_tokens(slot, 0)


def setup_failed(controller, role, slot, exc, baseline):
    """Settle an admitted trial whose setup failed, else count an infrastructure failure.

    Returns the fatal status, if any, and whether a trial was settled.
    """
    db = controller.db
    row = slot and db.one("SELECT mission FROM trials WHERE slot_id=? AND state='pending'", (slot,))
    if row:
        abandoned = Mission(**json.loads(row["mission"]))
        failure = controller._complete_generation(abandoned, slot,
            Generated(0, {"llm_calls": 0, "generation_not_started": "setup_failure"},
                      error=str(exc), infrastructure_error=True), baseline)
    else:
        release(db, slot)
        failure = controller.infrastructure_failure()
    db.event("research_setup_failed", {"role": role, "reason": str(exc)})
    return failure, bool(row)


def wave_due(controller, counts, max_rounds):
    """No node yet and a round is allowed; an operator stop is only consulted last."""
    return (not any(counts.values()) and (max_rounds is None or max_rounds > 0)
            and not stop_requested(controller))


def wave_interrupted(db, epoch_id):
    """The first wave was admitted but never dispatched: its model calls cannot be replayed."""
    return (bool(db.get(f"forest_wave:{epoch_id}:0"))
            and not db.get(f"research_initial_dispatch:{epoch_id}"))


def prepare_wave(controller, epoch, roles, missing_context):
    """Admit all N trees together and prepare every context before any generation.

    A wave admission failure propagates untouched. A setup failure, or `missing_context`
    raised for a tree without context, abandons the whole wave: no partial forest is
    dispatched.
    """
    db = controller.db
    slots = db.reserve_research_wave(roles, 0)
    batch = []
    try:
        # Prepare the complete initial forest before invoking any generation.
        for role in roles:
            mission, context, slot = controller._new_mission(role, epoch, slots[role])
            if not context:
                raise missing_context
            batch.append((mission, context, slot))
    except (ForestError, OSError, ValueError):
        controller.search.recover_pending()
        for slot in slots.values():
            release(db, slot)
        raise
    return batch


def claim_wave(db, epoch_id, batch):
    db.set(f"research_initial_dispatch:{epoch_id}", {
        "claimed_at": time.time(), "mission_ids": [mission.id for mission, _, _ in batch]})
