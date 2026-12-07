"""DeepSeek answers that carry keys their closed schema does not declare.

Observed on ROMEO (ablation study, 2026-12-07): with tools enabled DeepSeek answers
without a decoding grammar and added filler keys to otherwise valid answers. Two
Mother investigations died on "hypotheses_extra" and "missing_information_extra_note";
two initial plans needed a repair turn for "extra" and "children[].objective_note".
Those turns had tools enabled, so no decoding grammar. There, undeclared keys are
dropped and every declared field keeps its full check (free text over its limit is
shortened: see test_deepseek_long_prose.py). A turn decoded under --output-schema
stays fully strict.
"""
import copy
import json
from types import SimpleNamespace

import pytest

from hpc_forest import codex_process
from hpc_forest.model_policy import DSH_MODEL, MODEL
from hpc_forest.model_runtime import validate_structured_output


def closed(properties, required=None):
    return {"type": "object", "additionalProperties": False,
            "required": list(properties) if required is None else required, "properties": properties}


TEXT = {"type": "string", "maxLength": 20000}
INVESTIGATION = closed({"observations": TEXT, "hypotheses": TEXT,
                        "missing_information": TEXT, "next_measurements": TEXT})
PLAN = closed({"analysis": TEXT, "G": TEXT, "children": {
    "type": "array", "minItems": 1, "items": closed({"subject": TEXT, "objective": TEXT})}})
REPORT = {"observations": "o", "hypotheses": "h", "missing_information": "m", "next_measurements": "n"}
DRAFT = {"analysis": "a", "G": "g", "children": [{"subject": "s1", "objective": "o1"},
                                                  {"subject": "s2", "objective": "o2"}]}


@pytest.mark.parametrize("schema,answer,expected,dropped", [
    (INVESTIGATION, {**REPORT, "hypotheses_extra": ""}, REPORT, ["$.hypotheses_extra"]),
    (INVESTIGATION, {**REPORT, "missing_information_extra_note": "not used"}, REPORT,
     ["$.missing_information_extra_note"]),
    (PLAN, {**DRAFT, "extra": None}, DRAFT, ["$.extra"]),
    (PLAN, {**DRAFT, "children": [{**child, "objective_note": None} for child in DRAFT["children"]]},
     DRAFT, ["$.children[0].objective_note", "$.children[1].objective_note"]),
])
def test_observed_filler_keys_are_dropped(schema, answer, expected, dropped):
    assert validate_structured_output(DSH_MODEL, answer, schema, grammar=False) == {
        "undeclared_output_keys": dropped}
    assert answer == expected


def test_a_conforming_answer_is_untouched():
    answer = copy.deepcopy(DRAFT)
    assert validate_structured_output(DSH_MODEL, answer, PLAN, grammar=False) == {}
    assert answer == DRAFT


@pytest.mark.parametrize("answer", [
    # A misspelled required key is not rescued by dropping it.
    {key if key != "hypotheses" else "hypothesis": value for key, value in REPORT.items()},
    {**REPORT, "observations": 3, "notes": "x"},
    {"notes": "only filler"},
])
def test_declared_fields_keep_their_full_check(answer):
    with pytest.raises(ValueError, match="JSON schema"):
        validate_structured_output(DSH_MODEL, answer, INVESTIGATION, grammar=False)


def test_plan_children_keep_their_checks():
    answer = {**DRAFT, "children": [{"subject": "s", "objective_note": "no objective"}]}
    with pytest.raises(ValueError, match="JSON schema"):
        validate_structured_output(DSH_MODEL, answer, PLAN, grammar=False)
    with pytest.raises(ValueError, match="JSON schema"):
        validate_structured_output(DSH_MODEL, {**DRAFT, "children": []}, PLAN, grammar=False)


def test_open_objects_and_combinators_are_left_to_the_schema():
    variants = {"anyOf": [closed({"kind": {"const": "a"}, "value": TEXT}),
                          closed({"kind": {"const": "b"}, "count": {"type": "integer"}})]}
    schema = closed({"decisions": {"type": "array", "items": variants},
                     "meta": {"type": "object", "properties": {"note": TEXT}}})
    kept = {"decisions": [{"kind": "a", "value": "v"}], "meta": {"note": "n", "free": 1}}
    assert validate_structured_output(DSH_MODEL, kept, schema, grammar=False) == {}
    assert kept["meta"] == {"note": "n", "free": 1}
    inside_any_of = {"decisions": [{"kind": "a", "value": "v", "extra": None}], "meta": {"note": "n"}}
    with pytest.raises(ValueError, match="JSON schema"):
        validate_structured_output(DSH_MODEL, inside_any_of, schema, grammar=False)
    assert inside_any_of["decisions"][0]["extra"] is None


def test_nullable_object_types_are_walked():
    schema = closed({"detail": {"type": ["object", "null"], "additionalProperties": False,
                                "required": ["value"], "properties": {"value": TEXT}}})
    answer = {"detail": {"value": "v", "aside": ""}}
    assert validate_structured_output(DSH_MODEL, answer, schema, grammar=False) == {
        "undeclared_output_keys": ["$.detail.aside"]}
    assert answer == {"detail": {"value": "v"}}
    assert validate_structured_output(DSH_MODEL, {"detail": None}, schema, grammar=False) == {}


def test_a_turn_decoded_under_the_grammar_stays_strict():
    answer = {**REPORT, "hypotheses_extra": ""}
    with pytest.raises(ValueError, match="additionalProperties"):
        validate_structured_output(DSH_MODEL, answer, INVESTIGATION)
    assert "hypotheses_extra" in answer


def test_hosted_models_are_not_rewritten():
    # Hosted models decode under the schema itself; their output is never edited here.
    answer = {**REPORT, "hypotheses_extra": ""}
    assert validate_structured_output(MODEL, answer, INVESTIGATION, grammar=False) == {}
    assert "hypotheses_extra" in answer


@pytest.mark.parametrize("model,tools,outcome", [
    (DSH_MODEL, True, "dropped"), (DSH_MODEL, False, "rejected"), (MODEL, True, "untouched")])
def test_filler_key_answer_reaches_the_controller(tmp_path, monkeypatch, model, tools, outcome):
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    monkeypatch.setattr(codex_process.shutil, "which", lambda _: "codex")
    request = {"nonce": "a" * 32, "session_id": "b" * 32, "model": model,
               "reasoning_effort": "max", "schema": INVESTIGATION, "messages": [
                   {"role": "system", "content": "Frozen contract"}, {"role": "user", "content": "Task"}]}
    raw = json.dumps({**REPORT, "hypotheses_extra": ""}, indent=2)

    def process(argv, cwd, log, timeout, **kwargs):
        log.write_text(json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 4, "output_tokens": 2}}), encoding="utf-8")
        (cwd / "agent-result.json").write_bytes(raw.encode("utf-8"))
        return SimpleNamespace(returncode=0, timed_out=False, log=str(log))

    monkeypatch.setattr(codex_process, "run_process", process)
    docs = SimpleNamespace(overrides=lambda nonce: {"mcp_servers.hpc_docs.enabled": True}, receipt=lambda: {})
    response = codex_process._invoke(request, "c" * 64, tmp_path, "codex", 10, False,
                                     documentation_mcp=docs if tools else None)
    argv = json.loads((tmp_path / "invocation.json").read_text())["argv"]
    assert ("--output-schema" in argv) is (model != DSH_MODEL or not tools)
    assert not response["infrastructure_error"]
    if outcome == "dropped":
        assert response["error"] is None
        assert response["data"] == REPORT
        assert response["usage"]["undeclared_output_keys"] == ["$.hypotheses_extra"]
    elif outcome == "rejected":
        # Decoded under the grammar: an undeclared key still fails, as before.
        assert response["data"] is None
        assert "additionalProperties" in response["error"]
        assert response["rejection"] == {"reason": "invalid_structured_output"}
    else:
        # A hosted model decodes under --output-schema: no local rewrite here.
        assert response["error"] is None
        assert response["data"] == {**REPORT, "hypotheses_extra": ""}
        assert "undeclared_output_keys" not in response["usage"]
    # The original bytes stay on disk as evidence.
    assert (tmp_path / "agent-result.json").read_bytes() == raw.encode("utf-8")
