"""DeepSeek final answers with raw control characters inside JSON strings.

Observed on ROMEO (job 852103): the Mother's initial plan held literal line feeds
inside its "analysis" string ("remarks.<LF><LF>DERIVED COSTS"). json.loads refused
it ("Invalid control character") and the plan needed a repair turn; the same
answer from an investigation would have ended the mission. For DeepSeek output
only, control characters are admitted inside strings. The structure stays strict.
"""
import json
from types import SimpleNamespace

import pytest

from hpc_forest import codex_process
from hpc_forest.codex_mailbox import bounded_json
from hpc_forest.model_policy import DSH_MODEL, MODEL

CLOSERS = "</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n</｜DSML｜ calls>"
OBSERVED = '{"analysis": "no vectorizer remarks.\n\nDERIVED COSTS (not measured)", "G": "g"}'


@pytest.mark.parametrize("raw,expected", [
    (OBSERVED, {"analysis": "no vectorizer remarks.\n\nDERIVED COSTS (not measured)", "G": "g"}),
    ('{"code": "for (;;) {\n\tx++;\n}"}', {"code": "for (;;) {\n\tx++;\n}"}),
    ('```json\n{"a": "line\nbreak"}\n```', {"a": "line\nbreak"}),
    ('{"a": "line\nbreak"}' + CLOSERS, {"a": "line\nbreak"}),
    ('\n  {"a": "x\ry"}\n', {"a": "x\ry"}),
])
def test_raw_control_characters_inside_strings_are_kept(tmp_path, raw, expected):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    assert bounded_json(path, allow_json_fence=True) == expected


@pytest.mark.parametrize("raw", [
    '{"a": "line\nbreak",,}',
    '{"a": "line\nbreak"',
    '{"a": "x"}\n{"b": "y"}',
    'Answer: {"a": "line\nbreak"}',
    '{"a": "x"}\nTrailing\nprose',
    '{"a":\n "unterminated}',
])
def test_structure_stays_strict(tmp_path, raw):
    path = tmp_path / "agent-result.json"
    path.write_bytes(raw.encode("utf-8"))
    with pytest.raises(ValueError):
        bounded_json(path, allow_json_fence=True)


def test_other_mailbox_entries_stay_strict(tmp_path):
    path = tmp_path / "agent-result.json"
    path.write_bytes(OBSERVED.encode("utf-8"))
    with pytest.raises(json.JSONDecodeError, match="control character"):
        bounded_json(path)


@pytest.mark.parametrize("model,valid", [(DSH_MODEL, True), (MODEL, False)])
def test_deepseek_answer_with_raw_line_feeds_reaches_the_controller(tmp_path, monkeypatch, model, valid):
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    monkeypatch.setattr(codex_process.shutil, "which", lambda _: "codex")
    schema = {"type": "object", "additionalProperties": False, "required": ["analysis", "G"],
              "properties": {"analysis": {"type": "string"}, "G": {"type": "string"}}}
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
    assert response["data"] == (json.loads(OBSERVED, strict=False) if valid else None)
    assert not response["infrastructure_error"]
    assert (tmp_path / "agent-result.json").read_bytes() == OBSERVED.encode("utf-8")
