"""DeepSeek final answers with a comma before the final brace and a closing remark.

Observed on ROMEO (ablation v5, mission 852306_3): a complete Mother
investigation, all four required fields closed, ended in
`yet.",<LF>}<LF>No shell, compiler, target, protocol or source was changed; no
official score or correctness decision is claimed.` json.loads refused the whole
answer ("Expecting property name enclosed in double quotes: line 6 column 1")
and the mission lost its investigation after ten minutes of model work. For
DeepSeek output only, one remark line after the object and a comma right before
the final brace are dropped. Every other structural fault stays refused.
"""
import json
from types import SimpleNamespace

import pytest

from hpc_forest import codex_process
from hpc_forest.codex_mailbox import bounded_json
from hpc_forest.model_policy import DSH_MODEL, MODEL

FIELDS = {"observations": "Provenance and source.", "hypotheses": "H1, input reading dominates.",
          "missing_information": "Compiler identity.",
          "next_measurements": "X8 Only after X1-X3. No optimized source exists yet."}
REMARK = ("No shell, compiler, target, protocol or source was changed; "
          "no official score or correctness decision is claimed.")
OBSERVED = json.dumps(FIELDS, indent=2)[:-1].rstrip("\n") + ",\n}\n" + REMARK
# Python 3.12 (ROMEO) reports the property name it expected after the comma;
# Python 3.13 names the trailing comma itself.
FAULT = "Expecting property name enclosed in double quotes|Illegal trailing comma before end of object"


def test_observed_answer_has_the_reported_fault():
    with pytest.raises(json.JSONDecodeError, match=FAULT):
        json.loads(OBSERVED, strict=False)
    assert OBSERVED.endswith('yet.",\n}\n' + REMARK)


@pytest.mark.parametrize("raw,expected", [
    (OBSERVED, FIELDS),
    ('{"a": "x",}', {"a": "x"}),
    ('{"a": "x",\n}', {"a": "x"}),
    ('{"a": {"b": [1, 2]} ,\r\n}', {"a": {"b": [1, 2]}}),
    ('{"a": "x"}\nDone.', {"a": "x"}),
    ('{"a": "x"}  \r\n\r\n  Note: "x" was not measured.\n', {"a": "x"}),
    ('{"a": "line\nbreak",\n}\nDone.', {"a": "line\nbreak"}),
])
def test_closing_remark_and_dangling_comma_are_dropped(tmp_path, raw, expected):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    assert bounded_json(path, allow_json_fence=True) == expected


@pytest.mark.parametrize("raw,expected", [
    ('{"a": "x,\\n}\\nDone."}', {"a": "x,\n}\nDone."}),
    ('{"a": "x", "b": ",}"}', {"a": "x", "b": ",}"}),
])
def test_the_same_text_inside_a_string_is_content(tmp_path, raw, expected):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    assert bounded_json(path, allow_json_fence=True) == expected


@pytest.mark.parametrize("raw", [
    '{"a": "x"}Done.',
    '{"a": "x"} Done.',
    '{"a": "x"}\nFirst line.\nSecond line.',
    '{"a": "x"}\nSee [1].',
    '{"a": "x"}\n{"b": "y"}',
    '{"a": "x"}\nThen {"b": "y"}',
    'Answer:\n{"a": "x"}',
    'Done.\n{"a": "x",\n}',
    '{"a": "x",,}',
    '{"a": [1, 2,]}',
    '{"a": {"b": 1,}}',
    '{"a": "x",\n}\nDone.\nAgain.',
    '[1, 2,]\nDone.',
    '{"a": "x"',
])
def test_every_other_fault_stays_refused(tmp_path, raw):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    with pytest.raises(ValueError):
        bounded_json(path, allow_json_fence=True)


def test_other_mailbox_entries_stay_strict(tmp_path):
    path = tmp_path / "agent-result.json"
    path.write_bytes(OBSERVED.encode("utf-8"))
    with pytest.raises(json.JSONDecodeError, match=FAULT):
        bounded_json(path)


@pytest.mark.parametrize("model,valid", [(DSH_MODEL, True), (MODEL, False)])
def test_deepseek_investigation_with_a_closing_remark_reaches_the_controller(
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
