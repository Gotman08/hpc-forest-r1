"""Measured final integration after draining the admitted research nodes."""
from __future__ import annotations

import json
import time
from pathlib import Path
from statistics import mean, median, stdev

from hpc_forest.memory.contract import POLICY, guided
from hpc_forest.memory.contract import enabled as memory_enabled
from hpc_forest.memory.retrieval import MemoryReader, bounded_page, card

from . import independent_budget
from .adaptive_budget import record_timing
from .core import ForestError, InfrastructureError, baseline_experiment, mission_parent
from .forest import (
    BEST_GRAFT,
    best_graft_mother,
    forest_plan,
    pairwise_mother,
    persistent_mother,
    pre_assembly_programs,
    research_roles,
    tree_leaders,
)
from .gitops import make_worktree
from .integration_contract import limits
from .node_harness import wrap_backend
from .support.budgets import mission_token_reservation, unlimited_tokens
from .support.gains import gain, gain_lower_bound
from .support.protocol import reference_seconds
from .support.validation import positive_number

# Each graft passes the test of a final promotion: noisy search samples only screen it.
GRAFT_RULE = "paired-remeasure-v1"
GRAFT_ACCEPTANCE = ("Screen: correct and faster than the base on the search samples. Decision: a fresh "
                    "interleaved series of the base and the graft; the one-sided 95% bootstrap lower bound "
                    "of the median gain must reach minimum_gain")
# Screen reasons that end a graft without any new measurement.
_NOT_REMEASURED = {"duplicate_without_new_measurement", "incorrect", "unmeasured", "not_faster"}


def _baseline_source(epoch: dict, baseline: dict) -> dict:
    """The measured reference program, integrated alone when no research program is valid."""
    return {"id": baseline_experiment(epoch["id"]), "role": "baseline",
            "commit": epoch["base_commit"], "transformations": {},
            "mean_seconds": baseline["mean_seconds"], "baseline": True}


def _mission(controller, epoch: dict, baseline: dict, state: dict, *, sources=None, merge=None):
    db, search = controller.db, controller.search
    graft = merge is not None and merge.get("graft")
    # Every graft is a new program in its own G tree, never a parent chosen in an earlier one.
    role = (f"G-graft-{merge['step']}" if graft else
            "G-final" if merge is None or merge["final"] else f"G-merge-{merge['round']}-{merge['pair']}")
    tree = search.initialize(epoch["id"], role, controller.config["seed"] + epoch["id"] * 101 + 99)
    tokens = mission_token_reservation(controller.config)
    purpose = (f"memory:code:{merge['step']}" if guided(controller.config) and merge
               else f"graft:{merge['step']}" if graft
               else "role:G" if merge is None else f"merge:{merge['step']}")
    slot = db.reserve("postprocess", f"postprocess:e{epoch['id']}:{purpose}", tokens)
    state["slot_id"] = slot
    db.set(f"postprocess:{epoch['id']}", state)
    base = min(sources, key=lambda row: row["mean_seconds"])["commit"] if merge is not None else epoch["base_commit"]
    if merge and merge.get("base_id"):
        base = next(row["commit"] for row in sources if row["id"] == merge["base_id"])
    mission = search.ask(tree, ["G"], epoch["id"], base, merge["step"] if merge else 1, "", slot,
                         budget_phase="postprocess")
    mission.worktree = str(controller.root / "worktrees" / mission.id)
    if sources is None:
        sources = db.distinct_archive(epoch["id"])
    if not sources:
        sources = [_baseline_source(epoch, baseline)]
    mission.sources = [source["id"] for source in sources]
    mission.source_commits = [source["commit"] for source in sources]
    if graft:
        mission.base_source_id = merge["base_id"]  # Distinct from the null TreeQuest parent.
    search.update_mission(mission)
    state["active_mission_id"] = mission.id
    if merge is None or merge["final"]:
        state["mission_id"] = mission.id
    if merge is not None:
        state["steps"].append({**merge, "mission_id": mission.id,
            "input_ids": [source["id"] for source in sources],
            "input_commits": [source["commit"] for source in sources], "status": "started"})
    db.set(f"postprocess:{epoch['id']}", state)
    make_worktree(controller.root / "repo", Path(mission.worktree),
                  f"final/{controller.config['problem']}/G/{mission.id}", mission.base_commit)
    context = controller._context(mission, sources)
    if merge is not None and not guided(controller.config) and not graft:
        context["integration_pair"] = {**merge, "input_ids": [s["id"] for s in sources],
            "context_compaction": "codex-cli-automatic"}
    if graft:
        context["integration_graft"] = _graft_context(merge)
        if context.get("memory", {}).get("enabled"):
            context["memory"]["evidence_ids"] = list(dict.fromkeys([
                *context["memory"]["evidence_ids"], *mission.sources]))
    if merge is not None and guided(controller.config):
        with MemoryReader(controller.root, mission, controller.config, epoch["protocol_id"]) as reader:
            ideas = [card(reader.exact(identity)) for identity in merge["idea_ids"]]
            context["integration_ideas"] = bounded_page(ideas, offset=0, total=len(ideas),
                maximum=context["memory"]["max_result_characters"])
        context["integration_selection"] = merge["selection"]
        if merge.get("protected_refinement"):
            context["post_integration_refinement"] = {"base_id": merge["base_id"],
                "source_ids": mission.sources, "round": merge["round"]}
        context["memory"]["evidence_ids"] = list(dict.fromkeys([
            *context["memory"]["evidence_ids"], *mission.sources, *merge["idea_ids"]]))
    return mission, context, slot


def _integrate(controller, epoch, baseline, state, *, sources=None, merge=None):
    mission, context, slot = _mission(controller, epoch, baseline, state, sources=sources, merge=merge)
    started = time.time()
    try:
        generated = controller.backend.generate(mission, context, controller.config, controller.root)
    except Exception as exc:
        generated = exc
    record_timing(controller.db, "generation:G", time.time() - started)
    fatal = controller._complete_generation(mission, slot, generated, baseline)
    trial = controller.db.one("SELECT result FROM trials WHERE id=?", (mission.id,))
    outcome = json.loads(trial["result"])
    mother = controller.db.get(f"mother_plan:final_synthesis:{epoch['id']}")
    failed = bool(fatal) or outcome["status"] in {"infrastructure_error", "cancelled_budget", "generation_failed"}
    if getattr(controller, "mother_enabled", False):
        failed |= not mother or mother.get("status") != "complete"
    if persistent_mother(controller.config):
        original = (forest_plan(controller.db, epoch["id"]) or {}).get("conversation") or {}
        resumed = (mother or {}).get("conversation") or {}
        usage = {} if isinstance(generated, Exception) else generated.usage
        native_usage = (usage.get("attempt_usage") or [usage])[-1]
        failed |= (not original or resumed.get("id") != original.get("id")
                   or resumed.get("thread_id") != original.get("thread_id")
                   or resumed.get("phase") != "assembly" or resumed.get("turn", 0) < 1
                   or resumed != native_usage.get("conversation"))
    if merge is not None:
        state["steps"][-1].update(status="failed" if failed else "complete",
            outcome=outcome, mother=mother, retained_ids=mission.sources)
        if memory_enabled(controller.config):
            row = controller.db.one("SELECT payload FROM memory_facts WHERE id=?", (mission.id,))
            if row:
                state["steps"][-1]["source_change"] = json.loads(row["payload"])["facts"].get("source_change")
        controller.db.set(f"postprocess:{epoch['id']}", state)
    if failed:
        # Leave the exact last attempted final program available for confirmation.
        if merge is None or merge["final"]:
            state.update(outcome=outcome, mother=mother)
        raise InfrastructureError("Mother integration failed: " + (fatal or outcome["status"]))
    return mission, outcome, mother


def _pairwise(controller, epoch, baseline, state):
    """Balanced reduction of the best measured program from each research tree."""
    roles = research_roles(controller.db, epoch["id"])
    champions = {}
    for candidate in controller.db.archive(epoch["id"]):
        if candidate["role"] in roles:
            champions.setdefault(candidate["role"], candidate)
    frontier = [champions[role] for role in roles if role in champions]
    state.update(integration_policy="pairwise", context_compaction="codex-cli-automatic",
        leaf_program_ids=[source["id"] for source in frontier],
        missing_valid_roles=[role for role in roles if role not in champions], steps=[])
    if not frontier:
        frontier = [_baseline_source(epoch, baseline)]
    round_number = 0
    while True:
        round_number += 1
        next_frontier = []
        for offset in range(0, len(frontier), 2):
            sources = frontier[offset:offset + 2]
            if len(sources) == 1 and len(frontier) > 1:
                next_frontier.append(sources[0])  # Odd input advances unchanged, without a model call.
                continue
            merge = {"round": round_number, "pair": offset // 2 + 1,
                     "step": len(state["steps"]) + 1, "final": len(frontier) <= 2}
            mission, outcome, mother = _integrate(controller, epoch, baseline, state, sources=sources, merge=merge)
            if merge["final"]:
                state.update(outcome=outcome, mother=mother)
                state["steps"][-1]["selected_id"] = mission.id
                return
            candidate = next((row for row in controller.db.archive(epoch["id"]) if row["id"] == mission.id), None)
            selected = min([*sources, *([candidate] if candidate else [])], key=lambda row: row["mean_seconds"])
            state["steps"][-1]["selected_id"] = selected["id"]
            next_frontier.append(selected)
            controller.db.set(f"postprocess:{epoch['id']}", state)
            controller.db.event("mother_pairwise_integration", state["steps"][-1])
        frontier = next_frontier


def integrate_memory(controller, epoch, baseline, state):
    from . import integration_policy

    bounds = limits(controller.config, len(research_roles(controller.db)))
    state.update(integration_policy=POLICY, limits=bounds, steps=[], selections=[],
                 context_compaction="bounded-retrieval-and-codex-cli-automatic")
    for number in range(1, bounds["rounds"] + 1):
        budget = independent_budget.assembly_admission(controller.db)
        if state["steps"] and not budget["can_start_round"]:
            state["stop_decision"] = {"action": "finish", "controller_budget_stop": True,
                "reason": "Remaining time reserved for independent confirmation", **budget}
            controller.db.event("memory_assembly_budget_stop", state["stop_decision"])
            break
        decision = integration_policy._select(controller, epoch, baseline, state, number, bounds)
        if decision["action"] == "finish":
            state["stop_decision"] = {**decision, "coverage": state.get("coverage")}
            break
        candidates = {row["id"]: row for row in controller.db.archive(epoch["id"])}
        original = integration_policy._original(epoch, baseline)
        candidates[original["id"]] = original
        sources = [candidates[identity] for identity in decision["source_ids"]]
        merge = {"round": number, "pair": 1, "step": number, "final": number == bounds["rounds"],
                 "base_id": decision["base_id"], "idea_ids": decision["idea_ids"],
                 "protected_refinement": 1 < number <= independent_budget.required_assembly_rounds(controller.config),
                 "selection": decision}
        mission, outcome, mother = _integrate(controller, epoch, baseline, state, sources=sources, merge=merge)
        state.update(mission_id=mission.id, outcome=outcome, mother=mother,
                     best_reference_id=integration_policy._reference(controller, epoch, baseline)["id"])
        controller.db.set(f"postprocess:{epoch['id']}", state)
        controller.db.event("mother_memory_integration", state["steps"][-1])


def _spread(times) -> float:
    """Relative standard deviation of one timing series; a single sample shows no spread."""
    values = [value for value in times or [] if positive_number(value)]
    return stdev(values) / mean(values) if len(values) > 1 else 0.0


def graft_verdict(base: dict, result: dict, minimum_gain: float) -> dict:
    """A comparison of two measured programs on their search samples, never a reward.

    "kept" means correct and faster, by the protocol's center, beyond max(minimum_gain,
    2 x the larger relative standard deviation of both series). For a graft this is only the
    screen before its fresh paired series (graft_decision); it also classifies the effect of a
    registry idea on its own base.
    """
    spread = {"base": _spread(base.get("times")), "result": _spread(result.get("times"))}
    record = {"statistic": "median" if base.get("median_seconds") else "mean",
              "base_seconds": reference_seconds(base), "minimum_gain": minimum_gain,
              "relative_standard_deviation": spread,
              "threshold": max(minimum_gain, 2 * max(spread.values()))}
    if result.get("status") == "duplicate":
        return {**record, "decision": "rejected", "reason": "duplicate_without_new_measurement"}
    if result.get("correct") is not True or not positive_number(result.get("mean_seconds")):
        return {**record, "decision": "rejected",
                "reason": "incorrect" if result.get("correct") is False else "unmeasured"}
    seconds = reference_seconds(result)
    improvement = 1 - seconds / record["base_seconds"]
    kept = improvement >= record["threshold"]
    return {**record, "result_seconds": seconds, "gain": improvement,
            "decision": "kept" if kept else "rejected",
            "reason": ("faster_beyond_threshold" if kept else
                       "not_faster" if improvement <= 0 else "below_threshold")}


def graft_decision(screen: dict, record: dict | None, minimum_gain: float) -> dict:
    """The controller's decision on a graft, after the screen and its fresh paired series.

    Only the fresh interleaved series decides, as for a final promotion: the graft becomes the
    base when the one-sided 95 % bootstrap lower bound of its median gain over the base reaches
    minimum_gain. The search samples chose the graft for this test, so they never decide alone.
    """
    common = {"rule": GRAFT_RULE, "screen": screen, "minimum_gain": minimum_gain,
              "threshold": minimum_gain, "statistic": "median"}
    if screen["reason"] in _NOT_REMEASURED:
        return {**common, "decision": "rejected", "reason": screen["reason"], "remeasurement": None,
                "base_seconds": screen["base_seconds"], "result_seconds": screen.get("result_seconds"),
                "gain": screen.get("gain")}
    if record is None or record.get("error"):
        return {**common, "decision": "rejected", "reason": "remeasure_unavailable", "remeasurement": record,
                "base_seconds": screen["base_seconds"], "result_seconds": screen.get("result_seconds"),
                "gain": screen.get("gain")}
    base_seconds = median(record["reference_times"])
    if not record["winner_times"]:
        return {**common, "decision": "rejected", "reason": "remeasure_incorrect", "remeasurement": record,
                "base_seconds": base_seconds, "result_seconds": None, "gain": None}
    kept = record["lower_bound"] >= minimum_gain
    return {**common, "decision": "kept" if kept else "rejected",
            "reason": "lower_bound_reaches_minimum_gain" if kept else "lower_bound_below_minimum_gain",
            "remeasurement": record, "base_seconds": base_seconds,
            "result_seconds": median(record["winner_times"]), "gain": record["gain"],
            "lower_bound": record["lower_bound"]}


def _remeasure_graft(controller, epoch: dict, number: int, base: dict, graft: dict) -> dict:
    """A fresh interleaved series of the graft and its current base, in their own worktrees.

    The decision is durable in the step; a resumed finalization is never replayed, so this
    series is never measured twice.
    """
    root, plan = controller.root, {}
    for name, row in (("base", base), ("graft", graft)):
        path = root / "worktrees" / f"graft-e{epoch['id']}-{number}-{name}"
        if not path.exists():
            make_worktree(root / "repo", path, f"graft-check/e{epoch['id']}/{number}/{name}", row["commit"])
        plan[name] = {"id": row["id"], "commit": row["commit"], "worktree": str(path)}
    seed = controller.config["seed"] + epoch["id"] * 1000 + number
    started = time.time()
    try:
        record = controller.evaluator.remeasure(plan["base"], plan["graft"], epoch["id"],
                                                phase="graft", seed=seed)
    except (ForestError, OSError) as exc:
        # A failed measurement changes no score; the base simply stays.
        return {"base_id": base["id"], "graft_id": graft["id"], "seed": seed,
                "error": f"{type(exc).__name__}: {exc}"}
    finally:
        record_timing(controller.db, "graft_remeasure", time.time() - started)
    record = {"base_id": base["id"], "graft_id": graft["id"], "seed": seed, **record}
    if record["winner_times"]:
        record.update(gain=gain(record["reference_times"], record["winner_times"]),
                      lower_bound=gain_lower_bound(record["reference_times"], record["winner_times"],
                                                   seed=seed))
    return record


def _trial_records(db, epoch: int, identity: str | None = None) -> dict:
    """Trials of the epoch as their mission merged with their outcome, like archive rows."""
    query, args = "SELECT id,mission,result FROM trials WHERE epoch=?", [epoch]
    if identity is not None:
        query, args = query + " AND id=?", [*args, identity]
    return {row["id"]: {**json.loads(row["mission"]), **json.loads(row["result"] or "{}")}
            for row in db.rows(query, args)}


def _lineage(records: dict, identity: str) -> set[str]:
    """Programs whose ideas a program contains: its search parents, bases and retained sources."""
    known, pending = set(), [identity]
    while pending:
        current = pending.pop()
        if current not in known:
            known.add(current)
            row = records.get(current, {})
            pending += [link for link in (row.get("parent_id"), row.get("base_source_id"),
                                          *row.get("sources", [])) if link]
    return known


def _program(row: dict) -> dict:
    """A measured program as Mother and the report see it; its code travels as complete files."""
    kind = ("baseline" if row.get("baseline") else "integration" if row["role"] == "G"
            else row.get("kind", "research"))
    return {"id": row["id"], "role": row["role"], "tree_id": row.get("tree_id"), "kind": kind,
            "commit": row["commit"], "seconds": reference_seconds(row), "times": row.get("times", []),
            "hypothesis": (row.get("hypothesis") or "")[:3000],
            "transformations": row.get("transformations", {})}


def _own_effect(row: dict, records: dict, reference: dict, minimum_gain: float) -> dict:
    """A research program's measured effect against the program it started from."""
    own = mission_parent(row, {"epoch": row["epoch"]})
    base = reference if own == reference["id"] else records.get(own, {})
    if base.get("correct") is not True or not positive_number(base.get("mean_seconds")):
        return {"own_base_id": own, "status": "unavailable"}
    verdict = graft_verdict(base, row, minimum_gain)
    effect = ("beneficial" if verdict["gain"] >= verdict["threshold"] else
              "deleterious" if verdict["gain"] <= -verdict["threshold"] else "neutral")
    return {"own_base_id": own, "status": "measured", "own_base_seconds": verdict["base_seconds"],
            "seconds": verdict["result_seconds"], "gain": verdict["gain"],
            "threshold": verdict["threshold"], "effect": effect}


def graft_plan(archive: list[dict], records: dict, reference: dict, minimum_gain: float):
    """The initial base and the frozen candidate queue of best-graft-v1.

    The base is the fastest correct measured program of the research and intermediate
    integrations, by the protocol's center; the reference serves alone when none is valid.
    Candidates: the best program of every other tree, fastest first; then every other correct
    research trial with its effect against its own base, largest gain first, neutral and
    deleterious ideas included so that they are retested on the current base.
    """
    programs = pre_assembly_programs(archive)
    if not programs:
        return reference, []
    base = programs[0]
    others = [row for tree, row in tree_leaders(programs).items() if tree != base["tree_id"]]
    chosen = {base["id"], *(row["id"] for row in others)}

    def entry(row, category):
        return {**_program(row), "category": category,
                "effect_on_own_base": _own_effect(row, records, reference, minimum_gain)}

    ideas = [entry(row, "registry_idea") for row in programs if row["id"] not in chosen
             and row.get("kind", "research") != "intermediate_integration"]
    ideas.sort(key=lambda e: (e["effect_on_own_base"]["status"] != "measured",
                              -e["effect_on_own_base"].get("gain", 0.0), e["seconds"], e["id"]))
    return base, [entry(row, "tree_best") for row in others] + ideas


def _graft_context(merge: dict) -> dict:
    return {"policy": BEST_GRAFT, "step": merge["step"], "max_steps": merge["max_steps"],
            "base": merge["base"], "candidate": merge["candidate"], "acceptance": merge["acceptance"],
            "rule": ("A targeted change of the base, evaluated as a new program. It becomes the next "
                     "base only when a fresh interleaved measurement against the base bounds its gain "
                     "at minimum_gain or more; no source reward is copied."),
            "context_compaction": "codex-cli-automatic"}


def unkept_grafts(db, epoch_id: int) -> set[str]:
    """best-graft-v1 attempts that the loop did not keep, excluded from the confirmation plan.

    Each was judged against its base with the final promotion's test. Five noisier
    confirmation samples must not reopen that verdict: on ROMEO job 852170 a graft rejected
    at a 1.0 % lower bound was confirmed fastest and retained as the final program.
    """
    post = db.get(f"postprocess:{epoch_id}") or {}
    if post.get("integration_policy") != BEST_GRAFT:
        return set()
    return {step["mission_id"] for step in post.get("steps", [])
            if (step.get("verdict") or {}).get("decision") != "kept"}


def _final_base(db, program: dict) -> dict:
    """A measured program as the final G: the exact outcome recorded for it, no Mother turn."""
    row = db.one("SELECT result FROM trials WHERE id=?", (program["id"],))
    return {"mission_id": program["id"], "outcome": json.loads(row["result"])}


def _best_graft(controller, epoch, baseline, state):
    """Greedy targeted grafts on the fastest correct measured program, one candidate per step."""
    db, minimum_gain = controller.db, controller.config["minimum_gain"]
    key = f"postprocess:{epoch['id']}"
    steps = independent_budget.graft_steps(controller.config, len(research_roles(db)))
    records = _trial_records(db, epoch["id"])
    reference = {**_baseline_source(epoch, baseline), "times": baseline.get("times", []),
                 "median_seconds": baseline.get("median_seconds"), "correct": True}
    current, queue = graft_plan(db.archive(epoch["id"]), records, reference, minimum_gain)
    acceptance = {"rule": GRAFT_RULE, "minimum_gain": minimum_gain, "decision": GRAFT_ACCEPTANCE,
                  "statistic": "median", "confidence": 0.95,
                  "screen_statistic": "median" if baseline.get("median_seconds") else "mean"}
    state.update(integration_policy=BEST_GRAFT, context_compaction="codex-cli-automatic",
                 limits=steps, acceptance=acceptance, initial_base_id=current["id"],
                 base_id=current["id"], steps=[], candidate_queue=[
                     {**{field: item[field] for field in ("id", "category", "role", "tree_id", "seconds")},
                      "effect_on_own_base": item["effect_on_own_base"].get("effect")} for item in queue])
    # The final G is the final base: the last kept graft, else the initial measured base. A
    # rejected, failed or interrupted attempt never replaces it, so the mandatory confirmation
    # never goes to a discarded program. Only without any valid research program does the last
    # attempt stay the final G, as for memory-guided-v1.
    final = None if current.get("baseline") else _final_base(db, current)
    state.update(final or {})
    db.set(key, state)
    cursor = 0
    for number in range(1, steps["limit"] + 1):
        # The search closed early enough for the reserved steps: they always run, like an
        # admitted generation. Only the optional steps beyond them need an admission.
        if state["steps"] and number > steps["reserved"]:
            budget = independent_budget.assembly_admission(db)
            if not budget["can_start_round"]:
                state["stop_decision"] = {"action": "finish", "controller_budget_stop": True,
                    "reason": "Remaining time reserved for independent confirmation", **budget}
                db.event("graft_assembly_budget_stop", state["stop_decision"])
                break
        # An idea the current base already descends from is not integrated twice.
        known, skipped, candidate = _lineage(records, current["id"]), [], None
        while candidate is None and cursor < len(queue):
            item, cursor = queue[cursor], cursor + 1
            if item["id"] in known:
                skipped.append(item["id"])
            else:
                candidate = item
        if candidate is None and state["steps"]:
            state["stop_decision"] = {"action": "finish", "skipped_ids": skipped,
                                      "reason": "No remaining candidate outside the current base"}
            break
        # Without any candidate, the first step still makes one targeted change of the base.
        sources = [current, *([records[candidate["id"]]] if candidate else [])]
        # An attempt is recorded as the final G only while no final base exists.
        merge = {"round": number, "pair": 1, "step": number,
                 "final": number == steps["limit"] and final is None, "graft": True,
                 "max_steps": steps["limit"], "base_id": current["id"],
                 "candidate_id": candidate["id"] if candidate else None, "base": _program(current),
                 "candidate": candidate, "skipped_ids": skipped, "acceptance": acceptance}
        mission, outcome, mother = _integrate(controller, epoch, baseline, state, sources=sources, merge=merge)
        if final is None:
            # Without a final base, the last program produced is the final G, even if its fresh
            # measurement then fails.
            state.update(mission_id=mission.id, outcome=outcome, mother=mother)
            db.set(key, state)
        records.update(_trial_records(db, epoch["id"], mission.id))
        screen = graft_verdict(current, outcome, minimum_gain)
        remeasured = (None if screen["reason"] in _NOT_REMEASURED else
                      _remeasure_graft(controller, epoch, number, current, records[mission.id]))
        verdict = graft_decision(screen, remeasured, minimum_gain)
        if verdict["decision"] == "kept":
            current = records[mission.id]
            final = {"mission_id": mission.id, "outcome": outcome, "mother": mother}
        state["steps"][-1].update(verdict=verdict, base_after_id=current["id"])
        # The base only moves on a gain bounded by the fresh paired series.
        state.update(base_id=current["id"], **(final or {}))
        db.set(key, state)
        db.event("mother_graft_integration", state["steps"][-1])


def finalize(controller, epoch: dict, baseline: dict) -> dict:
    """Called under the campaign lock; a claimed finalization is never replayed."""
    db = controller.db
    key = f"postprocess:{epoch['id']}"
    previous = db.get(key)
    if previous is not None:
        if previous["status"] == "started":
            controller.search.recover_pending()
            if previous.get("slot_id"):
                db.settle_tokens(previous["slot_id"], None)
            previous.update(status="interrupted", completed_at=time.time(),
                            error="Finalization was interrupted; model calls are not replayed")
            if previous.get("steps") and previous["steps"][-1]["status"] == "started":
                previous["steps"][-1]["status"] = "interrupted"
            db.set(key, previous)
            db.set("status", previous["search_stop_reason"])
        return previous
    search_status = db.get("status")
    if search_status in {"checkpointed", "running", "ready", "postprocessing"}:
        search_status = "search_closed"
    db.set(f"search_closed:{epoch['id']}", time.time())
    state = {"status": "started", "started_at": time.time(),
             "search_stop_reason": search_status, "budget_phase": "postprocess",
             "mother_required": bool(getattr(controller, "mother_enabled", False)),
             "unlimited_wall_time": True, "unlimited_tokens": unlimited_tokens(controller.config)}
    db.set(key, state)
    db.set("status", "postprocessing")
    controller.evaluator.deadline = None
    controller.backend = wrap_backend(controller.backend, controller.config)
    try:
        if guided(controller.config):
            integrate_memory(controller, epoch, baseline, state)
        elif pairwise_mother(controller.config):
            _pairwise(controller, epoch, baseline, state)
        elif best_graft_mother(controller.config):
            _best_graft(controller, epoch, baseline, state)
        else:
            _, outcome, mother = _integrate(controller, epoch, baseline, state)
            state.update(outcome=outcome, mother=mother)
        state["status"] = "complete"
    except (ForestError, OSError, ValueError) as exc:
        controller.search.recover_pending()
        if state.get("slot_id"):
            db.settle_tokens(state["slot_id"], None)
        state.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        if state.get("steps") and state["steps"][-1]["status"] == "started":
            state["steps"][-1].update(status="failed", error=state["error"])
    state.update(completed_at=time.time())
    state["elapsed_seconds"] = state["completed_at"] - state["started_at"]
    record_timing(db, "postprocess", state["elapsed_seconds"])
    db.set(key, state)
    db.event("postprocess_finished", state)
    db.set("status", search_status if search_status != "postprocessing" else "budget_exhausted")
    return state
