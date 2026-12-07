"""DeepSeek final answers that end with the closers of its tool-call template.

Observed on ROMEO (mission f2ca3558, job 852063): a valid Mother investigation
followed by "</｜DSML｜ parameter>", "</｜DSML｜ invoke>" and "</｜DSML｜ calls>".
Only those trailing closers are dropped; everything before them must parse whole.
"""
import json
from types import SimpleNamespace

import pytest

from hpc_forest import codex_process
from hpc_forest.codex_mailbox import bounded_json
from hpc_forest.model_policy import DSH_MODEL, MODEL

OBSERVED = "</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n</｜DSML｜ calls>"


@pytest.mark.parametrize("raw", [
    '{"answer":"ok"}' + OBSERVED,
    '{"answer":"ok"}\n' + OBSERVED + "\n",
    '{"answer":"ok"}</｜DSML｜invoke></｜DSML｜function_calls>',
    '{"answer":"ok"}</|DSML|parameter>',
    '{"answer":"a </｜DSML｜ invoke> inside a string"}' + OBSERVED,
])
def test_trailing_tool_template_closers_are_dropped(tmp_path, raw):
    path = tmp_path / "agent-result.json"
    path.write_text(raw, encoding="utf-8")
    assert bounded_json(path, allow_json_fence=True) == json.loads(raw[:raw.rindex("}") + 1])


@pytest.mark.parametrize("raw", [
    OBSERVED,
    "Here is the report: " + '{"answer":"ok"}' + OBSERVED,
    '{"answer":"ok"}' + OBSERVED + "\nMore text",
    '{"answer":"ok"}' + "</｜DSML｜ thinking>",
    '<｜DSML｜ calls>{"answer":"ok"}' + OBSERVED,
    '{"answer":"ok"}{"answer":"again"}' + OBSERVED,
    '{"answer":' + OBSERVED,
])
def test_closers_never_admit_prose_or_fragments(tmp_path, raw):
    path = tmp_path / "agent-result.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError):
        bounded_json(path, allow_json_fence=True)


def test_closers_stay_invalid_outside_deepseek_output(tmp_path):
    path = tmp_path / "agent-result.json"
    path.write_text('{"answer":"ok"}' + OBSERVED, encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        bounded_json(path)


@pytest.mark.parametrize("model,valid", [(DSH_MODEL, True), (MODEL, False)])
def test_deepseek_answer_with_closers_reaches_the_controller(tmp_path, monkeypatch, model, valid):
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    monkeypatch.setattr(codex_process.shutil, "which", lambda _: "codex")
    schema = {"type": "object", "additionalProperties": False, "required": ["answer"],
              "properties": {"answer": {"type": "string"}}}
    request = {"nonce": "a" * 32, "session_id": "b" * 32, "model": model,
               "reasoning_effort": "max", "schema": schema, "messages": [
                   {"role": "system", "content": "Frozen contract"}, {"role": "user", "content": "Task"}]}
    raw = '{"answer":"ok"}' + OBSERVED

    def process(argv, cwd, log, timeout, **kwargs):
        log.write_text(json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 4, "output_tokens": 2}}), encoding="utf-8")
        (cwd / "agent-result.json").write_bytes(raw.encode("utf-8"))
        return SimpleNamespace(returncode=0, timed_out=False, log=str(log))

    monkeypatch.setattr(codex_process, "run_process", process)
    docs = SimpleNamespace(overrides=lambda nonce: {"mcp_servers.hpc_docs.enabled": True}, receipt=lambda: {})
    response = codex_process._invoke(request, "c" * 64, tmp_path, "codex", 10, False,
                                     documentation_mcp=docs)
    assert (response["error"] is None) is valid
    assert response["data"] == ({"answer": "ok"} if valid else None)
    assert not response["infrastructure_error"]
    # The original bytes stay on disk as evidence.
    assert (tmp_path / "agent-result.json").read_bytes() == raw.encode("utf-8")


def test_schema_still_applies_after_closers_are_dropped(tmp_path, monkeypatch):
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    monkeypatch.setattr(codex_process.shutil, "which", lambda _: "codex")
    schema = {"type": "object", "additionalProperties": False, "required": ["answer"],
              "properties": {"answer": {"type": "string"}}}
    request = {"nonce": "a" * 32, "session_id": "b" * 32, "model": DSH_MODEL,
               "reasoning_effort": "max", "schema": schema, "messages": [
                   {"role": "system", "content": "Frozen contract"}, {"role": "user", "content": "Task"}]}

    def process(argv, cwd, log, timeout, **kwargs):
        log.write_text(json.dumps({"type": "turn.completed", "usage": {
            "input_tokens": 4, "output_tokens": 2}}), encoding="utf-8")
        (cwd / "agent-result.json").write_text('{"other":"x"}' + OBSERVED, encoding="utf-8")
        return SimpleNamespace(returncode=0, timed_out=False, log=str(log))

    monkeypatch.setattr(codex_process, "run_process", process)
    docs = SimpleNamespace(overrides=lambda nonce: {"mcp_servers.hpc_docs.enabled": True}, receipt=lambda: {})
    response = codex_process._invoke(request, "c" * 64, tmp_path, "codex", 10, False,
                                     documentation_mcp=docs)
    assert response["data"] is None
    assert "JSON schema" in response["error"]
