"""Configuration validation: historical messages, first-violation order and accepted shapes."""
import functools
import json
import math
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from hpc_forest.compatibility import RETIREMENT_MESSAGE
from hpc_forest.config import load_config, validate
from hpc_forest.config_schema import BUDGET, PARTS, POSITIVE, check, check_budget
from hpc_forest.core import ForestError, InfrastructureError
from hpc_forest.model_policy import EFFORT, MODEL

CONFIGS = Path(__file__).resolve().parents[1] / "configs"
HOSTS = "Research hosts must be explicit lowercase DNS names"
ROLES = "roles must be a nonempty subset of A..E"
RECIPE = "The node harness expects a model backend, not the recipe demonstration"
REPEAT = "ollama.repeat_last_n must be an integer in [-1,context_tokens]"
TARGET = "forest.target_description must be text of at most 6000 characters"
POOL = [{"model": MODEL, "reasoning_effort": EFFORT},
        {"model": "gpt-6.1-sol", "reasoning_effort": "max"}]
DELETE = object()


def variant(config, name, tmp_path):
    """hard: the conftest config; ollama, harness and research add one layer each."""
    if name == "mother":
        config = load_config()
        config.update(backend="codex", forest={"policy": "mother", "conversation": "persistent"})
        config["codex"].update(transport="codex-mailbox", session_id="a" * 32,
                               mailbox_dir=str(tmp_path / "mailbox"))
        config["schedule"]["integrations_per_cycle"] = 0
    if name in {"ollama", "harness", "research"}:
        config["backend"] = "ollama"
    if name in {"harness", "research"}:
        config["harness"].update(enabled=True, max_attempts=1)
    if name == "research":
        config["harness"]["research"].update(enabled=True, allowed_hosts=["gcc.gnu.org"])
    return config


def edit(config, changes):
    for path, value in changes.items():
        *parents, key = path.split(".")
        node = config
        for name in parents:
            node = node[name]
        if value is DELETE:
            del node[key]
        else:
            node[key] = value
    return config


def failure(config):
    with pytest.raises(ForestError) as caught:
        validate(config)
    return type(caught.value), str(caught.value)


MESSAGES = [
    ("hard", {"codex": None}, "codex must be an object"),
    ("hard", {"codex.generator_pool": POOL},
     "Mixed generators require the Codex backend and a non-binary search policy"),
    ("hard", {"completion.policy": "soft"}, "completion.policy must be hard or finish-started"),
    ("hard", {"completion.reserve_policy": "adaptive"},
     "Adaptive completion requires finish-started and budget.tokens=null"),
    ("hard", {"completion.confirm_final_g": True}, "Final G confirmation requires finish-started"),
    ("hard", {"completion.postprocess_tokens": 0},
     "completion.postprocess_tokens is outside its allowed range"),
    ("hard", {"completion.postprocess_tokens": 5},
     "Reserve one Mother call and one complete G mission for postprocessing"),
    ("hard", {"binary_tree.enabled": True, "method": "U"},
     "Binary search requires separate H trees, without enumeration"),
    ("hard", {"harness.enabled": "yes"}, "harness.enabled must be a boolean"),
    ("hard", {"harness.enabled": True}, RECIPE),
    ("harness", {"harness.max_attempts": 5}, "harness.max_attempts must be an integer in [1,4]"),
    ("harness", {"harness.max_attempts": DELETE},
     "harness.max_attempts must be an integer in [1,4]"),
    ("harness", {"harness.call_token_ceiling": None},
     "harness.call_token_ceiling must be an integer"),
    ("harness", {"harness.max_attempts": 2},
     "Reserve all possible harness calls inside mission_tokens"),
    ("harness", {"harness.research": {"enabled": 1}}, "harness.research.enabled must be a boolean"),
    ("research", {"harness.research.allowed_hosts": ["GCC.org"]}, HOSTS),
    ("research", {"harness.research.allowed_hosts": ["gcc.gnu.org"] * 21}, HOSTS),
    ("research", {"harness.research.allowed_hosts": "gcc.gnu.org"}, HOSTS),
    ("research", {"harness.research.corpus": "docs.json", "harness.research.corpus_sha256": "x"},
     "Pin the documentation corpus with a SHA-256"),
    ("harness", {"harness.research": {"enabled": True}},
     "Mixed research needs a pinned corpus or public hosts"),
    ("research", {"backend": "x"}, "This research contract needs a structured model backend"),
    ("research", {"backend": "codex", "codex.transport": "direct"},
     "Mixed Codex research requires the structured mailbox transport"),
    ("hard", {"problem": "bad id"}, "problem must be a short alphanumeric identifier"),
    ("hard", {"problem": "matmul\n"}, "problem must be a short alphanumeric identifier"),
    ("hard", {"problem": "m" * 65}, "problem must be a short alphanumeric identifier"),
    ("hard", {"method": "X"}, "Unknown search method"),
    ("hard", {"backend": "x"}, "Unknown generation backend"),
    ("ollama", {"ollama.model": ""}, "An explicit installed local model is required"),
    ("ollama", {"ollama.num_threads": 0}, "ollama.num_threads must be a positive integer"),
    ("ollama", {"ollama.context_tokens": 1.0}, "ollama.context_tokens must be a positive integer"),
    ("ollama", {"ollama.temperature": 3}, "ollama.temperature must be in [0,2]"),
    ("ollama", {"ollama.temperature": math.nan}, "ollama.temperature must be in [0,2]"),
    ("ollama", {"ollama.repeat_penalty": 0}, "ollama.repeat_penalty must be finite in (0,2]"),
    ("ollama", {"ollama.repeat_penalty": math.inf},
     "ollama.repeat_penalty must be finite in (0,2]"),
    ("ollama", {"ollama.repeat_last_n": 10**6}, REPEAT),
    ("ollama", {"ollama.repeat_last_n": -2}, REPEAT),
    ("ollama", {"ollama.context_tokens": 32}, REPEAT),  # The default repeat_last_n is 64.
    ("hard", {"roles": []}, ROLES),
    ("hard", {"roles": ["A", "F"]}, ROLES),
    ("hard", {"roles": ["A", "A"]}, "Duplicate roles"),
    ("hard", {"roles": ["A", "D"]}, "Recipe demonstration supports A/B/C only; use Codex for D/E"),
    ("hard", {"budget.wall_seconds": "1h"}, "budget.wall_seconds must be a finite number"),
    ("hard", {"budget.wall_seconds": math.inf}, "budget.wall_seconds must be a finite number"),
    ("hard", {"budget.wall_seconds": 0}, "budget.wall_seconds must be positive"),
    ("hard", {"budget.tokens": True}, "budget.tokens must be a finite number"),
    ("hard", {"budget.infrastructure_breaker": 0},
     "budget.infrastructure_breaker is outside its allowed range"),
    ("hard", {"budget.max_depth": -1}, "budget.max_depth is outside its allowed range"),
    ("hard", {"budget.max_depth": 1.5}, "budget.max_depth must be an integer"),
    ("hard", {"budget.search_slots": 1.5}, "budget.search_slots must be an integer"),
    ("hard", {"budget.confirmation_slots": 2.5}, "budget.confirmation_slots must be an integer"),
    ("hard", {"budget.mission_tokens": None}, "budget.mission_tokens must be an integer"),
    ("hard", {"budget.max_workers": 5},
     "Initial controller supports at most four generation workers"),
    ("hard", {"budget.confirmation_seconds": 600},
     "Reserve less confirmation time than the full wall budget"),
    ("hard", {"protocol.timeout_seconds": 0}, "protocol.timeout_seconds must be positive"),
    ("hard", {"protocol.build_timeout_seconds": "2m"},
     "protocol.build_timeout_seconds must be a finite number"),
    ("hard", {"protocol.repetitions": 0}, "protocol.repetitions is outside its allowed range"),
    ("hard", {"protocol.warmups": -1}, "protocol.warmups is outside its allowed range"),
    ("hard", {"protocol.version": 3}, "protocol.version must be 1 or 2"),
    ("hard", {"protocol.version": 2.0}, "protocol.version must be 1 or 2"),
    ("hard", {"protocol.benchmark_verify": []},
     "protocol.benchmark_verify must be a nonempty argument array"),
    ("hard", {"method": "H-enumeration", "schedule.cycles": None},
     "Enumeration needs a finite cycle count"),
    ("hard", {"schedule.cycles": 0}, "schedule.cycles is outside its allowed range"),
    ("hard", {"schedule.trials_per_role_per_cycle": 1.0},
     "schedule.trials_per_role_per_cycle must be an integer"),
    ("hard", {"schedule.integrations_per_cycle": 0},
     "schedule.integrations_per_cycle is outside its allowed range"),
    ("mother", {"schedule.integrations_per_cycle": 0.0},
     "schedule.integrations_per_cycle must be an integer"),
    ("hard", {"forest.target_description": "x" * 6001}, TARGET),
    ("mother", {"forest.target_description": "x" * 6001}, TARGET),
    ("hard", {"forest.target_description": None}, TARGET),
    ("mother", {"forest.target_description": ["EPYC 7713"]}, TARGET),
    ("hard", {"protocol.build": []}, "protocol.build must be a nonempty argument array"),
    ("hard", {"protocol.benchmark": ["{binary}", 96]},
     "protocol.benchmark must be a nonempty argument array"),
    ("hard", {"minimum_gain": 1}, "minimum_gain must be in [0, 1)"),
    ("hard", {"minimum_gain": math.nan}, "minimum_gain must be a finite number"),
]


@pytest.mark.parametrize("name,changes,message", MESSAGES)
def test_historical_message(config, tmp_path, name, changes, message):
    assert failure(edit(variant(config, name, tmp_path), changes)) == (ForestError, message)


def test_ollama_endpoint_stays_an_infrastructure_error(config, tmp_path):
    config = edit(variant(config, "ollama", tmp_path),
                  {"ollama.base_url": "http://example.com", "ollama.model": ""})
    message = "Ollama must use an explicit loopback HTTP endpoint on the execution node"
    assert failure(config) == (InfrastructureError, message)


@pytest.mark.parametrize("key,value", [
    ("infrastructure_retries", 1.5), ("infrastructure_retries", 4), ("infrastructure_retries", -1),
    ("extra", -1), ("extra", "x")])
def test_budget_values_are_rejected_with_their_name(config, key, value):
    config["budget"][key] = value
    with pytest.raises(ForestError, match=key):
        validate(config)


ORDER = [
    ("hard", {"harness.enabled": True, "harness.max_attempts": 9}, RECIPE),
    ("hard", {"budget.search_slots": 1.5, "budget.wall_seconds": -1},
     "budget.wall_seconds must be positive"),
    ("hard", {"budget.wall_seconds": 0, "budget.generation_seconds": 0},
     "budget.wall_seconds must be positive"),
    ("hard", {"budget.infrastructure_breaker": 0, "budget.max_depth": -1},
     "budget.infrastructure_breaker is outside its allowed range"),
    ("hard", {"budget.max_workers": 5, "budget.mission_tokens": None},
     "budget.mission_tokens must be an integer"),
    ("hard", {"budget.max_depth": -1, "budget.max_workers": 5},
     "budget.max_depth is outside its allowed range"),
    ("hard", {"budget.max_depth": -1, "budget.search_slots": 1.5},
     "budget.max_depth is outside its allowed range"),
    ("hard", {"budget.search_slots": 1.5, "budget.confirmation_slots": 2.5},
     "budget.search_slots must be an integer"),
    ("hard", {"budget.confirmation_slots": 2.5, "budget.max_workers": 1.5},
     "budget.confirmation_slots must be an integer"),
    ("hard", {"budget.max_workers": 1.5, "budget.tokens": 1.5},
     "budget.max_workers must be an integer"),
    ("hard", {"budget.tokens": 1.5, "budget.mission_tokens": 2.5}, "budget.tokens must be an integer"),
    ("hard", {"budget.confirmation_seconds": 600, "protocol.build": []},
     "Reserve less confirmation time than the full wall budget"),
    ("hard", {"advisor": {}, "problem": "bad id"}, RETIREMENT_MESSAGE),
    ("hard", {"codex": None, "backend": "codex"}, "codex must be an object"),
    ("hard", {"completion.policy": "soft", "harness.enabled": "yes"},
     "completion.policy must be hard or finish-started"),
    ("harness", {"harness.max_attempts": 9, "harness.research": {"enabled": 1}},
     "harness.max_attempts must be an integer in [1,4]"),
    ("research", {"harness.research.allowed_hosts": ["GCC.org"], "harness.research.corpus": "x"},
     HOSTS),
    ("research", {"harness.research.enabled": "yes", "problem": "bad id"},
     "harness.research.enabled must be a boolean"),
    ("hard", {"problem": "bad id", "method": "X", "backend": "x"},
     "problem must be a short alphanumeric identifier"),
    ("hard", {"method": "X", "backend": "x"}, "Unknown search method"),
    ("ollama", {"ollama.model": "", "ollama.num_threads": 0},
     "An explicit installed local model is required"),
    ("ollama", {"ollama.context_tokens": 0, "ollama.num_threads": 0},
     "ollama.context_tokens must be a positive integer"),
    ("ollama", {"ollama.model": "", "ollama.context_tokens": 0},
     "An explicit installed local model is required"),
    ("ollama", {"ollama.context_tokens": 0, "ollama.max_output_tokens": 0},
     "ollama.context_tokens must be a positive integer"),
    ("ollama", {"ollama.max_output_tokens": 0, "ollama.num_threads": 0},
     "ollama.max_output_tokens must be a positive integer"),
    ("ollama", {"ollama.num_threads": 0, "ollama.temperature": 3},
     "ollama.num_threads must be a positive integer"),
    ("ollama", {"ollama.temperature": 3, "ollama.repeat_penalty": 0},
     "ollama.temperature must be in [0,2]"),
    ("ollama", {"ollama.repeat_penalty": 0, "ollama.repeat_last_n": -2},
     "ollama.repeat_penalty must be finite in (0,2]"),
    ("ollama", {"ollama.repeat_last_n": -2, "roles": []}, REPEAT),
    ("hard", {"roles": ["A", "A", "D"]}, "Duplicate roles"),
    ("hard", {"roles": ["F", "F"]}, ROLES),
    ("hard", {"roles": ["D"], "budget.wall_seconds": 0},
     "Recipe demonstration supports A/B/C only; use Codex for D/E"),
    ("hard", {"protocol.timeout_seconds": 0, "protocol.warmups": -1},
     "protocol.timeout_seconds must be positive"),
    ("hard", {"protocol.timeout_seconds": 0, "protocol.build_timeout_seconds": 0},
     "protocol.timeout_seconds must be positive"),
    ("hard", {"protocol.build_timeout_seconds": 0, "protocol.repetitions": 0},
     "protocol.build_timeout_seconds must be positive"),
    ("hard", {"protocol.repetitions": 0, "protocol.confirmation_repetitions": 0},
     "protocol.repetitions is outside its allowed range"),
    ("hard", {"protocol.confirmation_repetitions": 0, "protocol.warmups": -1},
     "protocol.confirmation_repetitions is outside its allowed range"),
    ("hard", {"protocol.warmups": -1, "protocol.version": 3},
     "protocol.warmups is outside its allowed range"),
    ("hard", {"protocol.version": 3, "protocol.benchmark_verify": []},
     "protocol.version must be 1 or 2"),
    ("hard", {"protocol.benchmark_verify": [], "schedule.cycles": 0},
     "protocol.benchmark_verify must be a nonempty argument array"),
    ("hard", {"method": "H-enumeration", "schedule.cycles": None,
              "schedule.trials_per_role_per_cycle": 0}, "Enumeration needs a finite cycle count"),
    ("hard", {"method": "H-enumeration", "schedule.cycles": 1.5}, "schedule.cycles must be an integer"),
    ("hard", {"schedule.cycles": 0, "schedule.trials_per_role_per_cycle": 0},
     "schedule.cycles is outside its allowed range"),
    ("hard", {"schedule.trials_per_role_per_cycle": 0, "schedule.integrations_per_cycle": -1},
     "schedule.trials_per_role_per_cycle is outside its allowed range"),
    ("hard", {"schedule.cycles": 0, "protocol.build": []},
     "schedule.cycles is outside its allowed range"),
    ("hard", {"schedule.integrations_per_cycle": 0, "protocol.check": []},
     "schedule.integrations_per_cycle is outside its allowed range"),
    ("hard", {"protocol.build": [], "protocol.check": []},
     "protocol.build must be a nonempty argument array"),
    ("hard", {"protocol.check": [], "protocol.benchmark": []},
     "protocol.check must be a nonempty argument array"),
    ("hard", {"protocol.check": [], "minimum_gain": 1},
     "protocol.check must be a nonempty argument array"),
    # A failing field reports before a later missing one.
    ("ollama", {"ollama.model": "", "ollama.num_threads": DELETE},
     "An explicit installed local model is required"),
    ("hard", {"budget.max_depth": -1, "budget.mission_tokens": DELETE},
     "budget.max_depth is outside its allowed range"),
    ("hard", {"protocol.timeout_seconds": 0, "protocol.warmups": DELETE},
     "protocol.timeout_seconds must be positive"),
    ("hard", {"schedule.trials_per_role_per_cycle": 0, "schedule.integrations_per_cycle": DELETE},
     "schedule.trials_per_role_per_cycle is outside its allowed range"),
    ("hard", {"protocol.build": [], "protocol.benchmark": DELETE},
     "protocol.build must be a nonempty argument array"),
]


@pytest.mark.parametrize("name,changes,message", ORDER)
def test_first_violation_order(config, tmp_path, name, changes, message):
    assert failure(edit(variant(config, name, tmp_path), changes))[1] == message


# Inside one field the type comes first, then finiteness, then the range. Messages are
# compared by their end, which leaves the infrastructure_retries prefix open.
FIELD_ORDER = [
    *[(f"budget.{key}", 0.5, f"budget.{key} must be an integer") for key in (
        "search_slots", "confirmation_slots", "max_workers", "tokens", "mission_tokens",
        "infrastructure_breaker")],
    *[(f"budget.{key}", -math.inf, f"budget.{key} must be a finite number")
      for key in ("wall_seconds", "search_slots", "tokens", "mission_tokens")],
    ("budget.max_depth", -1.5, "budget.max_depth must be an integer"),
    ("budget.infrastructure_retries", -1.5, "infrastructure_retries must be an integer"),
    *[(f"protocol.{key}", -math.inf, f"protocol.{key} must be a finite number")
      for key in ("timeout_seconds", "build_timeout_seconds")],
    *[(f"protocol.{key}", 0.5, f"protocol.{key} must be an integer")
      for key in ("repetitions", "confirmation_repetitions")],
    ("protocol.warmups", -1.5, "protocol.warmups must be an integer"),
    *[(f"schedule.{key}", 0.5, f"schedule.{key} must be an integer")
      for key in ("cycles", "trials_per_role_per_cycle")],
    ("schedule.integrations_per_cycle", -1.5, "schedule.integrations_per_cycle must be an integer"),
    ("minimum_gain", math.inf, "minimum_gain must be a finite number"),
]


@pytest.mark.parametrize("path,value,message", FIELD_ORDER)
def test_a_field_reports_its_type_before_its_range(config, path, value, message):
    assert failure(edit(config, {path: value}))[1].endswith(message)


ACCEPTED = [
    ("ollama", {"ollama.repeat_last_n": -1}),
    ("ollama", {"ollama.repeat_last_n": 8192}),
    ("ollama", {"ollama.temperature": 2, "ollama.repeat_penalty": 2}),
    ("research", {"harness.research.corpus": "docs.json",
                  "harness.research.corpus_sha256": "0" * 64}),
    ("hard", {"completion.token_policy": "observe-only"}),
    ("hard", {"protocol.version": DELETE, "budget.infrastructure_breaker": DELETE}),
    ("hard", {"target_id": "local:fixture", "app_protocol": {"binary": "app"},
              "compiler": {"path": "gcc", "sha256": "0" * 64, "flavor": "gcc-compatible"}}),
    ("hard", {"budget.search_slots": None, "budget.tokens": None, "budget.mission_tokens": None}),
    ("hard", {"protocol.benchmark_verify": ["{binary}", "8"]}),
    ("mother", {}),
    ("hard", {"forest.target_description": ""}),
    ("hard", {"forest.target_description": "x" * 6000}),
    ("mother", {"forest.target_description": "EPYC 7713, 2 x 64 cores; measured on EPYC 9654"}),
    # An empty corpus is no corpus, and a section without "enabled" is disabled.
    ("research", {"harness.research.corpus": ""}),
    ("ollama", {"harness.enabled": DELETE, "harness.max_attempts": 9}),
    ("harness", {"harness.research.enabled": DELETE, "harness.research.allowed_hosts": ["GCC.org"]}),
]


@pytest.mark.parametrize("name,changes", ACCEPTED)
def test_supported_values_remain_accepted(config, tmp_path, name, changes):
    validate(edit(variant(config, name, tmp_path), changes))


def test_disabled_harness_does_not_validate_its_research(config):
    # Research belongs to the node harness; switching the harness off leaves it inert.
    config["harness"]["research"].update(enabled=True, allowed_hosts=["gcc.gnu.org"])
    validate(config)
    config["harness"]["enabled"] = True
    with pytest.raises(ForestError, match="recipe demonstration"):
        validate(config)


@pytest.mark.parametrize("name", ["hard", "ollama"])
@pytest.mark.parametrize("research", [
    None, [], "x", {"enabled": "yes"}, {"enabled": True},
    {"enabled": True, "allowed_hosts": "gcc.gnu.org"}, {"enabled": True, "allowed_hosts": ["GCC.org"]},
    {"enabled": True, "corpus": "docs.json", "corpus_sha256": "bad"}])
def test_disabled_harness_leaves_any_research_section_unread(config, tmp_path, name, research):
    validate(edit(variant(config, name, tmp_path), {"harness.research": research}))


@pytest.mark.parametrize("path", sorted(CONFIGS.glob("*.toml")), ids=lambda path: path.name)
def test_shipped_configs_load(path):
    validate(load_config(path))


DEEP = functools.reduce(lambda inner, _: [inner], range(5000), [])


@pytest.mark.parametrize("changes,message", [
    ({"budget.wall_seconds": 10**5000}, "budget.wall_seconds must be a finite number"),
    ({"budget.max_depth": -10**5000}, "budget.max_depth is outside its allowed range"),
    ({"harness.enabled": 10**5000}, "harness.enabled must be a boolean"),
    ({"protocol.version": 10**5000}, "protocol.version must be 1 or 2"),
    ({"roles": [10**5000]}, ROLES),
    ({"roles": [DEEP]}, ROLES),
    ({"minimum_gain": -10**5000}, "minimum_gain must be a finite number"),
])
def test_unprintable_values_keep_their_message(config, changes, message):
    with pytest.raises(ForestError) as caught:
        validate(edit(config, changes))
    assert str(caught.value) == message and caught.value.__context__ is None


SCHEMAS = {**PARTS, **{f"budget.{key}": schema for key, schema in BUDGET.items()},
           "budget.*": POSITIVE}
REPORTING = {"type", "enum", "const", "pattern", "format", "minimum", "maximum", "exclusiveMinimum",
             "exclusiveMaximum", "minLength", "minItems", "maxItems", "uniqueItems", "not", "anyOf",
             "oneOf"}
KEYWORDS = REPORTING | {"x-message", "properties", "required", "allOf", "items", "if", "then",
                         "else"}


def nodes(schema, reporting=True):
    """Every subschema, and whether its own errors reach the caller (not under if/not/anyOf)."""
    yield schema, reporting
    for key, value in schema.items():
        children = (value.values() if key == "properties"
                    else value if key in {"allOf", "anyOf", "oneOf"}
                    else [value] if key in {"items", "then", "else", "if", "not"} else [])
        for child in children:
            yield from nodes(child, reporting and key not in {"if", "not", "anyOf", "oneOf"})


@pytest.mark.parametrize("name", SCHEMAS)
def test_schema_parts_carry_their_messages(name):
    Draft202012Validator.check_schema(SCHEMAS[name])
    for node, reporting in nodes(SCHEMAS[name]):
        assert set(node) <= KEYWORDS, node
        if reporting:
            assert "x-message" in node or not REPORTING & set(node), node
            for key in node.get("required", ()):
                assert "x-message" in node["properties"][key], node


def test_schema_parts_are_plain_json_and_accept_the_defaults(config):
    assert json.loads(json.dumps(SCHEMAS)) == SCHEMAS
    for value in (load_config(), config):
        check(value, *PARTS)
        check_budget(value["budget"])


# Malformed sections that used to crash with TypeError, KeyError or AttributeError are
# configuration errors now.
FORMER_CRASHES = [
    ("hard", {"completion.policy": []}, "completion.policy must be hard or finish-started"),
    ("hard", {"harness": []}, "harness must be an object"),
    ("harness", {"harness.research": None}, "harness.research must be an object"),
    ("hard", {"problem": 5}, "problem must be a short alphanumeric identifier"),
    ("hard", {"problem": DELETE}, "problem must be a short alphanumeric identifier"),
    ("hard", {"method": ["H"]}, "Unknown search method"),
    ("ollama", {"ollama.temperature": "1"}, "ollama.temperature must be in [0,2]"),
    ("ollama", {"ollama.temperature": DELETE}, "ollama.temperature must be in [0,2]"),
    ("ollama", {"ollama.model": DELETE}, "An explicit installed local model is required"),
    ("hard", {"roles": DELETE}, ROLES),
    ("hard", {"budget": []}, "budget must be an object"),
    ("hard", {"budget.max_workers": DELETE}, "budget.max_workers must be an integer"),
    ("hard", {"protocol": DELETE}, "protocol must be an object"),
    ("hard", {"schedule.trials_per_role_per_cycle": DELETE},
     "schedule.trials_per_role_per_cycle must be an integer"),
    ("hard", {"protocol.check": DELETE}, "protocol.check must be a nonempty argument array"),
    ("hard", {"minimum_gain": DELETE}, "minimum_gain must be a finite number"),
]


@pytest.mark.parametrize("name,changes,message", FORMER_CRASHES)
def test_malformed_sections_are_configuration_errors(config, tmp_path, name, changes, message):
    assert failure(edit(variant(config, name, tmp_path), changes)) == (ForestError, message)
