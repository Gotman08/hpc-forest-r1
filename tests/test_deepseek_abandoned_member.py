"""DeepSeek final answers that abandon a last member before the closing brace.

Observed on ROMEO (job 852120): a complete Mother investigation, all four
required fields closed, ended in `decision.","}`. The comma and the lone opening
quote start a member that never got a name. json.loads refused the whole answer
("Unterminated string") and the mission ended before its first tree. For
DeepSeek output only, that nameless member is dropped at the very end of the
answer. Every other structural fault stays refused.
"""
import json
from types import SimpleNamespace

import pytest

from hpc_forest import codex_process
from hpc_forest.codex_mailbox import bounded_json
from hpc_forest.model_policy import DSH_MODEL, MODEL

CLOSERS = "</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n</｜DSML｜ calls>"
FIELDS = {"observations": "Provenance and source.", "hypotheses": "H1, DP recurrence dominates.",
          "missing_information": "Compiler identity.",
          "next_measurements": "Official correctness and score remain the controller's decision."}
OBSERVED = json.dumps(FIELDS, separators=(",", ":"))[:-1] + ',"}'


def test_observed_answer_has_the_reported_fault():
    with pytest.raises(json.JSONDecodeError, match="Unterminated string"):
        json.loads(OBSERVED, strict=False)
    assert OBSERVED.endswith('decision.","}')


@pytest.mark.parametrize("raw,expected", [
    (OBSERVED, FIELDS),
    ('{"a": "x",\n  "\n}\n', {"a": "x"}),
    ('{"a": "x","}' + CLOSERS, {"a": "x"}),
    ('{"a": "line\nbreak","}', {"a": "line\nbreak"}),
    ('{"a": {"b": 1}, "c": [1, 2],"}', {"a": {"b": 1}, "c": [1, 2]}),
    ('{"a": 1, "b": null,"}', {"a": 1, "b": None}),
])
def test_abandoned_last_member_is_dropped(tmp_path, raw, expected):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    assert bounded_json(path, allow_json_fence=True) == expected


@pytest.mark.parametrize("raw,expected", [
    ('{"a": "x,"}', {"a": "x,"}),
    ('{"a": "x,"}' + CLOSERS, {"a": "x,"}),
    ('{"a": "x,\\""}', {"a": 'x,"'}),
    ('{"a": "x", "b": ","}', {"a": "x", "b": ","}),
])
def test_a_value_ending_in_comma_and_quote_is_content(tmp_path, raw, expected):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    assert bounded_json(path, allow_json_fence=True) == expected


@pytest.mark.parametrize("raw", [
    '{"a": "x",}',
    '{"a": "x","b}',
    '{"a": "x",""}',
    '{"a": "x","b":"}',
    '{"a": {"b": "x","}}',
    '{"a": "x","} trailing prose',
    '{"a": "x","}\n{"b": "y"}',
    'Answer: {"a": "x","}',
    '","}',
    '{"a": "x',
])
def test_every_other_fault_stays_refused(tmp_path, raw):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    with pytest.raises(ValueError):
        bounded_json(path, allow_json_fence=True)


def test_other_mailbox_entries_stay_strict(tmp_path):
    path = tmp_path / "agent-result.json"
    path.write_bytes(OBSERVED.encode("utf-8"))
    with pytest.raises(json.JSONDecodeError, match="Unterminated string"):
        bounded_json(path)


@pytest.mark.parametrize("model,valid", [(DSH_MODEL, True), (MODEL, False)])
def test_deepseek_investigation_with_an_abandoned_member_reaches_the_controller(
        tmp_path, monkeypatch, model, valid):
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    monkeypatch.setattr(codex_process.shutil, "which", lambda _: "codex")
    schema = {"type": "object", "additionalProperties": False, "required": list(FIELDS),
              "properties": {name: {"type": "string", "maxLength": 20000} for name in FIELDS}}
    request = {"nonce": "a" * 32, "session_id": "b" * 32, "model": model,
               "reasoning_effort": "max", "schema": schema, "messages": [
                   {"role": "system", "content": "Frozen contract"}, {"role": "user", "content": "Task"}]}

    def process(argv, cwd, log, timeout, **kwargs):
        log.write_text(json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 4, "output_tokens": 2}}), encoding="utf-8")
        (cwd / "agent-result.json").write_bytes(OBSERVED.encode("utf-8"))
        return SimpleNamespace(returncode=0, timed_out=False, log=str(log))

    monkeypatch.setattr(codex_process, "run_process", process)
    docs = SimpleNamespace(overrides=lambda nonce: {"mcp_servers.hpc_docs.enabled": True}, receipt=lambda: {})
    response = codex_process._invoke(request, "c" * 64, tmp_path, "codex", 10, False,
                                     documentation_mcp=docs)
    assert (response["error"] is None) is valid
    assert response["data"] == (FIELDS if valid else None)
    assert not response["infrastructure_error"]
    assert (tmp_path / "agent-result.json").read_bytes() == OBSERVED.encode("utf-8")
