"""Admission estimates for independent trees sharing an exclusive evaluator."""
from __future__ import annotations

import time
from statistics import median

from hpc_forest.memory.contract import guided
from hpc_forest.memory.contract import settings as memory_settings

from . import active_settings
from .active_forest import children
from .forest import best_graft_mother, pairwise_mother, research_roles
from .integration_contract import limits
from .support.budgets import mandatory_final_g

# Before any G sample, a protected refinement round is a targeted change of the measured
# assembly: it is budgeted at this share of the research generation median, the first turn at
# the whole median. ROMEO job 853178 read 131 memory-guided missions (2026-12-07): in 30 of the
# 32 missions with two or more G turns, every later turn took at most 0.6 of that median, while
# first turns reached 1.24 of it at the 90th percentile. Replayed on those missions, the reserve
# still covers the whole final phase in 124 of 131 (130 with a whole median per round) and frees
# a median 4.5 minutes for research. The seven shortfalls come from long memory selection turns
# and first turns, which this share does not forecast.
REFINEMENT_SHARE = 0.6


def required_assembly_rounds(config):
    # A guarded active search reserves one measured assembly and one further targeted
    # change of that program; best-graft-v1 reserves the same two code turns.
    protected = ((guided(config) or best_graft_mother(config)) and active_settings.enabled(config, "full")
                 and active_settings.settings(config)["closure_guards"])
    return min(2, memory_settings(config)["assembly_rounds"]) if protected else 1


def graft_steps(config, width):
    """best-graft-v1 bounds, shared by its loop, its reservations and both forecasts.

    At most the code turns of the memory-guided assembly (no selection turn), of which
    the forecast reserves the required rounds; further steps are optional admissions.
    """
    bounds = limits(config, width)
    return {"limit": bounds["code_slots"],
            "reserved": min(bounds["code_slots"], required_assembly_rounds(config)),
            "code_calls_per_step": bounds["code_calls_per_round"]}


def forecast_independent(db, roles=(), *, now=None):
    config, epoch = db.get("config"), db.get("current_epoch")
    history = db.get("timing_samples", {})
    observed = time.time() if now is None else now
    settings, protocol = config.get("completion", {}), config["protocol"]
    bootstrap = settings.get("initial_model_seconds", 120)
    safety = settings.get("reserve_safety_factor", 1.25)

    def typical(stage, default):
        values = history.get(stage)
        return median(values[-5:]) if values else default

    inherited = {c["role"]: c["cost_role"] for c in children(db, epoch) if c.get("cost_role")}

    baseline = typical("evaluation_work:baseline", typical("baseline", 1.0))
    measured_evaluations = [v for key, values in history.items()
                            if key.startswith("evaluation_work:T") for v in values[-5:]]
    generic_evaluation = median(measured_evaluations) if measured_evaluations else baseline

    def evaluation(role):
        if role.startswith("@"):
            return 0.0  # Analyst and steering calls never evaluate a program.
        return typical("evaluation_work:" + role,
                       typical("evaluation_work:" + inherited.get(role, ""), generic_evaluation))

    def generation(role):
        # Whole mission wall times used to contain the wait for every other tree.
        # New observations time the worker itself and the exclusive evaluator separately.
        return typical("generation:" + role, typical("generation:" + inherited.get(role, ""), bootstrap))

    def confirmation_cost(role):
        work = baseline if role == "baseline" else evaluation(role)
        benchmark = typical("evaluation_benchmark:" + role, None)
        if benchmark is None:
            # No stage timings yet: retain a conservative conversion of whole work.
            return work * max(1, protocol["confirmation_repetitions"] / protocol["repetitions"])
        warmups = protocol["warmups"]
        ratio = (protocol["confirmation_repetitions"] + warmups) / (protocol["repetitions"] + warmups)
        # Compilation and correctness happen once, rather than once per timing repeat.
        return max(0, work - benchmark) + benchmark * ratio

    def generations(names):
        return [v for name in names for v in history.get("generation:" + name, [])[-5:]]

    # Before any final G turn, the closest measured sample of a Mother code turn on combined
    # programs is an intermediate integration of the search. Without one, a research generation
    # of the same model on the same target bounds it from below, never under the initial
    # guess: a final turn reads and combines several programs. On four 30-minute ROMEO
    # missions the initial guess alone forecast 124 s per G turn while real turns took 100 to
    # 1160 s, and the campaigns overran their target by up to 18 minutes.
    intermediate = generations(c["role"] for c in children(db, epoch)
                               if c.get("kind") == "intermediate_integration")
    research = generations(research_roles(db))
    refinement_g = None
    if history.get("generation:G"):
        final_g = generation("G") + evaluation("G")
        integration_source = "generation:G+evaluation_work:G"
    elif history.get("mission:G"):
        final_g = typical("mission:G", bootstrap + generic_evaluation)
        integration_source = "mission:G"
    elif intermediate:
        final_g = median(intermediate) + generic_evaluation
        integration_source = "generation:Gm+exclusive_evaluation"
    elif research and median(research) > bootstrap:
        final_g = median(research) + generic_evaluation
        integration_source = "generation:research+exclusive_evaluation"
        if guided(config):
            share = settings.get("refinement_share", REFINEMENT_SHARE)
            refinement_g = max(bootstrap, share * median(research)) + generic_evaluation
    else:
        final_g = bootstrap + generic_evaluation
        integration_source = "initial_model_seconds+exclusive_evaluation"
    # A measured G turn, an intermediate integration or the initial guess budgets every round alike.
    refinement_g = final_g if refinement_g is None else min(final_g, refinement_g)
    integration_steps = max(1, len(research_roles(db)) - 1) if pairwise_mother(config) else 1
    integration = integration_steps * final_g

    def typical_selection(bounds, steps):
        # Limits permit retries and pagination; they are not expected work. A code
        # generation sample already includes that mission's reads and repairs.
        call_seconds = typical("memory_selection", settings.get("initial_selection_seconds", 30))
        counts = db.get("memory_selection_call_counts", [])
        calls = median(counts[-5:]) if counts else settings.get("initial_selection_calls", 2)
        calls = min(bounds["selection_calls_per_round"], max(1, calls))
        # A protected refinement reuses the measured integrated program and its
        # sources; budget one decision, not another full discovery/read cycle.
        return call_seconds, calls, (calls + steps - 1) * call_seconds

    selection_seconds = 0.0
    selection_estimate = {}
    if guided(config):
        bounds = limits(config, len(research_roles(db)))
        nominal_steps = min(bounds["rounds"], settings.get("initial_integration_rounds", 2))
        # Guarded active search protects one measured assembly and one targeted
        # refinement of that combined program. Additional rounds stay optional.
        integration_steps = min(bounds["rounds"], required_assembly_rounds(config))
        call_seconds, calls, selection_seconds = typical_selection(bounds, integration_steps)
        integration = final_g + (integration_steps - 1) * refinement_g + selection_seconds
        integration_source = "memory-guided-typical-selection+code+evaluation"
        selection_estimate = {"selection_call_seconds": call_seconds,
            "selection_calls_per_round": calls,
            "nominal_integration_steps": nominal_steps,
            "protected_refinement_rounds": integration_steps - 1,
            "optional_integration_seconds": max(0, nominal_steps - integration_steps) * (final_g + calls * call_seconds),
            "integration_step_limit": bounds["rounds"],
            "selection_call_limit": bounds["selection_calls_per_round"],
            "code_call_limit": bounds["code_calls_per_round"]}
    graft_estimate = {}
    if best_graft_mother(config):
        steps = graft_steps(config, len(research_roles(db)))
        integration_steps = steps["reserved"]
        # The controller orders the candidates: no selection turn is budgeted. The search still
        # closes as early as in the paired witness, which reserves these seconds for its turns.
        _, _, witness_window = typical_selection(limits(config, len(research_roles(db))), integration_steps)
        # Every graft is measured again, interleaved with its base. That series takes the place of
        # the witness's selection seconds; only a longer series widens the reserve.
        remeasure = typical("graft_remeasure", confirmation_cost("baseline") + confirmation_cost("G"))
        integration = integration_steps * final_g + max(witness_window, integration_steps * remeasure)
        integration_source = "best-graft-reserved-steps+code+evaluation+max(witness-selection-window,remeasure)"
        graft_estimate = {"selection_call_seconds": 0.0, "selection_calls_per_round": 0,
                          "witness_selection_seconds": witness_window,
                          "graft_remeasure_seconds": remeasure,
                          "integration_step_limit": steps["limit"],
                          "code_call_limit": steps["code_calls_per_step"]}

    slots = config["budget"]["confirmation_slots"] + int(mandatory_final_g(config))
    finalists, seen = [], set()
    for candidate in db.archive(epoch):
        if candidate["commit"] not in seen and len(finalists) < slots - 1:
            finalists.append(candidate["role"])
            seen.add(candidate["commit"])
    finalists += ["G"] * (slots - 1 - len(finalists))
    confirmation = typical("confirmation", confirmation_cost("baseline")
                           + sum(confirmation_cost(role) for role in finalists))
    archive = typical("archive", 5.0)
    reserve = safety * (integration + confirmation + archive) + 10

    # Jobs can generate simultaneously but their evaluations occupy the target one
    # at a time. Schedule predicted releases instead of charging another whole wave.
    jobs = []
    active = db.get(f"research_pending:{epoch}", [])
    for node in active:
        role = node["role"]
        remaining_generation = 0.0
        if node["phase"] == "generation":
            nominal = generation(role)
            elapsed = max(0, observed - node["started_at"])
            remaining_generation = max(nominal * 0.1, nominal - elapsed)
        jobs.append((remaining_generation, evaluation(role)))
    jobs.extend((generation(role), evaluation(role)) for role in roles)
    tail = 0.0
    for release, service in sorted(jobs):
        tail = max(tail, release) + service
    next_work = safety * tail
    deadline = db.get("deadline")
    remaining = deadline - observed if deadline is not None else None
    return {
        "observed_at": observed, "target_deadline": deadline,
        "remaining_seconds": remaining, "reserve_seconds": reserve,
        "mother_seconds": typical("mother", bootstrap) if db.get("mother_enabled", False) else 0,
        "final_g_seconds": final_g, "refinement_g_seconds": refinement_g,
        "integration_steps": integration_steps,
        "integration_seconds": integration, "integration_estimate_source": integration_source,
        **({"selection_seconds": selection_seconds, **selection_estimate} if guided(config) else {}),
        **graft_estimate,
        "research_estimate_source": "generation_and_exclusive_evaluation",
        "estimation_policy": "independent_phase_medians",
        "confirmation_seconds": confirmation, "archive_seconds": archive,
        "safety_factor": safety, "next_work_seconds": next_work,
        "candidate_work_seconds": safety * sum(generation(role) + evaluation(role) for role in roles),
        "pending_roles": list(roles), "inflight_roles": [node["role"] for node in active],
        "predicted_drain_seconds": tail,
        "sample_counts": {key: len(values) for key, values in history.items()},
        "search_admission_deadline": deadline - reserve if deadline is not None else None,
        "can_admit": remaining is None or remaining >= reserve + next_work,
    }


def assembly_admission(db, *, now=None):
    """Admit optional work while preserving one code turn and confirmation.

    This is an admission forecast, never a timeout: an admitted generation,
    repair, evaluation or mandatory first integration always finishes.
    """
    estimate = forecast_independent(db, now=now)
    safety = estimate["safety_factor"]
    remaining = estimate["remaining_seconds"]
    # A best-graft step also measures its graft again with its base.
    step = estimate["final_g_seconds"] + estimate.get("graft_remeasure_seconds", 0.0)
    finish = safety * (step + estimate["confirmation_seconds"] + estimate["archive_seconds"]) + 10
    call = estimate["selection_call_seconds"]
    completed = len(db.get(f"postprocess:{db.get('current_epoch')}", {}).get("steps", []))
    future = max(0, required_assembly_rounds(db.get("config")) - completed - 1)
    # Protected refinements are forecast as in the reserve, so the gate never refuses a round
    # that the reserve kept time for.
    refinement = estimate["refinement_g_seconds"] + estimate.get("graft_remeasure_seconds", 0.0)
    future_seconds = safety * future * (refinement + call)
    finish += future_seconds
    read_required = finish + safety * 2 * call  # This read, then a selection decision.
    # A new round needs one decision. Additional reads are admitted separately;
    # reserving their nominal count here would reject a round that must_decide
    # can complete without those reads.
    round_required = finish + safety * call
    nominal_round = finish + safety * estimate["selection_calls_per_round"] * call
    return {"remaining_seconds": remaining, "finish_seconds": finish,
            "protected_future_refinement_seconds": future_seconds,
            "read_required_seconds": read_required, "round_required_seconds": round_required,
            "nominal_round_required_seconds": nominal_round,
            "can_read": remaining is None or remaining >= read_required,
            "can_start_round": remaining is None or remaining >= round_required}
