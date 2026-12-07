"""Campaign configuration: DEFAULT, the legacy defaults of finite profiles, and validation.

config_from_data merges a supplied configuration over DEFAULT, after giving a finite legacy
profile its historical lifecycle. validate keeps the historical order of the checks, so the
first violation decides the message: config_schema holds the per-field constraints and the
cross-field conditions whose message falls among them, the other cross-field rules are stages
here, and several sections are checked by their own modules.
"""
from __future__ import annotations

import copy
import json
import re
import sys
import tomllib
from pathlib import Path

from hpc_forest.memory.contract import validate_settings as validate_memory

from .adaptive_budget import validate_adaptive
from .compatibility import require_current
from .config_schema import REPEAT, check, check_budget
from .core import ForestError
from .forest import persistent_mother, validate_forest
from .model_policy import EFFORT, MODEL, generator_pool, require_identity
from .model_skills import validate_settings as validate_skills
from .source_guard import DEFAULT_SETTINGS as SOURCE_GUARD
from .source_guard import settings as validate_source_guard
from .submission import validate_submission
from .support.budgets import (
    FINISH_STARTED,
    NATIVE_TOKEN_CEILING,
    adaptive,
    finish_started,
    unlimited_tokens,
)
from .support.protocol import CURRENT as PROTOCOL_VERSION
from .support.validation import require_integer

# Every campaign seed stays far below 2**31: the code adds small epoch and tree offsets.
MAX_SEED = 1_000_000_000

DEFAULT = {
    "problem": "matmul",
    "method": "H",
    "backend": "recipe",
    "seed": 23,
    "binary_tree": {"enabled": False},
    "forest": {"policy": "fixed"},
    "completion": {"policy": FINISH_STARTED, "postprocess_tokens": None,
                   "reserve_policy": "adaptive", "confirm_final_g": True},
    "roles": ["A", "B", "C"],
    "budget": {
        "search_slots": None,
        "confirmation_slots": 3,
        "wall_seconds": 3600,
        "tokens": None,
        "mission_tokens": None,
        "max_workers": 3,
        "max_depth": 0,  # Zero disables only the depth cap.
        "generation_seconds": 180,
        "infrastructure_retries": 1,
        # Protocol 2: consecutive infrastructure failures that stop the search.
        "infrastructure_breaker": 3,
        "confirmation_seconds": 180,
    },
    "schedule": {"cycles": None, "trials_per_role_per_cycle": 2, "integrations_per_cycle": 2},
    "protocol": {
        # New campaigns use evaluation protocol 2; a frozen configuration
        # without a version keeps the historical protocol 1.
        "version": PROTOCOL_VERSION,
        "build": ["{python}", "{trusted}/build.py", "{worktree}", "{build}"],
        "check": ["{python}", "{trusted}/check.py", "{binary}", "{phase}"],
        "benchmark": ["{binary}", "256", "17", "4"],
        "repetitions": 3,
        "confirmation_repetitions": 5,
        # Protocol 2: fresh interleaved pairs for a search candidate claiming minimum_gain.
        "search_remeasure": 3,
        "warmups": 1,
        "timeout_seconds": 30,
        "build_timeout_seconds": 120,
        "environment": {"OMP_NUM_THREADS": "2", "OMP_DYNAMIC": "FALSE", "OMP_PROC_BIND": "TRUE"},
    },
    "codex": {"executable": "codex", "model": MODEL, "reasoning_effort": EFFORT},
    "ollama": {
        "base_url": "http://127.0.0.1:11434",
        "model": "qwen2.5-coder:7b",
        "temperature": 0.0,
        "context_tokens": 8192,
        "max_output_tokens": 4096,
        "num_threads": 4,
    },
    "minimum_gain": 0.03,
    "harness": {"enabled": False, "max_attempts": 2, "call_token_ceiling": None,
                "research": {"enabled": False, "corpus": None, "corpus_sha256": None,
                             "allowed_hosts": []}},
    # New campaigns read candidate code, time and memory; a frozen configuration
    # without this key keeps its historical semantics (source_guard.settings).
    "source_guard": copy.deepcopy(SOURCE_GUARD),
}


def _merge(base, changes):
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value


def load_config(path: Path | None = None) -> dict:
    if path:
        with path.open("rb") as stream:
            changes = json.load(stream) if path.suffix == ".json" else tomllib.load(stream)
        return config_from_data(changes)
    return config_from_data({})


def config_from_data(changes: dict) -> dict:
    """Apply explicit legacy defaults identically for file reads and migration."""
    config = copy.deepcopy(DEFAULT)
    if changes:
        # A supplied finite legacy profile keeps its original lifecycle. Only
        # new duration profiles inherit adaptive completion from DEFAULT.
        if (changes.get("completion", {}).get("reserve_policy") != "adaptive"
                and (changes.get("budget", {}).get("search_slots") is not None
                     or changes.get("schedule", {}).get("cycles") is not None
                     or changes.get("completion", {}).get("policy") == "hard"
                     or changes.get("budget", {}).get("tokens") is not None)):
            config["completion"] = {"policy": FINISH_STARTED, "postprocess_tokens": None}
            config["budget"].update(search_slots=39, max_depth=6)
            config["schedule"].update(cycles=2)
        _merge(config, changes)
    validate(config)
    return config


def validate(c: dict) -> None:
    """Historical order: the first violation decides the message (see config_schema)."""
    from .execution_validation import requirements

    requirements(c.get("execution_validation"))
    from hpc_forest.search.policy import settings as search_settings

    search_settings(c)  # Also owns binary_tree.enabled.
    from .evolution_archive import settings as evolution_settings

    evolution_settings(c)
    require_current(c)
    check(c, "config", "codex")
    _generators(c)
    validate_memory(c)
    from .diagnostics_contract import validate as validate_investigation

    validate_investigation(c)
    validate_submission(c)
    _skills(c)
    check(c, "completion")
    validate_adaptive(c)
    _completion(c)
    _binary_method(c)
    validate_forest(c)
    from .active_contract import validate_settings as validate_active

    validate_active(c)
    _harness(c)
    validate_source_guard(c)
    check(c, "problem", "method", "backend")
    _ollama(c)
    check(c, "roles", "budget")
    check_budget(c["budget"])
    check(c, "limits")
    _confirmation_window(c)
    check(c, "protocol", "schedule")
    _integrations(c)
    check(c, "commands", "minimum_gain")
    require_integer(c.get("seed"), "seed", maximum=MAX_SEED)


def _generators(c: dict) -> None:
    codex = c.get("codex", {})
    if "generator_pool" in codex:
        generator_pool(codex)
        if codex["generator_pool"] and (
            c["backend"] != "codex" or c.get("binary_tree", {}).get("enabled")
        ):
            raise ForestError(
                "Mixed generators require the Codex backend and a non-binary search policy")
    if c.get("backend") == "codex":
        require_identity(c.get("codex", {}))


def _skills(c: dict) -> None:
    validate_skills(c.get("skills"))
    if (c.get("skills") or {}).get("enabled") and (
        c["backend"] != "codex" or c["codex"].get("transport") != "codex-mailbox"
    ):
        raise ForestError("Project skills require the structured Codex mailbox backend")


def _completion(c: dict) -> None:
    completion = c.get("completion", {})
    if adaptive(c) and (not finish_started(c) or not unlimited_tokens(c)):
        raise ForestError("Adaptive completion requires finish-started and budget.tokens=null")
    if completion.get("confirm_final_g") and not finish_started(c):
        raise ForestError("Final G confirmation requires finish-started")
    post_tokens = completion.get("postprocess_tokens")
    if post_tokens is not None:
        require_integer(post_tokens, "completion.postprocess_tokens", minimum=1)
        if not unlimited_tokens(c) and post_tokens < (
            (c["budget"]["mission_tokens"] or 0) + NATIVE_TOKEN_CEILING
        ):
            raise ForestError(
                "Reserve one Mother call and one complete G mission for postprocessing")


def _binary_method(c: dict) -> None:
    if c.get("binary_tree", {}).get("enabled") and c["method"] not in {"H", "H-no-feedback"}:
        raise ForestError("Binary search requires separate H trees, without enumeration")


def _harness(c: dict) -> None:
    harness = c.get("harness", {})
    # Only enabled=True reaches the recipe rule, which precedes the schema's max_attempts.
    if isinstance(harness, dict) and harness.get("enabled") is True and c["backend"] == "recipe":
        raise ForestError("The node harness expects a model backend, not the recipe demonstration")
    check(c, "harness")
    if not harness.get("enabled"):
        return  # Research settings are read only by an enabled harness.
    if not unlimited_tokens(c):
        require_integer(harness.get("call_token_ceiling"), "harness.call_token_ceiling", minimum=1)
        require_integer(c["budget"]["mission_tokens"], "budget.mission_tokens", minimum=1)
        if c["budget"]["mission_tokens"] < harness["max_attempts"] * harness["call_token_ceiling"]:
            raise ForestError("Reserve all possible harness calls inside mission_tokens")
    check(c, "research")
    _research(c, harness.get("research", {}))


def _research(c: dict, research: dict) -> None:
    if not research.get("enabled"):
        return
    corpus, sha = research.get("corpus"), research.get("corpus_sha256")
    if corpus and not (isinstance(corpus, str) and isinstance(sha, str)
                       and re.fullmatch(r"[a-f0-9]{64}", sha)):
        raise ForestError("Pin the documentation corpus with a SHA-256")
    if not corpus and not research.get("allowed_hosts", []):
        raise ForestError("Mixed research needs a pinned corpus or public hosts")
    if c["backend"] not in {"ollama", "codex"}:
        raise ForestError("This research contract needs a structured model backend")
    if c["backend"] == "codex" and c["codex"].get("transport") != "codex-mailbox":
        raise ForestError("Mixed Codex research requires the structured mailbox transport")


def _ollama(c: dict) -> None:
    if c["backend"] != "ollama":
        return
    from .ollama_backend import local_url

    local_url(c["ollama"]["base_url"])
    check(c, "ollama")
    settings = c["ollama"]
    try:  # The historical comparison, kept out of the schema; incomparable values fail.
        in_range = 0 <= settings.get("temperature") <= 2
    except TypeError:
        in_range = False
    if not in_range:
        raise ForestError("ollama.temperature must be in [0,2]")
    if type(settings.get("repeat_penalty")) is int:
        float(settings["repeat_penalty"])  # Keeps the historical OverflowError beyond floats.
    check(c, "sampling")
    if settings.get("repeat_last_n", 64) > settings["context_tokens"]:
        raise ForestError(REPEAT)


def _confirmation_window(c: dict) -> None:
    if not adaptive(c) and c["budget"]["confirmation_seconds"] >= c["budget"]["wall_seconds"]:
        raise ForestError("Reserve less confirmation time than the full wall budget")


def _integrations(c: dict) -> None:
    if not persistent_mother(c):
        require_integer(c["schedule"]["integrations_per_cycle"],
                        "schedule.integrations_per_cycle", minimum=1)


def python_command() -> str:
    return sys.executable
