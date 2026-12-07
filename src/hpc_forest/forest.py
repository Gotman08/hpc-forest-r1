"""Model-selected research trees, kept separate from the frozen execution config."""
from __future__ import annotations

import re
import time

from .active_forest import children as active_children
from .active_settings import VERSION, enabled
from .core import ForestError
from .support.budgets import adaptive, finish_started
from .support.protocol import reference_seconds
from .support.validation import require_integer

# Greedy targeted grafts on the fastest measured program (docs/variantes/best-graft-integration-v1.md).
BEST_GRAFT = "best-graft-v1"


def model_selected(config: dict) -> bool:
    return config.get("forest", {}).get("policy", "fixed") == "mother"


def persistent_mother(config: dict) -> bool:
    return model_selected(config) and config["forest"].get("conversation") == "persistent"


def pairwise_mother(config: dict) -> bool:
    return persistent_mother(config) and config["forest"].get("integration") == "pairwise"


def best_graft_mother(config: dict) -> bool:
    return persistent_mother(config) and config["forest"].get("integration") == BEST_GRAFT


def pre_assembly_programs(archive: list[dict]) -> list[dict]:
    """Distinct correct programs measured before the final assembly, fastest first.

    Research trials and intermediate integrations, ordered by the protocol's center; the
    fastest program of each tree_hash stands for its code.
    """
    programs, codes = [], set()
    for row in sorted(archive, key=lambda r: (reference_seconds(r), r["id"])):
        code = row.get("tree_hash") or row["id"]
        if row.get("budget_phase", "search") == "search" and code not in codes:
            programs.append(row)
            codes.add(code)
    return programs


def tree_leaders(programs: list[dict]) -> dict[str, dict]:
    """The first of these programs in every tree: the finalists an assembly has to combine."""
    leaders = {}
    for row in programs:
        leaders.setdefault(row["tree_id"], row)
    return leaders


def forest_plan(db, epoch: int | None = None) -> dict | None:
    return db.get(f"forest_plan:{epoch if epoch is not None else db.get('current_epoch')}")


def research_roles(db, epoch: int | None = None) -> list[str]:
    if not model_selected(db.get("config")):
        return db.get("config")["roles"][:]
    if enabled(db.get("config")):
        return [c["role"] for c in active_children(db, epoch if epoch is not None else db.get("current_epoch"))
                if c.get("kind") != "intermediate_integration"]
    plan = forest_plan(db, epoch)
    return [child["role"] for child in plan["children"]] if plan else []


def assignment(db, role: str, epoch: int) -> dict | None:
    if enabled(db.get("config")):
        return next((child for child in active_children(db, epoch) if child["role"] == role), None)
    plan = forest_plan(db, epoch)
    return next((child for child in plan["children"] if child["role"] == role), None) if plan else None


ROLE_PURPOSE = {
    "A": "memory locality, loop order, data layout and blocking",
    "B": "legal SIMD/vectorization and loop dependencies",
    "C": "OpenMP work sharing, reductions, scheduling and thread granularity",
    "D": "MPI decomposition and communications on the explicitly configured target",
    "E": "GPU kernels and end-to-end transfers on the explicitly configured target",
    "G": "integration of diverse archived transformations; evaluate the full program",
}


def role_goal(role: str, context: dict) -> str:
    child = context.get("research_tree")
    if child is not None:
        if child.get("role") != role or not child.get("objective"):
            raise ForestError("Research objective does not belong to this tree")
        return child["objective"]
    if role not in ROLE_PURPOSE:
        raise ForestError("Research tree has no model-authored objective: " + role)
    return ROLE_PURPOSE[role]


def forest_width(record: dict, session_id: str) -> int:
    children = record.get("children")
    if (record.get("protocol") != "hpc-forest-mother-forest-v1"
            or record.get("session_id") != session_id or record.get("status") != "complete"
            or not isinstance(children, list) or not children
            or type(record.get("parallelism")) is not int or record["parallelism"] != len(children)
            or any(not isinstance(child, dict) or child.get("role") != f"T{index}"
                   for index, child in enumerate(children, 1))):
        raise ForestError("Invalid or unrelated controller research forest")
    extra = record.get("active_control")
    if extra is not None:
        if (not isinstance(extra, dict) or set(extra) != {"version", "control_workers"}
                or extra["version"] != VERSION or type(extra["control_workers"]) is not int
                or not 1 <= extra["control_workers"] <= 4):
            raise ForestError("Invalid declared active control capacity")
    return len(children) + (extra["control_workers"] if extra else 0)


# How Mother prepares the research forest. "complete": investigation, plan, then critique.
# "bounded": one planning turn that may deepen diagnostics itself, then the critique only
# while the Mother budget lasts. ROMEO job 852740 (140 past missions, DeepSeek V4.1 Flash
# at max effort): Mother writes ~100 tokens/s, so her time is her output. Before the first
# tree trial, ablation v5 (90 min) spent a median 22 min: investigation 9.1, plan 7.4,
# critique 4.1. The first value is the default.
MOTHER_PLANNINGS = ("complete", "bounded")
# Bounded planning: share of the mission, counted from its start, before trees should start.
MOTHER_SHARE = 0.10


def mother_planning(config: dict) -> str:
    return config.get("forest", {}).get("mother_planning", MOTHER_PLANNINGS[0])


def mother_budget(db, config: dict) -> dict | None:
    """The bounded Mother's time before research, or None for complete planning."""
    if mother_planning(config) != "bounded":
        return None
    share = config.get("forest", {}).get("mother_share", MOTHER_SHARE)
    started = db.get("started")
    seconds = share * config["budget"]["wall_seconds"]
    start = started if type(started) in {int, float} else time.time()
    return {"share": share, "seconds": round(seconds, 3), "started_at": start, "expires_at": start + seconds}


def validate_forest(config: dict) -> None:
    settings = config.get("forest", {})
    if not isinstance(settings, dict) or settings.get("policy", "fixed") not in {"fixed", "mother"}:
        raise ForestError("forest.policy must be fixed or mother")
    if "statement" in settings and not isinstance(settings["statement"], str):
        raise ForestError("forest.statement must be problem text")
    description = settings.get("target_description", "")
    if not isinstance(description, str) or len(description) > 6000:
        raise ForestError("forest.target_description must be text of at most 6000 characters")
    if "conversation" in settings and (settings["conversation"] != "persistent" or not model_selected(config)):
        raise ForestError("A persistent Mother conversation requires Mother-selected trees")
    if "integration" in settings and (settings["integration"] not in {"pairwise", "memory-guided-v1", BEST_GRAFT}
                                      or not persistent_mother(config)):
        raise ForestError("Best-graft integration requires the persistent Mother conversation"
                          if settings["integration"] == BEST_GRAFT else
                          "Pairwise or memory-guided integration requires the persistent Mother conversation")
    require_integer(settings.get("plan_review_calls", 0), "forest.plan_review_calls", minimum=0, maximum=32)
    if settings.get("mother_planning", MOTHER_PLANNINGS[0]) not in MOTHER_PLANNINGS:
        raise ForestError("forest.mother_planning must be complete or bounded")
    share = settings.get("mother_share", MOTHER_SHARE)
    if type(share) not in {int, float} or not 0 < share <= 1:
        raise ForestError("forest.mother_share must be greater than 0 and at most 1")
    if settings.get("mother_planning", MOTHER_PLANNINGS[0]) == "bounded" and not persistent_mother(config):
        raise ForestError("Bounded Mother planning requires the persistent Mother conversation")
    if settings.get("plan_review_calls", 0) and not persistent_mother(config):
        raise ForestError("Plan review requires persistent Mother")
    if model_selected(config):
        if persistent_mother(config) and config["schedule"]["integrations_per_cycle"] != 0:
            raise ForestError("Persistent Mother assembles once after research; no G-to-research cycles")
        if (config["method"] not in {"H", "H-no-feedback"}
                or config.get("binary_tree", {}).get("enabled")):
            raise ForestError("Mother-selected trees require separate AB-MCTS research trees")
        if config["backend"] != "codex" or config["codex"].get("transport") != "codex-mailbox":
            raise ForestError("Mother-selected trees require the structured Codex mailbox transport")
        identity = config["codex"]
        if (any(not isinstance(identity.get(key), str) or not identity[key].strip()
                for key in ("model", "reasoning_effort", "mailbox_dir"))
                or not isinstance(identity.get("session_id"), str)
                or not re.fullmatch(r"[a-f0-9]{32}", identity["session_id"])):
            raise ForestError("Mother-selected trees need an explicit model identity, session and mailbox")
        if (not adaptive(config) or not finish_started(config)
                or config.get("completion", {}).get("confirm_final_g") is not True
                or config["budget"]["tokens"] is not None
                or config["budget"]["search_slots"] is not None
                or config["schedule"]["cycles"] is not None or config["budget"]["max_depth"] != 0):
            raise ForestError("Mother-selected trees require adaptive duration and unlimited tokens, slots and cycles")
