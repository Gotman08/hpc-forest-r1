"""Le lancement vérifie la session ChatGPT par un appel réel, pas seulement `codex login status`."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from hpc_forest import model_runtime
from hpc_forest.core import InfrastructureError
from hpc_forest.model_policy import DSH_MODEL, MODEL

HOSTED = {"model": MODEL, "reasoning_effort": "max"}
COMPLETED = "\n".join(json.dumps(event) for event in (
    {"type": "thread.started"}, {"type": "turn.completed", "usage": {"input_tokens": 3}}))
EXPIRED = json.dumps({"type": "turn.failed", "error": {"message": "unauthorized (401)"}})


def fake_run(calls, returncode, stdout, stderr=""):
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
    return run


def test_a_deepseek_only_mission_makes_no_chatgpt_call(monkeypatch):
    monkeypatch.setattr(model_runtime.subprocess, "run", lambda *a, **k: pytest.fail("no call expected"))
    assert model_runtime.verify_hosted_session("codex", {"model": DSH_MODEL, "reasoning_effort": "high"}) == {}


def test_a_completed_turn_verifies_the_session_without_api_keys(monkeypatch):
    calls = []
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-leak")
    monkeypatch.setattr(model_runtime.subprocess, "run", fake_run(calls, 0, COMPLETED))
    assert model_runtime.verify_hosted_session("codex", HOSTED) == {"hosted_session": "verified"}
    (argv, kwargs), = calls
    assert argv[:2] == ["codex", "exec"] and argv[argv.index("--model") + 1] == MODEL
    assert 'model_reasoning_effort="low"' in argv and "--ephemeral" in argv
    assert kwargs["env"]["OPENAI_API_KEY"] == "" and kwargs["input"] == "Reply with exactly OK."


@pytest.mark.parametrize("returncode,stdout,stderr,expired", [
    (1, EXPIRED, "Your access token could not be refreshed because your refresh token has expired.", True),
    (0, EXPIRED, "", False),
    (0, "not json\n", "", False),
])
def test_a_failed_turn_stops_the_launch_with_a_sign_in_message(monkeypatch, returncode, stdout, stderr, expired):
    monkeypatch.setattr(model_runtime.subprocess, "run", fake_run([], returncode, stdout, stderr))
    with pytest.raises(InfrastructureError, match="sign in again") as error:
        model_runtime.verify_hosted_session("codex", HOSTED)
    assert ("refresh token has expired" in str(error.value)) is expired


def test_a_hung_check_is_an_infrastructure_failure(monkeypatch):
    def hang(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
    monkeypatch.setattr(model_runtime.subprocess, "run", hang)
    with pytest.raises(InfrastructureError, match="did not finish"):
        model_runtime.verify_hosted_session("codex", HOSTED, timeout=1)


def test_a_mixed_pool_checks_the_first_hosted_model_once(monkeypatch):
    calls = []
    monkeypatch.setattr(model_runtime.subprocess, "run", fake_run(calls, 0, COMPLETED))
    pool = {**HOSTED, "generator_pool": [HOSTED, {"model": DSH_MODEL, "reasoning_effort": "low"}]}
    model_runtime.verify_hosted_session("codex", pool)
    assert len(calls) == 1
