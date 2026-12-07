"""Per-field configuration constraints as ordered Draft 2020-12 schema parts.

config.validate applies each part at the position of the historical checks it
replaces. The delegated validators stay in Python, and so do the cross-field
rules, except the "if" conditions whose message falls among a part's checks
(recipe roles, enumeration cycles). The first violation decides the message, so
key order inside every node matters: properties before required, ordered allOf,
never additionalProperties (it walks a set). Every node that can fail carries
its message in "x-message"; a missing required key reports the message of its
property.

Only this module's validator reads the parts: "integer" is exactly int and
"number" exactly int or float (never bool), the "finite" format rejects NaN,
infinities and ints too large for a float, and patterns end with Python's \\Z.
The parts are plain JSON data, but not a portable JSON Schema contract.
"""
from __future__ import annotations

import functools

from .core import ForestError
from .remeasure import MAX_HOLDOUT_BENCHMARKS, MAX_SEARCH_REMEASURE
from .support.budgets import FINISH_STARTED
from .support.protocol import SUPPORTED
from .support.validation import finite_number

POLICY = "completion.policy must be hard or finish-started"
HOSTS = "Research hosts must be explicit lowercase DNS names"
ROLES = "roles must be a nonempty subset of A..E"
REPEAT = "ollama.repeat_last_n must be an integer in [-1,context_tokens]"
ENABLED = {"properties": {"enabled": {"const": True}}, "required": ["enabled"]}


def _field(message, **keywords):
    return {"x-message": message, **keywords}


def _required(name, node):
    return {"properties": {name: node}, "required": [name]}


def _object(name, **keywords):
    return _field(f"{name} must be an object", type="object", **keywords)


def _integer(name, minimum=0, maximum=None, *, null=False):
    """require_integer: exactly an int, then its range."""
    bounds = {"minimum": minimum} if maximum is None else {"minimum": minimum, "maximum": maximum}
    return _field(f"{name} must be an integer", type=["integer", "null"] if null else "integer",
                  allOf=[_field(f"{name} is outside its allowed range", **bounds)])


def _positive(name, *, null=False):
    """require_finite_number(value) > 0."""
    return _field(f"{name} must be a finite number", type=["number", "null"] if null else "number",
                  format="finite", allOf=[_field(f"{name} must be positive", exclusiveMinimum=0)])


def _arguments(name, *, null=False):
    message = f"{name} must be a nonempty argument array"
    return _field(message, type=["array", "null"] if null else "array", minItems=1,
                  items=_field(message, type="string"))


def _enabled(name, then):
    return {"properties": {"enabled": _field(f"{name}.enabled must be a boolean", type="boolean")},
            "if": ENABLED, "then": then}


PARTS = {
    "config": _field("configuration must be an object", type="object"),
    "codex": {"properties": {"codex": _object("codex")}},
    "completion": {"properties": {"completion": _field(POLICY, type="object", properties={
        "policy": _field(POLICY, enum=["hard", FINISH_STARTED])})}},
    "harness": {"properties": {"harness": _object("harness", **_enabled("harness", _required(
        "max_attempts", _field("harness.max_attempts must be an integer in [1,4]",
                               type="integer", minimum=1, maximum=4))))}},
    "research": {"properties": {"harness": {"properties": {"research": _object(
        "harness.research", **_enabled("harness.research", {"properties": {"allowed_hosts": _field(
            HOSTS, type="array", maxItems=20, items=_field(
                HOSTS, type="string", pattern=r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\Z"))}}))}}}},
    "problem": _required("problem", _field(
        "problem must be a short alphanumeric identifier", type="string",
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")),
    "method": _required("method", _field(
        "Unknown search method", enum=["H", "U", "H-no-feedback", "H-enumeration"])),
    "backend": _required("backend", _field(
        "Unknown generation backend", enum=["recipe", "codex", "ollama"])),
    "ollama": {"properties": {"ollama": _object("ollama", properties={
        "model": _field("An explicit installed local model is required", type="string",
                        minLength=1),
        **{key: _field(f"ollama.{key} must be a positive integer", type="integer", minimum=1)
           for key in ("context_tokens", "max_output_tokens", "num_threads")},
    }, required=["model", "context_tokens", "max_output_tokens", "num_threads"])}},
    "sampling": {"properties": {"ollama": {"properties": {
        "repeat_penalty": _field("ollama.repeat_penalty must be finite in (0,2]", type="number",
                                 format="finite", exclusiveMinimum=0, maximum=2),
        "repeat_last_n": _field(REPEAT, type="integer", minimum=-1),
    }}}},
    "roles": {**_required("roles", _field(ROLES, allOf=[
        _field(ROLES, type="array", minItems=1,
               items=_field(ROLES, enum=["A", "B", "C", "D", "E"])),
        _field("Duplicate roles", uniqueItems=True),
    ])), "if": {"properties": {"backend": {"const": "recipe"}}, "required": ["backend"]},
        "then": {"properties": {"roles": {"items": _field(
            "Recipe demonstration supports A/B/C only; use Codex for D/E",
            enum=["A", "B", "C"])}}}},
    "budget": _required("budget", _object("budget")),
    "limits": {"properties": {"budget": {
        "properties": {
            "max_depth": _integer("budget.max_depth"),
            "search_slots": _integer("budget.search_slots", 1, null=True),
            "confirmation_slots": _integer("budget.confirmation_slots", 1),
            "max_workers": _integer("budget.max_workers", 1),
            "tokens": _integer("budget.tokens", 1, null=True),
            "mission_tokens": _integer("budget.mission_tokens", 1, null=True),
        },
        "required": ["max_depth", "search_slots", "confirmation_slots", "max_workers", "tokens",
                     "mission_tokens"],
        "allOf": [
            # Only an explicit null token quota leaves the mission quota unlimited.
            {"if": {"properties": {"tokens": {"type": "null"}}, "required": ["tokens"]},
             "else": {"properties": {"mission_tokens": _field(
                 "budget.mission_tokens must be an integer", type="integer")}}},
            {"properties": {"max_workers": _field(
                "Initial controller supports at most four generation workers", maximum=4)}},
        ],
    }}},
    "protocol": _required("protocol", _object("protocol", properties={
        **{key: _positive(f"protocol.{key}")
           for key in ("timeout_seconds", "build_timeout_seconds")},
        **{key: _integer(f"protocol.{key}", minimum) for key, minimum in (
            ("repetitions", 1), ("confirmation_repetitions", 1), ("warmups", 0))},
        "version": _field("protocol.version must be 1 or 2", type="integer", enum=list(SUPPORTED)),
        "benchmark_verify": _arguments("protocol.benchmark_verify", null=True),
        "search_remeasure": _integer("protocol.search_remeasure", 0, MAX_SEARCH_REMEASURE),
        "holdout_benchmarks": _field(
            "protocol.holdout_benchmarks must be a list of at most 4 argument arrays",
            type="array", maxItems=MAX_HOLDOUT_BENCHMARKS,
            items=_arguments("protocol.holdout_benchmarks entry")),
        "tuned_reference_build": _arguments("protocol.tuned_reference_build", null=True),
    }, required=["timeout_seconds", "build_timeout_seconds", "repetitions",
                 "confirmation_repetitions", "warmups"])),
    "schedule": {**_required("schedule", _object(
        "schedule", properties={"cycles": _integer("schedule.cycles", 1, null=True)},
        required=["cycles"])), "allOf": [
        {"if": {"properties": {"method": {"const": "H-enumeration"}}, "required": ["method"]},
         "then": {"properties": {"schedule": {"properties": {"cycles": _field(
             "Enumeration needs a finite cycle count", type="integer")}}}}},
        # A persistent Mother may skip integrations; config.py raises the minimum otherwise.
        {"properties": {"schedule": {"properties": {
            "trials_per_role_per_cycle": _integer("schedule.trials_per_role_per_cycle", 1),
            "integrations_per_cycle": _integer("schedule.integrations_per_cycle", 0),
        }, "required": ["trials_per_role_per_cycle", "integrations_per_cycle"]}}},
    ]},
    "commands": {"properties": {"protocol": {"properties": {
        key: _arguments(f"protocol.{key}") for key in ("build", "check", "benchmark")
    }, "required": ["build", "check", "benchmark"]}}},
    "minimum_gain": _required("minimum_gain", _field(
        "minimum_gain must be a finite number", type="number", format="finite",
        allOf=[_field("minimum_gain must be in [0, 1)", minimum=0, exclusiveMaximum=1)])),
}

# The budget is checked value by value in its own key order, unknown keys included.
BUDGET = {
    **{key: _positive("budget.{key}", null=True)
       for key in ("search_slots", "tokens", "mission_tokens")},
    "infrastructure_retries": _integer("infrastructure_retries", maximum=3),
    "infrastructure_breaker": _integer("budget.infrastructure_breaker", 1),
    "max_depth": {},
}
POSITIVE = _positive("budget.{key}")


def check(config: dict, *parts: str) -> None:
    """Raise the first violation of each part, in the given order."""
    for part in parts:
        message = _violation(PARTS[part], config)
        if message is not None:
            raise ForestError(message)


def check_budget(budget: dict) -> None:
    for key, value in budget.items():
        message = _violation(BUDGET.get(key, POSITIVE), value)
        if message is not None:
            raise ForestError(message.replace("{key}", f"{key}"))


def _violation(schema: dict, instance) -> str | None:
    error = next(_validator()(schema).iter_errors(instance), None)
    if error is None:
        return None
    node = error.schema
    if error.validator == "required":
        node = node["properties"][next(k for k in error.validator_value if k not in error.instance)]
    return node["x-message"]


@functools.cache
def _validator():
    from jsonschema import Draft202012Validator, FormatChecker, ValidationError, validators

    def quiet(keyword):
        # jsonschema formats repr(instance) into each error; huge ints and deep
        # values make that raise. The x-message replaces the text anyway. Running
        # out of stack is not a violation: that RecursionError propagates.
        def run(validator, value, instance, schema):
            try:
                yield from keyword(validator, value, instance, schema) or ()
                return
            except ValueError:
                pass
            except RecursionError as exc:
                if "getting the repr" not in str(exc):
                    raise
            yield ValidationError("")

        return run

    types = Draft202012Validator.TYPE_CHECKER.redefine_many({
        "integer": lambda _, value: type(value) is int,
        "number": lambda _, value: type(value) in (int, float),
    })
    formats = FormatChecker(formats=())
    formats.checks("finite")(lambda value: type(value) not in (int, float) or finite_number(value))
    keywords = {name: quiet(keyword) for name, keyword in Draft202012Validator.VALIDATORS.items()}
    strict = validators.extend(Draft202012Validator, keywords, type_checker=types)
    return functools.partial(strict, format_checker=formats)
