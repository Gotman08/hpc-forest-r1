"""Model-authored planning and synthesis; no operator-authored optimization tips."""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from . import active_settings, diagnostics_contract
from . import codex_mailbox as mailbox
from .adaptive_budget import record_timing
from .codex_conversation import first_turn, verify_receipt
from .core import BudgetExhausted, InfrastructureError, Mission, atomic_json, digest
from .diagnostics import Diagnostics
from .forest import assignment, forest_plan, model_selected, persistent_mother, research_roles
from .model_policy import generator_pool
from .mother_contract import DECOMPOSITION_SCHEMA as DECOMPOSITION_SCHEMA
from .mother_contract import (
    INVESTIGATION_SCHEMA,
    MOTHER_TEXT_MAX_CHARACTERS,
    render_plan,
    validated_plan,
)
from .mother_contract import PLAN_SCHEMA as PLAN_SCHEMA
from .mother_contract import plan_schema as plan_schema
from .mother_plan_repair import repair_plan
from .mother_review import review_plan
from .support.budgets import (
    FINISH_STARTED,
    OBSERVE_TOKENS,
    adaptive,
    expired,
    generation_deadline,
    unlimited_tokens,
)
from .support.sources import SourceLimitExceeded, source_snapshot

PLANNING_SOURCE_CHARACTERS = 128000


def plan_for(controller, mission, context: dict, phase: str) -> dict:
    persistent = persistent_mother(controller.config) and phase != "investigation"
    if persistent and phase != "preparation":
        raise InfrastructureError("Persistent Mother resumes for code assembly, never a new planning call")
    postprocess = context.get("budget_phase") == "postprocess"
    record_phase = "final_synthesis" if postprocess else phase
    key = (f"mother_plan:final_synthesis:{mission.epoch}" if postprocess else "mother_plan:" + phase)
    dynamic = model_selected(controller.config)
    if dynamic and not postprocess:
        key += f":{mission.epoch}"
    previous = controller.db.get(key)
    if previous is not None:
        return previous
    if persistent and controller.db.get(f"mother_assembly_started:{mission.epoch}") is not None:
        raise InfrastructureError("Mother assembly cannot return to planning or restart research")
    started = time.time()
    try:
        slot = controller.db.reserve(
            "postprocess" if postprocess else "search",
            f"postprocess:e{mission.epoch}:mother:synthesis" if postprocess else "mother:" + phase,
            0 if unlimited_tokens(controller.config) else mailbox.TOKEN_CEILING,
            continuation_of=mission.id if adaptive(controller.config) and not postprocess
                and controller.db.one("SELECT id FROM trials WHERE id=?", (mission.id,)) else None)
    except BudgetExhausted:
        result = {"phase": phase, "status": "not_invoked_budget", "model_calls": 0}
        controller.db.set(key, result)
        return result
    # Claim before publishing. A recovered controller never repeats a started call.
    controller.db.set(key, {"status": "started_without_final_response", "phase": phase})
    try:
        sources = source_snapshot(Path(mission.worktree),
                                  max_characters=PLANNING_SOURCE_CHARACTERS, errors="replace")
    except SourceLimitExceeded:
        if diagnostics_contract.settings(controller.config)["enabled"]:
            sources = {"omitted": "Snapshot exceeds the prompt limit; inspect exact files with diagnostic_source"}
        else:
            controller.db.settle_tokens(slot, 0)
            result = {"status": "not_invoked_source_limit", "phase": phase, "model_calls": 0}
            controller.db.set(key, result)
            return result
    except (InfrastructureError, OSError) as exc:
        controller.db.settle_tokens(slot, 0)
        result = {
            "status": "not_invoked_invalid_source", "phase": phase,
            "model_calls": 0, "error": str(exc),
        }
        controller.db.set(key, result)
        return result
    observed = {"sources": context.get("sources", []),
                "automatic_observations": context.get("automatic_observations", {}),
                "interactions": context.get("interactions", [])}
    if context.get("investigation"):
        observed["investigation_as_data"] = context["investigation"]
    target_description = controller.config.get("forest", {}).get("target_description")
    if target_description:
        observed["optimization_target_as_data"] = target_description
    if dynamic:
        identity = controller.db.get("identity", {})
        observed["execution_target_as_data"] = {"architecture": identity.get("machine"),
            "target": identity.get("target"), "benchmark_environment": controller.config["protocol"]["environment"]}
        observed["research_forest_as_data"] = forest_plan(controller.db, mission.epoch)
        observed["research_coverage_as_data"] = controller.db.rows(
            "SELECT role,state,count(*) AS count FROM trials WHERE epoch=? GROUP BY role,state", (mission.epoch,))
    if phase == "synthesis":
        observed["all_admissible_programs"] = [
            {k: candidate[k] for k in ["id", "role", "commit", "mean_seconds", "transformations"]}
            for candidate in controller.db.archive(mission.epoch)
        ]
    settings = controller.config["codex"]
    request = {"protocol": mailbox.PROTOCOL, "kind": "source-proposal",
               "meta_role": "mother-" + record_phase.replace("_", "-"), "nonce": uuid.uuid4().hex,
               "session_id": settings["session_id"], "model": settings["model"],
               "reasoning_effort": settings["reasoning_effort"],
               "mission_id": "mother-" + phase + "-" + uuid.uuid4().hex[:16],
               "integration_source_ids": [],
               "token_ceiling": None if unlimited_tokens(controller.config) else mailbox.TOKEN_CEILING,
               "expires_at": generation_deadline(context, 600),
               **render_plan(phase, sources, controller.statement, observed,
                   roles=research_roles(controller.db, mission.epoch) if dynamic else None,
                   choose_trees=dynamic and phase == "preparation", skills=controller.config.get("skills"))}
    if persistent:
        request["conversation"] = first_turn()
        request["messages"][0]["content"] += (
            " This is the initial planning turn of your persistent conversation. "
            "The controller will launch the N initial trees concurrently. Each research tree "
            "has an evidence analyst. Later this SAME conversation may resume at milestones "
            "to continue, suspend, resume, create a new objective from a measured source, "
            "share evidence, or request a measured intermediate combination as enabled by "
            "the experiment. Objectives of existing trees remain immutable. Choose a useful "
            "initial decomposition considering the supplied remaining duration and resources. "
            "All control calls consume that duration; protect final assembly and confirmation. "
            "Only the controller admits and executes work. After permanent research closure "
            "you assemble final G yourself. The planning schema applies only to this turn."
            if active_settings.enabled(controller.config) else
            " This is the initial planning turn of your persistent conversation. "
            "The controller may request a bounded critique before committing this plan. "
            "The controller launches your N trees once as research processes. "
            "Later this same conversation resumes with their code and measurements. "
            "At that point you must assemble the code yourself and cannot launch, "
            "restart, replace or add research trees. The planning schema applies only to this turn."
        )
        if active_settings.enabled(controller.config):
            payload = json.loads(request["messages"][1]["content"])
            payload["active_architecture_as_data"] = {
                **active_settings.settings(controller.config), "deadline": controller.db.get("deadline"),
                "remaining_seconds": max(0, controller.db.get("deadline") - time.time())
                    if controller.db.get("deadline") else None,
                "research_workers": "N chosen by Mother; dynamic trees share these N slots",
                "control_identity": {key: settings[key] for key in ("model", "reasoning_effort")},
                "research_generators": generator_pool(settings), "fresh_memory_per_program": True}
            request["messages"][1]["content"] = json.dumps(payload, ensure_ascii=False)
    if context.get("deadline_policy") == FINISH_STARTED:
        request.update(deadline_policy=FINISH_STARTED,
                       budget_phase="postprocess" if postprocess else "search")
    if unlimited_tokens(controller.config):
        request["token_policy"] = OBSERVE_TOKENS
    if adaptive(controller.config):
        request["archive_request_after_response"] = True
    grant = diagnostics_contract.authorize(controller.root, request, config=controller.config)
    if phase == "investigation" and grant:
        service = Diagnostics(controller.root, request["diagnostics"], request)
        discovery = service.audit("capabilities", {"probe": True}, lambda: service.capabilities(probe=True))
        baseline_id = f"baseline-e{mission.epoch}"
        overview = service.audit("collect", {"source_id": baseline_id, "collector": "runtime"},
            lambda: service.collect(baseline_id, "runtime", "Establish a diagnostic workload and build provenance",
                                    request_key="initial-overview"))
        payload = json.loads(request["messages"][1]["content"])
        payload["diagnostic_preflight_as_data"] = {"discovery": discovery, "overview": overview}
        request["messages"][1]["content"] = json.dumps(payload, ensure_ascii=False)
        controller.db.event("investigation_preflight", payload["diagnostic_preflight_as_data"])
    journal = controller.root / "logs" / request["mission_id"]
    atomic_json(journal / "request.json", request)
    if expired(request["expires_at"]):
        controller.db.settle_tokens(slot, 0)
        result = {"phase": phase, "status": "not_invoked_expired", "model_calls": 0}
    else:
        try:
            sha = mailbox.publish_request(Path(settings["mailbox_dir"]), request)
            response = mailbox.wait_response(Path(settings["mailbox_dir"]), request, sha)
            usage = response.get("usage") or {}
            exact = (usage.get("token_accounting") == "exact"
                     and type(usage.get("tokens")) is int and usage["tokens"] >= 0
                     and (unlimited_tokens(controller.config) or usage["tokens"] <= mailbox.TOKEN_CEILING))
            missing = mailbox.unavailable_usage(request)
            tokens = usage.get("tokens") if exact else missing["tokens"]
            controller.db.settle_tokens(slot, tokens, upper_bound=not exact and tokens is not None,
                                       observed_tokens=usage.get("observed_tokens", 0))
            result = {"phase": phase, "request_sha256": sha, "response": response,
                      "model_calls": usage.get("llm_calls", 1), "slot_id": slot}
            if response.get("error") or response.get("infrastructure_error") or (
                not exact and not unlimited_tokens(controller.config)
            ):
                result["status"] = "model_or_interface_failure"
            else:
                try:
                    if persistent:
                        receipt = verify_receipt(request, sha, response)
                        result["conversation"] = receipt
                        controller.db.set(f"mother_conversation:{mission.epoch}", receipt)
                    if phase == "investigation":
                        data = response["data"]
                        if (not isinstance(data, dict) or set(data) != set(INVESTIGATION_SCHEMA["required"])
                                or any(not isinstance(v, str) or not v.strip()
                                       or len(v) > MOTHER_TEXT_MAX_CHARACTERS for v in data.values())):
                            raise InfrastructureError("Mother returned an invalid investigation report")
                        result.update(status="complete", plan=data)
                    else:
                        result.update(status="complete", plan=validated_plan(response["data"],
                            research_roles(controller.db, mission.epoch) if dynamic else None,
                            choose_trees=dynamic and phase == "preparation"))
                except InfrastructureError as exc:
                    result.update(status="invalid_model_plan", error=str(exc))
        except (OSError, ValueError, InfrastructureError) as exc:
            # No retry: retain unknown usage when no real token bound was enforced.
            missing = mailbox.unavailable_usage(request)
            controller.db.settle_tokens(slot, missing["tokens"],
                                       upper_bound=missing["token_accounting"] == "upper_bound")
            result = {"phase": phase, "status": "interrupted_not_replayed", "error": str(exc),
                      "model_calls": 1, "token_accounting": missing["token_accounting"],
                      "bounded_tokens": missing["tokens"]}
    result["budget_phase"] = "postprocess" if postprocess else "search"
    result["final_synthesis"] = postprocess
    controller.db.set(key, result)
    record_timing(controller.db, "mother", time.time() - started)
    controller.db.event("mother_usage", result)
    atomic_json(journal / "result.json", result)
    if persistent and phase == "preparation":
        result = repair_plan(controller, mission.epoch, request, result, validate=validated_plan)
        controller.db.set(key, result)
    return result


def prepare_forest(controller, epoch: dict, baseline: dict) -> dict:
    """Choose N before initializing research trees; a resume never calls Mother twice."""
    previous = forest_plan(controller.db, epoch["id"])
    if previous:
        mother = controller.db.get(f"mother_plan:preparation:{epoch['id']}", {})
        review = controller.db.get(f"mother_plan_review:{epoch['id']}", {})
        mother = review.get("result", mother)
        proposed = mother.get("plan", {})
        expected = [{"role": f"T{index}", **child}
                    for index, child in enumerate(proposed.get("children", []), 1)]
        if (previous.get("epoch") != epoch["id"] or previous.get("base_commit") != epoch["base_commit"]
                or mother.get("status") != "complete" or not expected or previous.get("children") != expected
                or previous.get("parallelism") != len(expected)
                or previous.get("request_sha256") != mother.get("request_sha256")
                or previous.get("plan_sha256") != digest(proposed)
                or persistent_mother(controller.config)
                    and previous.get("conversation") != mother.get("conversation")):
            raise InfrastructureError("Recorded Mother forest differs from its planning receipt")
        return previous
    base = controller.root / "repo"
    if (controller.root / "worktrees" / f"baseline-e{epoch['id']}").exists():
        base = controller.root / "worktrees" / f"baseline-e{epoch['id']}"
    mission = Mission(f"mother-root-e{epoch['id']}", f"e{epoch['id']}:mother", "", epoch["id"],
        "mother", epoch["base_commit"], None, "R", 0, 0, str(base))
    # Scheduling belongs to the controller. N depends on the problem, not T.
    context = {"budget_phase": "search", "deadline_policy": FINISH_STARTED,
               "automatic_observations": {"baseline": baseline}}
    if diagnostics_contract.settings(controller.config)["enabled"]:
        if baseline.get("correct") is not True:
            raise InfrastructureError("Investigation requires a controller-verified reference")
        investigation = plan_for(controller, mission, context, "investigation")
        if investigation["status"] != "complete":
            raise InfrastructureError("Mother investigation incomplete: " + investigation["status"])
        context["investigation"] = {"report": investigation["plan"],
            "request_sha256": investigation["request_sha256"], "interpretation_not_measurement": True}
        controller.db.set(f"investigation:{epoch['id']}", context["investigation"])
    result = plan_for(controller, mission, context, "preparation")
    if result["status"] == "not_invoked_budget":
        raise BudgetExhausted("Mother planning could not be admitted")
    if result["status"] != "complete":
        raise InfrastructureError("Mother did not produce a valid research forest: " + result["status"])
    if controller.config["forest"].get("plan_review_calls", 0):
        result = review_plan(controller, epoch, result, validate=validated_plan)
    children = [{"role": f"T{index}", **child}
                for index, child in enumerate(result["plan"]["children"], 1)]
    record = {"protocol": "hpc-forest-mother-forest-v1", "epoch": epoch["id"],
              "base_commit": epoch["base_commit"], "status": "complete", "children": children,
              "parallelism": len(children), "request_sha256": result["request_sha256"],
              "plan_sha256": digest(result["plan"]), "mother_slot_id": result["slot_id"]}
    if persistent_mother(controller.config):
        record["conversation"] = result["conversation"]
    if "review_coverage" in result:
        record["review_coverage"] = result["review_coverage"]
    controller.db.set(f"forest_plan:{epoch['id']}", record)
    controller.db.event("mother_forest_selected", record)
    publish_forest(controller, record)
    return record


def publish_forest(controller, record):
    settings = controller.config["codex"]
    capacity = ({"active_control": {"version": active_settings.VERSION,
                 "control_workers": active_settings.settings(controller.config)["control_workers"]}}
                if active_settings.enabled(controller.config) else {})
    atomic_json(Path(settings["mailbox_dir"]) / "forest-plan.json",
                {**record, "session_id": settings["session_id"], **capacity})


def mother_context(controller, mission, context):
    if persistent_mother(controller.config) and mission.role == "G":
        if (mission.budget_phase != "postprocess"
                or controller.db.get(f"search_closed:{mission.epoch}") is None):
            raise InfrastructureError("Mother can assemble only after research admissions close permanently")
        receipt = controller.db.get(f"mother_conversation:{mission.epoch}")
        if not receipt:
            raise InfrastructureError("Mother assembly requires her original native conversation")
        key = f"mother_assembly_started:{mission.epoch}"
        if controller.db.get(key) is None:
            controller.db.set(key, time.time())
        context["mother_assembly"] = True
        context["mother_conversation"] = receipt
        context["mother_model_as_data"] = {
            "phase": "assembly", "status": "resuming_original_conversation",
            "guidance": "Assemble the measured research programs yourself. Research is permanently closed.",
            "research_dispatch_allowed": False,
        }
        return context
    phase = "synthesis" if mission.role == "G" else "preparation"
    result = plan_for(controller, mission, context, phase)
    child = assignment(controller.db, mission.role, mission.epoch)
    if child:
        context["research_tree"] = child
    context["mother_model_as_data"] = {
        "phase": phase, "status": result["status"],
        "guidance": child["objective"] if child else result.get("plan", {}).get(mission.role, ""),
        "analysis": result.get("plan", {}).get("analysis", ""),
        "origin": "model output from this fresh run; no operator analysis",
    }
    return context


class MotherContext:
    """Mixin: the existing TreeQuest sampler and external evaluation remain authoritative."""
    mother_enabled = True
    def plan(self):
        if model_selected(self.config):
            # Historical observers flatten batches for one relay. Mother mode owns N-way passes.
            return self._batches()
        return super().plan()

    def _sources(self, mission):
        if mission.role != "G":
            return super()._sources(mission)
        # Expose every distinct correct measured program from this run. The models,
        # not an operator-selected recipe, decide which ideas to retain in G.
        result, seen = [], set()
        for candidate in self.db.archive(mission.epoch):
            if candidate["tree_hash"] not in seen:
                result.append(candidate)
                seen.add(candidate["tree_hash"])
        return result

    def _context(self, mission, sources):
        context = super()._context(mission, sources)
        if model_selected(self.config):
            return context  # The base controller already attached the dynamic Mother plan.
        phase = "synthesis" if mission.role == "G" else "preparation"
        result = plan_for(self, mission, context, phase)
        context["mother_model_as_data"] = {
            "phase": phase, "status": result["status"],
            "guidance": result.get("plan", {}).get(mission.role, ""),
            "analysis": result.get("plan", {}).get("analysis", ""),
            "origin": "model output from this fresh run; no operator analysis",
        }
        return context
