"""Every dsh-romeo model (DeepSeek, Kimi, Ergo) follows the same provider path; no model calls."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from hpc_forest import codex_process, dsh_romeo, model_runtime
from hpc_forest.config import load_config, validate
from hpc_forest.core import InfrastructureError
from hpc_forest.model_policy import (
    DSH_MODEL,
    DSH_MODELS,
    ERGO_MODEL,
    KIMI_MODEL,
    MODEL,
    catalog,
    efforts,
    is_dsh,
    provider,
)

ROMEO_MODELS = [DSH_MODEL, KIMI_MODEL, ERGO_MODEL]


@pytest.fixture
def gateway(monkeypatch):
    state = {"requests": [], "models": [{"id": ERGO_MODEL}]}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"].append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": state["models"]}).encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("DSH_ROMEO_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_catalog_lists_the_three_dsh_romeo_models_with_their_efforts():
    entries = {entry["id"]: entry for entry in catalog()}
    assert set(DSH_MODELS) == set(ROMEO_MODELS)
    for model in ROMEO_MODELS:
        assert is_dsh(model) and provider(model) == "dsh-romeo"
        assert entries[model]["provider"] == "dsh-romeo"
        assert "dsh-romeo" in entries[model]["label"]
        assert "max" in entries[model]["efforts"]
    assert efforts(KIMI_MODEL) == ("none", "low", "high", "max")
    assert efforts(ERGO_MODEL) == ("low", "high", "max")
    assert not is_dsh(MODEL) and not is_dsh(None) and not is_dsh(["dsh-ergo-1m"])


@pytest.mark.parametrize("model,effort", [(ERGO_MODEL, "none"), (ERGO_MODEL, "medium"),
                                          (KIMI_MODEL, "xhigh"), (KIMI_MODEL, "ultra")])
def test_dsh_romeo_models_refuse_efforts_their_launcher_never_sends(model, effort):
    config = load_config()
    config["backend"] = "codex"
    config["codex"].update(model=model, reasoning_effort=effort)
    with pytest.raises(InfrastructureError):
        validate(config)


def test_an_ergo_mission_needs_no_chatgpt_login_and_checks_its_own_model(gateway, monkeypatch):
    monkeypatch.setattr(model_runtime.subprocess, "run",
                        lambda *a, **kw: pytest.fail("A dsh-romeo mission must not check ChatGPT login"))
    settings = {"model": ERGO_MODEL, "reasoning_effort": "max"}
    assert dsh_romeo.required(settings) and dsh_romeo.models(settings) == [ERGO_MODEL]
    auth = model_runtime.authenticate("codex", settings, check_catalog=True)
    assert auth["authentication"] == "dsh-romeo API key" and auth["model_weights_on_romeo"]
    assert gateway["requests"] == ["/v1/models"]


def test_a_missing_dsh_romeo_model_never_falls_back_to_another_one(gateway):
    gateway["models"] = [{"id": DSH_MODEL}]
    with pytest.raises(InfrastructureError, match=ERGO_MODEL):
        model_runtime.authenticate("codex", {"model": ERGO_MODEL, "reasoning_effort": "high"})


def test_a_mixed_dsh_romeo_pool_requires_every_selected_model(gateway):
    primary = {"model": ERGO_MODEL, "reasoning_effort": "max"}
    settings = {**primary, "generator_pool": [primary, {"model": DSH_MODEL, "reasoning_effort": "high"}]}
    with pytest.raises(InfrastructureError, match=DSH_MODEL):
        model_runtime.authenticate("codex", settings)
    gateway["models"] = [{"id": DSH_MODEL}, {"id": ERGO_MODEL}, {"id": "unrelated"}]
    assert model_runtime.authenticate("codex", settings)["authentication"] == "dsh-romeo API key"


@pytest.mark.parametrize("model", [KIMI_MODEL, ERGO_MODEL])
@pytest.mark.parametrize("with_tools", [False, True])
def test_native_codex_routes_kimi_and_ergo_like_deepseek(tmp_path, monkeypatch, model, with_tools):
    from types import SimpleNamespace

    monkeypatch.setattr(codex_process.shutil, "which", lambda _: "codex")
    monkeypatch.setenv("ROMEO_LLM_KEY", "fixture-private-key")
    request = {"nonce": "b" * 32, "model": model, "reasoning_effort": "high", "schema": {"type": "object"},
               "messages": [{"role": "system", "content": "Frozen contract"}, {"role": "user", "content": "Task"}]}
    documentation = SimpleNamespace(overrides=lambda nonce: {"mcp_servers.hpc_docs.enabled": True}) if with_tools else None
    argv = codex_process.command_for(request, tmp_path, documentation_mcp=documentation)
    assert argv[argv.index("--model") + 1] == model
    assert 'model_provider="romeo"' in argv and "--strict-config" in argv
    assert not any("forced_login_method" in arg for arg in argv)
    assert ("--output-schema" in argv) is (not with_tools)
    instructions = (tmp_path / "instructions.txt").read_text(encoding="utf8")
    assert json.loads(instructions.splitlines()[-1]) == request["schema"]
    env = model_runtime.environment(model)
    assert env["ROMEO_LLM_KEY"] and env["OPENAI_API_KEY"] == "" and env["CODEX_API_KEY"] == ""


def test_grammar_free_answers_of_every_dsh_romeo_model_are_normalized_then_validated():
    schema = {"type": "object", "additionalProperties": False, "required": ["analysis"],
              "properties": {"analysis": {"type": "string", "maxLength": 600}}}
    for model in ROMEO_MODELS:
        data = {"analysis": "x" * 700, "extra": None}
        notes = model_runtime.validate_structured_output(model, data, schema, grammar=False)
        assert data == {"analysis": "x" * 599 + "…"}
        assert notes == {"undeclared_output_keys": ["$.extra"],
                         "shortened_output_strings": ["$.analysis: 700 > 600"]}
        with pytest.raises(ValueError):
            model_runtime.validate_structured_output(model, {"analysis": 3}, schema, grammar=False)
    assert model_runtime.validate_structured_output(MODEL, {"anything": 1}, schema) == {}


def test_a_mother_model_outside_the_tree_pool_is_still_required(gateway):
    """Mother on Ergo, trees on DeepSeek only: the gateway must serve both."""
    settings = {"model": ERGO_MODEL, "reasoning_effort": "max",
                "generator_pool": [{"model": DSH_MODEL, "reasoning_effort": "max"}]}
    assert dsh_romeo.models(settings) == [ERGO_MODEL, DSH_MODEL]
    gateway["models"] = [{"id": DSH_MODEL}]
    with pytest.raises(InfrastructureError, match=ERGO_MODEL):
        model_runtime.authenticate("codex", settings)
    gateway["models"] = [{"id": DSH_MODEL}, {"id": ERGO_MODEL}]
    assert model_runtime.authenticate("codex", settings)["authentication"] == "dsh-romeo API key"
