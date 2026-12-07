"""DeepSeek free text longer than its schema limit.

Observed on ROMEO (job 852181, 2026-12-07): with tools enabled DeepSeek answers
without a decoding grammar, so nothing enforces maxLength. Mother's first assembly
decision was valid, but its rationale had 2,049 characters for a limit of 2,000.
The strict check rejected the turn, the final assembly failed and the mission ended
without a result after four valid trials. Free text over its limit is now shortened;
identifiers, paths, queries, constrained strings and array items keep their full check.
"""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_forest import codex_process
from hpc_forest.integration_policy import selection_messages
from hpc_forest.memory.contract import ID_LENGTH, LESSON_SCHEMA, READ_SCHEMA
from hpc_forest.model_policy import DSH_MODEL, MODEL
from hpc_forest.model_runtime import PROSE_MINIMUM_CHARACTERS, validate_structured_output

OBSERVED = Path(__file__).parent / "fixtures" / "deepseek_selection_852181.json"


def selection_schema():
    context = {"assembly_selection": {"round": 1}, "memory": {"enabled": True}}
    return selection_messages(context, {})["schema"]


def observed():
    return json.loads(OBSERVED.read_text(encoding="utf-8"))


def test_observed_rationale_is_shortened_and_the_decision_kept():
    original, answer = observed(), observed()
    assert len(original["rationale"]) == 2049
    notes = validate_structured_output(DSH_MODEL, answer, selection_schema(), grammar=False)
    assert notes == {"shortened_output_strings": ["$.rationale: 2049 > 2000"]}
    assert len(answer["rationale"]) == 2000 and answer["rationale"].endswith("…")
    assert answer["rationale"][:1999] == original["rationale"][:1999]
    assert {k: v for k, v in answer.items() if k != "rationale"} == {
        k: v for k, v in original.items() if k != "rationale"}


def test_a_grammar_turn_and_hosted_models_are_not_shortened():
    with pytest.raises(ValueError, match=r"\$\.rationale \(maxLength\)"):
        validate_structured_output(DSH_MODEL, observed(), selection_schema())
    answer = observed()
    assert validate_structured_output(MODEL, answer, selection_schema(), grammar=False) == {}
    assert answer == observed()


def test_limits_separate_free_text_from_identifiers():
    # Forest's identifier, query and path limits stay below the free-text minimum.
    schema = selection_schema()["properties"]
    assert schema["base_id"]["maxLength"] == ID_LENGTH < PROSE_MINIMUM_CHARACTERS
    for key in ("query", "path"):
        assert READ_SCHEMA["properties"][key]["maxLength"] < PROSE_MINIMUM_CHARACTERS
    for key in ("claim", "applicability", "next_experiment"):
        assert LESSON_SCHEMA["properties"][key]["maxLength"] >= PROSE_MINIMUM_CHARACTERS


@pytest.mark.parametrize("change,where", [
    (lambda a: a.update(base_id="b" * (ID_LENGTH + 1)), r"\$\.base_id"),
    (lambda a: a["read"].update(query="q" * 401), r"\$\.read\.query"),
    (lambda a: a["read"].update(path="p" * 401), r"\$\.read\.path"),
    (lambda a: a["idea_ids"].append("i" * (ID_LENGTH + 1)), r"\$\.idea_ids\[1\]"),
])
def test_identifiers_paths_and_queries_keep_their_full_check(change, where):
    answer = observed()
    answer["rationale"] = "short"
    change(answer)
    kept = copy.deepcopy(answer)
    with pytest.raises(ValueError, match=where + r" \(maxLength\)"):
        validate_structured_output(DSH_MODEL, answer, selection_schema(), grammar=False)
    assert answer == kept


@pytest.mark.parametrize("text", [
    {"type": "string", "maxLength": 1000, "pattern": "^[a-z]+$"},
    {"type": "string", "maxLength": 1000, "format": "uri"},
    {"type": "string", "maxLength": PROSE_MINIMUM_CHARACTERS - 1},
])
def test_constrained_and_short_strings_are_not_shortened(text):
    schema = {"type": "object", "additionalProperties": False, "required": ["value"],
              "properties": {"value": text}}
    answer = {"value": "a" * 1001}
    with pytest.raises(ValueError, match="maxLength"):
        validate_structured_output(DSH_MODEL, answer, schema, grammar=False)
    assert answer == {"value": "a" * 1001}


def test_array_items_and_combinators_are_not_shortened():
    prose = {"type": "string", "maxLength": 2000}
    schema = {"type": "object", "properties": {
        "urls": {"type": "array", "items": prose},
        "choice": {"anyOf": [{"type": "object", "properties": {"note": prose}}, {"type": "null"}]}}}
    for answer, where in (({"urls": ["u" * 2001]}, r"\$\.urls\[0\]"),
                          ({"choice": {"note": "n" * 2001}}, r"\$\.choice")):
        with pytest.raises(ValueError, match=where):
            validate_structured_output(DSH_MODEL, answer, schema, grammar=False)


def test_nested_free_text_and_lessons_are_shortened():
    objective = {"type": "string", "maxLength": 600}
    schema = {"type": "object", "additionalProperties": False, "required": ["children", "lesson"],
              "properties": {"children": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False, "required": ["objective"],
                  "properties": {"objective": objective}}}, "lesson": LESSON_SCHEMA}}
    answer = {"children": [{"objective": "ok"}, {"objective": "o" * 700, "extra": None}],
              "lesson": {"claim": "c" * 1300, "evidence_ids": ["e1"], "applicability": "",
                         "next_experiment": ""}}
    notes = validate_structured_output(DSH_MODEL, answer, schema, grammar=False)
    assert notes == {"undeclared_output_keys": ["$.children[1].extra"],
                     "shortened_output_strings": ["$.children[1].objective: 700 > 600",
                                                  "$.lesson.claim: 1300 > 1200"]}
    assert answer["children"][1] == {"objective": "o" * 599 + "…"}
    assert answer["lesson"]["claim"] == "c" * 1199 + "…"
    assert answer["lesson"]["evidence_ids"] == ["e1"]


@pytest.mark.parametrize("tools", [True, False])
def test_observed_selection_reaches_the_controller(tmp_path, monkeypatch, tools):
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    monkeypatch.setattr(codex_process.shutil, "which", lambda _: "codex")
    request = {"nonce": "a" * 32, "session_id": "b" * 32, "model": DSH_MODEL,
               "reasoning_effort": "high", "schema": selection_schema(), "messages": [
                   {"role": "system", "content": "Frozen contract"}, {"role": "user", "content": "Task"}]}
    raw = OBSERVED.read_bytes()

    def process(argv, cwd, log, timeout, **kwargs):
        log.write_text(json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 4, "output_tokens": 2}}), encoding="utf-8")
        (cwd / "agent-result.json").write_bytes(raw)
        return SimpleNamespace(returncode=0, timed_out=False, log=str(log))

    monkeypatch.setattr(codex_process, "run_process", process)
    docs = SimpleNamespace(overrides=lambda nonce: {"mcp_servers.hpc_docs.enabled": True}, receipt=lambda: {})
    response = codex_process._invoke(request, "c" * 64, tmp_path, "codex", 10, False,
                                     documentation_mcp=docs if tools else None)
    assert not response["infrastructure_error"]
    if tools:
        assert response["error"] is None
        assert response["data"]["action"] == "integrate"
        assert response["data"]["base_id"] == observed()["base_id"]
        assert len(response["data"]["rationale"]) == 2000
        assert response["usage"]["shortened_output_strings"] == ["$.rationale: 2049 > 2000"]
    else:
        # Decoded under --output-schema: the grammar enforces the limit, nothing is shortened here.
        assert response["data"] is None
        assert "maxLength" in response["error"]
        assert response["rejection"] == {"reason": "invalid_structured_output"}
    # The original bytes stay on disk as evidence.
    assert (tmp_path / "agent-result.json").read_bytes() == raw
