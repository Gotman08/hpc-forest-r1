"""Mother's bounded retrieval and selection turns of the memory-guided assembly loop."""
from __future__ import annotations

import math
import time

from hpc_forest.memory import context as memory_context
from hpc_forest.memory.consultations import Consultations
from hpc_forest.memory.contract import POLICY, empty_read, settings
from hpc_forest.memory.retrieval import MemoryReader, card, evidence_ids

from . import independent_budget, mother
from .adaptive_budget import record_timing
from .core import CandidateRejected, InfrastructureError, Mission, atomic_json, baseline_experiment
from .integration_contract import limits as limits
from .integration_contract import selection_messages as selection_messages
from .integration_contract import validate_decision
from .support.budgets import FINISH_STARTED


def _original(epoch, baseline):
    """The reference program as an assembly source; its measured outcome fields come last."""
    return {"id": baseline_experiment(epoch["id"]), "role": "baseline",
            "commit": epoch["base_commit"], "transformations": {}, **baseline}


def _reference(controller, epoch, baseline):
    archive = controller.db.archive(epoch["id"])
    return min([_original(epoch, baseline), *archive], key=lambda row: row["mean_seconds"])


def _select(controller, epoch, baseline, state, number, bounds):
    db, cfg = controller.db, settings(controller.config)
    reference = _reference(controller, epoch, baseline)
    mission = Mission(f"memory-select-e{epoch['id']}-r{number}", "mother-selection", "selection",
                      epoch["id"], "G", reference["commit"], None, "Mother", 0, number,
                      str(controller.root / "repo"), budget_phase="postprocess")
    context = mother.mother_context(controller, mission, {
        "protocol_id": epoch["protocol_id"], "deadline_policy": FINISH_STARTED,
        "budget_phase": "postprocess", "deadline": None, "generation_deadline": None})
    context = memory_context.attach_memory(controller, mission, context)
    with MemoryReader(controller.root, mission, controller.config, epoch["protocol_id"]) as reader:
        reference_card = card(reader.exact(reference["id"]))
        context["memory"]["reference"] = reference_card
    consultations = Consultations(db, epoch["id"], epoch["protocol_id"], context["mother_conversation"]["id"])
    for page in (context["memory"]["page"], context["memory"]["catalog"], {"items": [reference_card]}):
        consultations.remember(page)
    seen = consultations.known()
    total_topics = context["memory"]["catalog"]["total"]
    backend = getattr(controller.backend, "backend", controller.backend)
    required = min(bounds["rounds"], independent_budget.required_assembly_rounds(controller.config))
    protected = bool(state["steps"]) and 1 < number <= required
    integrated = [s for s in state["steps"] if protected and s["outcome"].get("correct") is True
                  and isinstance(s["outcome"].get("mean_seconds"), (int, float))
                  and math.isfinite(s["outcome"]["mean_seconds"]) and s["outcome"]["mean_seconds"] > 0]
    refinement_base = min(integrated, key=lambda s: s["outcome"]["mean_seconds"])["mission_id"] if integrated else None
    if protected and refinement_base:
        with MemoryReader(controller.root, mission, controller.config, epoch["protocol_id"]) as reader:
            refinement_card = card(reader.exact(refinement_base))
        consultations.remember({"items": [refinement_card]})
        seen.add(refinement_base)
        context["memory"]["refinement_reference"] = refinement_card
    context["assembly_selection"] = {"policy": POLICY, "round": number, "max_rounds": bounds["rounds"],
        "previous_integrations": [{"id": step["mission_id"], "correct": step["outcome"].get("correct"),
                                   "mean_seconds": step["outcome"].get("mean_seconds"),
                                   "input_ids": step["input_ids"]} for step in state["steps"]],
        "can_finish": bool(state["steps"]) and not protected,
        "protected_refinement": protected, "refinement_base_id": refinement_base if protected else None}
    for turn in range(1, bounds["selection_calls_per_round"] + 1):
        context["memory"]["coverage"] = state["coverage"] = consultations.coverage(total_topics)
        budget = independent_budget.assembly_admission(db)
        must_decide = turn == bounds["selection_calls_per_round"] or not budget["can_read"]
        context["assembly_selection"].update(must_decide=must_decide,
            remaining_selection_calls=0 if must_decide else bounds["selection_calls_per_round"] - turn,
            time_budget=budget)
        db.event("memory_selection_admission", {"round": number, "turn": turn,
                                               "must_decide": must_decide, **budget})
        mission.id = f"memory-select-e{epoch['id']}-r{number}-t{turn}"
        slot = db.reserve("postprocess", f"postprocess:e{epoch['id']}:memory:select:{number}:{turn}")
        state["slot_id"] = slot
        entry = {"id": mission.id, "round": number, "turn": turn, "status": "claimed", "slot_id": slot}
        state["selections"].append(entry)
        db.set(f"postprocess:{epoch['id']}", state)
        started = time.time()
        try:
            generated = backend.generate(mission, context, controller.config, controller.root)
        except Exception:
            db.settle_tokens(slot, None)
            raise
        record_timing(db, "memory_selection", time.time() - started)
        db.settle_tokens(slot, generated.tokens, upper_bound=generated.tokens_upper_bound,
                         observed_tokens=generated.usage.get("observed_tokens", 0))
        db.event("memory_selection_usage", {"selection_id": mission.id, **generated.usage})
        rejected = (generated.error and not generated.infrastructure_error
                    and generated.usage.get("rejected_assembly_continuation"))
        if generated.error and not rejected:
            entry.update(status="failed", error=generated.error)
            db.set(f"postprocess:{epoch['id']}", state)
            raise InfrastructureError("Mother selection failed: " + generated.error)
        try:
            if rejected:
                # A completed native turn whose answer failed its schema: the same thread
                # continues, like a rejected decision (job 852182 answered with code here).
                raise CandidateRejected("Invalid Mother selection: " + generated.error)
            with MemoryReader(controller.root, mission, controller.config, epoch["protocol_id"]) as reader:
                decision = validate_decision(generated.usage["assembly_decision"], reader, seen, cfg,
                                             can_finish=context["assembly_selection"]["can_finish"], must_decide=must_decide)
                if protected and refinement_base and decision["action"] == "integrate" and decision["base_id"] != refinement_base:
                    raise CandidateRejected("The protected refinement must start from the measured integrated program")
                entry.update(status="complete", decision=decision)
                if decision != generated.usage["assembly_decision"]:
                    entry["normalized_unused_finish_fields"] = True
                if decision["action"] == "read":
                    page = reader.read(decision["read"])
                    consultations.remember(page)
                    context["memory"]["last_read"] = page
                    seen.update(evidence_ids(page))
                    # The controller remembers all consultations; the next prompt does not
                    # accumulate O(N) IDs as Mother pages through a large forest.
                    context["memory"]["evidence_ids"] = list(dict.fromkeys([
                        reference["id"], *evidence_ids(context["memory"]["page"]), *evidence_ids(page)]))
                    context["memory"]["seen_record_count"] = len(seen)
                    entry["read_result"] = page
                    atomic_json(controller.root / "logs" / mission.id / "memory-read.json", page)
                else:
                    _record_selection_calls(db, turn)
                    db.set(f"postprocess:{epoch['id']}", state)
                    return decision
        except CandidateRejected as exc:
            entry.update(status="rejected", error=str(exc))
            context["assembly_selection"]["previous_selection_error"] = str(exc)
        db.set(f"postprocess:{epoch['id']}", state)
        if must_decide:
            break  # Do not spend the remaining time repeating a rejected selection.
    _record_selection_calls(db, turn)
    if not protected and any(step.get("outcome", {}).get("correct") is True for step in state["steps"]):
        return {"action": "finish", "base_id": "", "source_ids": [], "idea_ids": [],
                "read": empty_read(), "rationale": "Selection allowance exhausted after a valid integration; "
                "confirm the best measured program", "controller_fallback": True}
    # The finite selection allowance cannot prevent an actual code-writing/evaluation turn.
    fallback = refinement_base if protected and refinement_base else reference["id"]
    return {"action": "integrate", "base_id": fallback, "source_ids": [fallback],
            "idea_ids": [], "read": empty_read(), "rationale": "Selection allowance exhausted; "
            "write a measured integration from the best verified reference", "controller_fallback": True}


def _record_selection_calls(db, count):
    counts = db.get("memory_selection_call_counts", [])
    db.set("memory_selection_call_counts", (counts + [count])[-12:])
