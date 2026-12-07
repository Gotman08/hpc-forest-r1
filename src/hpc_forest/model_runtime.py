"""Authentication, provider routing and output contracts for the native harness."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import dsh_romeo
from .core import InfrastructureError
from .model_policy import generator_pool, is_dsh


def structured_output_instructions(model: str, schema: dict) -> str:
    if not is_dsh(model):
        return ""
    # ROMEO's vLLM Responses grammar constrains tool calls as well as final
    # answers. Keep tools usable and enforce the original schema locally.
    return ("\n\nUse the authorized tools when needed before answering. Your FINAL response "
            "must be one JSON object matching the following schema, without Markdown or "
            "surrounding text. The controller validates every constraint; do not invent "
            "tool results. maxLength limits count characters, not words or tokens. Keep explanatory "
            "summaries well below these limits; do not shorten required source code.\n"
            + json.dumps(schema, ensure_ascii=False))


def structured_output_args(model: str, schema_path: Path, *, tools_enabled: bool = True) -> list[str]:
    # A tool-free turn can use the native grammar without constraining MCP calls.
    return [] if is_dsh(model) and tools_enabled else ["--output-schema", str(schema_path)]


def _schema_types(schema: dict) -> set:
    kind = schema.get("type")
    return {kind} if isinstance(kind, str) else set(kind) if isinstance(kind, list) else set()


# Every free-text field of a Forest schema allows at least this many characters.
# Identifiers, memory queries and paths have smaller limits, and URLs or IDs are
# array items, which are never cut.
PROSE_MINIMUM_CHARACTERS = 500
_EXACT_STRING_KEYWORDS = ("enum", "const", "pattern", "format", "contentEncoding", "contentMediaType")


def _prose_limit(schema) -> int | None:
    """The maxLength of a free-text property schema, else None."""
    if not isinstance(schema, dict) or "string" not in _schema_types(schema):
        return None
    limit = schema.get("maxLength")
    if type(limit) is not int or limit < PROSE_MINIMUM_CHARACTERS:
        return None
    if any(keyword in schema for keyword in _EXACT_STRING_KEYWORDS):
        return None
    return limit


def _normalize(data, schema, path: str, notes: dict[str, list[str]]) -> None:
    """Drop undeclared keys and shorten over-long free text, in place.

    Only plain properties and array items are walked: inside anyOf, oneOf or
    allOf nothing changes and the schema decides alone. Only an object property
    is shortened, never an array item.
    """
    if not isinstance(schema, dict):
        return
    types = _schema_types(schema)
    if isinstance(data, dict) and "object" in types:
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return
        if schema.get("additionalProperties") is False:
            for key in [key for key in data if key not in properties]:
                notes["undeclared_output_keys"].append(f"{path}.{key}"[:200])
                del data[key]
        for key, child in properties.items():
            if key not in data:
                continue
            value, limit = data[key], _prose_limit(child)
            if limit is not None and isinstance(value, str) and len(value) > limit:
                notes["shortened_output_strings"].append(
                    f"{f'{path}.{key}'[:200]}: {len(value)} > {limit}")
                data[key] = value[:limit - 1] + "\u2026"
            else:
                _normalize(value, child, f"{path}.{key}", notes)
    elif isinstance(data, list) and "array" in types:
        for index, item in enumerate(data):
            _normalize(item, schema.get("items"), f"{path}[{index}]", notes)


def validate_structured_output(model: str, data, schema: dict, *,
                               grammar: bool = True) -> dict[str, list[str]]:
    """Check a dsh-romeo answer against its schema; return what was normalized, for usage.

    Every dsh-romeo model (DeepSeek, Kimi, Ergo) is served by vLLM behind the
    same gateway and follows this path. The examples below are DeepSeek's.
    With tools enabled, DeepSeek answers without a decoding grammar (no
    --output-schema), so nothing constrains its final JSON. On ROMEO (2026-12-07)
    such turns added filler keys to complete answers: "extra": null,
    "objective_note": null, "hypotheses_extra": "", "missing_information_extra_note":
    "not used", "missing_information_duplicate_guard": "n/a". No consumer reads an
    undeclared key, and strict schemas require every declared one, so those keys are
    dropped. Nothing enforces maxLength either: in job 852181 Mother's assembly
    decision was valid, but its rationale had 2,049 characters for a limit of 2,000
    and the mission lost its final assembly. Free text over its limit is shortened to
    the limit and ends with an ellipsis. Every other check stays: identifiers, paths,
    queries, constrained strings and array items are never shortened. A turn decoded
    under the grammar stays fully strict. The original bytes stay in agent-result.json.
    """
    if not is_dsh(model):
        return {}
    from jsonschema import Draft202012Validator, ValidationError

    notes: dict[str, list[str]] = {"undeclared_output_keys": [], "shortened_output_strings": []}
    if not grammar:
        _normalize(data, schema, "$", notes)
    try:
        Draft202012Validator(schema).validate(data)
    except ValidationError as exc:
        raise ValueError("Response violates the requested JSON schema at "
                         + exc.json_path[:200] + " (" + str(exc.validator) + ")") from None
    return {key: values[:20] for key, values in notes.items() if values}


def overrides(model: str, settings: dict | None = None) -> dict:
    if is_dsh(model):
        return dsh_romeo.overrides(settings)
    return {"model_provider": "openai", "forced_login_method": "chatgpt"}


def environment(model: str, settings: dict | None = None) -> dict:
    if is_dsh(model):
        return dsh_romeo.environment(settings)
    # dsh-romeo --env exports OpenAI-compatible aliases too. A mixed pool must
    # never inherit that endpoint when its next request selects an OpenAI model.
    return {"OPENAI_API_KEY": "", "CODEX_API_KEY": "", "ROMEO_LLM_KEY": "",
            "OPENAI_BASE_URL": "", "OPENAI_API_BASE": ""}


def authenticate(executable: str, settings: dict, *, dsh_settings: dict | None = None,
                 check_catalog: bool = False) -> dict:
    pool = generator_pool(settings)
    hosted = [item for item in pool if not is_dsh(item["model"])]
    served = [item["model"] for item in pool if is_dsh(item["model"])]
    has_dsh = bool(served)
    if hosted:
        auth = subprocess.run([executable, "login", "status"], capture_output=True, text=True, timeout=30,
                              env={**os.environ, **environment(hosted[0]["model"])})
        if auth.returncode or "Logged in using ChatGPT" not in auth.stdout + auth.stderr:
            raise InfrastructureError("ChatGPT authentication is unavailable; sign in again")
        path = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "models_cache.json"
        if check_catalog and path.is_file():
            catalogue = json.loads(path.read_text(encoding="utf8"))
            for selected in hosted:
                entry = next((m for m in catalogue.get("models", []) if m.get("slug") == selected["model"]), None)
                if not entry or selected["reasoning_effort"] not in {
                    e["effort"] for e in entry.get("supported_reasoning_levels", [])
                }:
                    raise InfrastructureError("A selected model/effort is absent from the ROMEO Codex catalogue")
    if has_dsh:
        dsh_romeo.check_available(dsh_settings, served)
    return {"authentication": "ChatGPT + dsh-romeo" if hosted and has_dsh else
            "dsh-romeo API key" if has_dsh else "existing-local-ChatGPT",
            "model_weights_on_romeo": has_dsh, "weight_digest_available": False}


def verify_hosted_session(executable: str, settings: dict, *, timeout: int = 300) -> dict:
    """Make one tiny ChatGPT call before the allocation starts its search.

    `codex login status` reads the stored login only. It still reports a ChatGPT
    login after the refresh token has expired; every model call of the mission
    then fails with HTTP 401. A short real turn detects that case at launch.
    """
    hosted = [item for item in generator_pool(settings) if not is_dsh(item["model"])]
    if not hosted:
        return {}
    model = hosted[0]["model"]
    with tempfile.TemporaryDirectory(prefix="forest-login-") as folder:
        try:
            result = subprocess.run(
                [executable, "exec", "--sandbox", "read-only", "--color", "never", "-C", folder,
                 "--ignore-user-config", "--skip-git-repo-check", "--ephemeral", "--json",
                 "--model", model, "--config", 'model_reasoning_effort="low"',
                 "--config", 'model_provider="openai"', "--config", 'forced_login_method="chatgpt"', "-"],
                input="Reply with exactly OK.", capture_output=True, text=True, timeout=timeout,
                env={**os.environ, **environment(model)})
        except (OSError, subprocess.TimeoutExpired):
            raise InfrastructureError("The ChatGPT session check did not finish; sign in again "
                                      "with codex login if it persists") from None
    if result.returncode or not _turn_completed(result.stdout):
        expired = "refresh token" in (result.stdout + result.stderr).lower()
        raise InfrastructureError("ChatGPT authentication is unavailable; sign in again with codex login"
                                  + (" (the refresh token has expired)" if expired else ""))
    return {"hosted_session": "verified"}


def _turn_completed(events: str) -> bool:
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed":
            return True
    return False
