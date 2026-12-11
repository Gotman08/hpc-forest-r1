import asyncio
import copy
import json
import shutil
import threading
import time

import pytest

from hpc_forest import ollama_backend
from hpc_forest.backends import NO_INTEGRATION_SOURCES, Generated, deadline_not_started
from hpc_forest.codex_mailbox import (
    EFFORT,
    MODEL,
    TOKEN_CEILING,
    CodexMailboxBackend,
    bounded_json,
    check_channel,
    initialize_channel,
    make_request,
    owner_identity,
    publish_request,
    publish_response,
    response_envelope,
    sha256,
    wait_response,
)
from hpc_forest.codex_process import check_dependencies, command_for, usage_from_events
from hpc_forest.codex_worker import RomeoFiles, Worker
from hpc_forest.core import InfrastructureError, Mission, atomic_json
from hpc_forest.memory.contract import empty_read
from hpc_forest.source_request import proposal_messages


@pytest.fixture
def setup(tmp_path, config):
    worktree = tmp_path / "tree"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src/main.c").write_text("int original;\n", encoding="utf8")
    mission = Mission("trial", "e1:A", "local-1", 1, "A", "base", None, "R/A", 1, 1, str(worktree))
    channel = tmp_path / "mailbox"
    initialize_channel(channel, "a" * 32, "test")
    config["codex"] = {"model": MODEL, "reasoning_effort": EFFORT,
                       "mailbox_dir": str(channel), "session_id": "a" * 32}
    config["budget"].update(mission_tokens=TOKEN_CEILING, generation_seconds=2)
    context = {"deadline": time.time() + 3}
    return mission, context, config, channel


def data():
    return {"hypothesis": "protocol fixture", "transformations": [], "sources_kept": [],
            "files": [{"path": "src/main.c", "content": "int received;\n"}], "notes": "fixture"}


def result(request, request_sha, candidate=None):
    return response_envelope(request, request_sha, data=data() if candidate is None else candidate,
                             error=None, infrastructure_error=False,
                             usage={"tokens": 150, "token_accounting": "exact", "llm_calls": 1})


@pytest.mark.parametrize("mixed", [False, True])
def test_same_messages_and_schema_as_the_existing_neutral_adapter(setup, tmp_path, monkeypatch, mixed):
    mission, context, config, _ = setup
    if mixed:
        context["node_research"] = {"enabled": True}
    captured = {}
    expected = proposal_messages(tmp_path / "tree", mission, context)
    config["ollama"]["model_digest"] = "b" * 64
    config["ollama"]["server_version"] = "0.40.4"
    monkeypatch.setattr(ollama_backend, "resolve_model", lambda settings: settings)

    def capture(url, endpoint, payload, timeout):
        captured.update(payload)
        return {"model": config["ollama"]["model"], "done": True, "done_reason": "length",
                "prompt_eval_count": 1, "eval_count": 1}

    monkeypatch.setattr(ollama_backend, "request_json", capture)
    ollama_backend.OllamaBackend().generate(mission, context, config, tmp_path)
    assert captured["messages"] == expected["messages"]
    assert captured["format"] == expected["schema"]


def test_every_native_invocation_pins_model_max_and_disables_external_tools(setup, tmp_path, monkeypatch):
    mission, context, config, _ = setup
    request = make_request(mission, context, config)
    monkeypatch.setattr("hpc_forest.codex_process.shutil.which", lambda _: "codex.exe")
    command = command_for(request, tmp_path / "generation")
    assert command[command.index("--model") + 1] == MODEL
    assert 'model_reasoning_effort="max"' in command
    assert 'forced_login_method="chatgpt"' in command
    assert "--ignore-user-config" in command and "--strict-config" in command
    assert command[command.index("--sandbox") + 1] == "read-only"
    assert "features.code_mode_host=false" in command
    for value in ["features.shell_tool=false", "features.apps=false", "features.memories=false",
                  "features.plugins=false", "features.multi_agent=false", "project_doc_max_bytes=0"]:
        assert value in command
    assert (tmp_path / "generation/instructions.txt").read_text(encoding="utf8") == request["messages"][0]["content"]


@pytest.mark.parametrize("field,value", [("model", "another-model"), ("reasoning_effort", "ultra")])
def test_never_substitute_model_or_effort(setup, tmp_path, field, value):
    mission, context, config, _ = setup
    request = make_request(mission, context, config)
    request[field] = value
    with pytest.raises(InfrastructureError):
        command_for(request, tmp_path / "generation")


def test_no_model_without_received_deepseek_archive_receipts(tmp_path):
    gate = tmp_path / "gate.json"
    atomic_json(gate, {"status": "waiting", "next_model": MODEL, "reasoning_effort": EFFORT})
    with pytest.raises(InfrastructureError):
        check_dependencies(gate, {"1", "2"})
    archives = []
    for job in ["1", "2"]:
        p = tmp_path / f"{job}.tar.gz"
        p.write_bytes(b"transport fixture")
        archives.append({"job_id": job, "path": str(p), "sha256": sha256(p.read_bytes())})
    atomic_json(gate, {"status": "deepseek_results_received_and_audited", "next_model": MODEL,
                      "reasoning_effort": EFFORT, "finished_job_ids": ["1", "2"], "archives": archives})
    check_dependencies(gate, {"1", "2"})
    (tmp_path / "1.tar.gz").write_bytes(b"changed")
    with pytest.raises(InfrastructureError):
        check_dependencies(gate, {"1", "2"})


@pytest.mark.parametrize("recovers", [False, True])
def test_bounded_json_retries_transient_reader_lock_without_hiding_denial(tmp_path, monkeypatch, recovers):
    from hpc_forest import codex_mailbox

    path = tmp_path / "ready.json"
    path.write_text('{"ready": true}', encoding="utf-8")
    original = type(path).open
    attempts = []

    def open_file(self, *args, **kwargs):
        if self == path:
            attempts.append(self)
            if not recovers or len(attempts) < 3:
                raise PermissionError("Atomic publication temporarily holds the file")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(type(path), "open", open_file)
    monkeypatch.setattr(codex_mailbox, "_FILE_READ_RETRY_DELAYS", (0, 0))
    if recovers:
        assert bounded_json(path) == {"ready": True}
    else:
        with pytest.raises(PermissionError):
            bounded_json(path)
    assert len(attempts) == 3


def test_mailbox_applies_only_verified_full_response_and_keeps_usage(setup, tmp_path):
    mission, context, config, channel = setup

    def peer():
        while not list((channel / "requests").glob("*.json")):
            time.sleep(0.01)
        path = next((channel / "requests").glob("*.json"))
        request = bounded_json(path)
        publish_response(channel, result(request, sha256(path.read_bytes())))

    thread = threading.Thread(target=peer)
    thread.start()
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    thread.join(timeout=3)
    assert generated.error is None and generated.tokens == 150
    assert generated.usage["reasoning_effort"] == "max"
    assert (tmp_path / "tree/src/main.c").read_text() == "int received;\n"


def test_mailbox_returns_model_documentation_action_without_touching_source(setup, tmp_path):
    mission, context, config, channel = setup
    context["node_research"] = {"enabled": True}

    def peer():
        while not list((channel / "requests").glob("*.json")):
            time.sleep(0.01)
        path = next((channel / "requests").glob("*.json"))
        request = bounded_json(path)
        assert "research" in request["schema"]["required"]
        candidate = data()
        candidate.update(files=[], research={"queries": ["model-selected-query"], "urls": []})
        publish_response(channel, result(request, sha256(path.read_bytes()), candidate))

    thread = threading.Thread(target=peer)
    thread.start()
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    thread.join(timeout=3)
    assert generated.error is None and generated.tokens == 150
    assert generated.usage["research_request"]["queries"] == ["model-selected-query"]
    assert (tmp_path / "tree/src/main.c").read_text() == "int original;\n"


@pytest.mark.parametrize("failure", ["session", "request_hash", "partial_transfer"])
def test_mismatched_or_partial_response_is_never_applied(setup, tmp_path, failure):
    mission, context, config, channel = setup
    request = make_request(mission, context, config)
    request_sha = publish_request(channel, request)
    response = result(request, request_sha)
    if failure == "session":
        response["session_id"] = "b" * 32
    if failure == "request_hash":
        response["request_sha256"] = "b" * 64
    publish_response(channel, response)
    if failure == "partial_transfer":
        (channel / "responses" / f"{request['nonce']}.response.json").write_text("{}")
    with pytest.raises(InfrastructureError):
        wait_response(channel, request, request_sha)
    assert (tmp_path / "tree/src/main.c").read_text() == "int original;\n"


def test_incomplete_upload_without_ready_marker_times_out(setup):
    mission, context, config, channel = setup
    request = make_request(mission, context, config)
    request["expires_at"] = time.time() + 0.03
    request_sha = publish_request(channel, request)
    path = channel / "responses" / f"{request['nonce']}.response.json"
    path.write_text("{partial")
    with pytest.raises(InfrastructureError, match="deadline"):
        wait_response(channel, request, request_sha, poll_seconds=0.01)


def test_usage_includes_cached_input_and_rejects_tool_events(tmp_path):
    path = tmp_path / "codex.jsonl"
    events = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}},
        {"type": "turn.completed", "usage": {"input_tokens": 120, "cached_input_tokens": 100, "output_tokens": 30}},
    ]
    path.write_text("\n".join(json.dumps(e) for e in events), encoding="utf8")
    usage, tools = usage_from_events(path)
    assert usage["tokens"] == 150 and usage["token_accounting"] == "exact" and not tools
    path.write_text(json.dumps({"type": "item.started", "item": {"type": "command_execution"}}))
    usage, tools = usage_from_events(path)
    assert usage["tokens"] == TOKEN_CEILING and tools


@pytest.mark.parametrize("tokens", [TOKEN_CEILING + 1000000, None])
def test_no_token_quota_accepts_large_or_unknown_usage_without_discarding_source(setup, tmp_path, monkeypatch, tokens):
    from hpc_forest import codex_mailbox

    mission, context, config, _ = setup
    config["budget"].update(tokens=None, mission_tokens=None)
    context.update(deadline=None, deadline_policy="finish-started", token_policy="observe-only")
    request = make_request(mission, context, config)
    assert request["token_ceiling"] is None and request["token_policy"] == "observe-only"
    def response(channel, request, sha):
        value = result(request, sha)
        value["usage"].update(tokens=tokens, token_accounting="unknown" if tokens is None else "exact")
        return value
    monkeypatch.setattr(codex_mailbox, "wait_response", response)
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    assert generated.error is None and not generated.infrastructure_error
    assert generated.tokens == tokens and not generated.tokens_upper_bound
    assert (tmp_path / "tree/src/main.c").read_text() == "int received;\n"
    monkeypatch.setattr(shutil, "which", lambda _: "offline-codex")
    argv = command_for(request, tmp_path / "command")
    assert not any("model_context_window" in argument for argument in argv)


def test_missing_native_final_usage_is_unknown_without_an_invented_bound(tmp_path):
    path = tmp_path / "codex.jsonl"
    path.write_text('{"type":"item.completed","item":{"type":"agent_message"}}')
    usage, tools = usage_from_events(path, observe_only=True)
    assert usage["tokens"] is None and usage["token_accounting"] == "unknown" and not tools


class LocalTransfer:
    def __init__(self, channel):
        self.channel = channel

    def local(self, remote):
        suffix = remote.split("/mailbox", 1)[1].lstrip("/")
        return self.channel / suffix

    async def download(self, remote, local):
        shutil.copyfile(self.local(remote), local)
        return {"ok": True, "verifie": True, "remote_sha256": sha256(local.read_bytes())}

    async def upload(self, local, remote):
        target = self.local(remote)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local, target)
        return {"ok": True, "verifie": True}


def test_transport_smoke_uses_zero_model_calls_and_validated_hashes(setup, tmp_path):
    mission, context, config, channel = setup
    request = make_request(mission, context, config)
    request["kind"] = "transport-smoke"
    request_sha = publish_request(channel, request)
    worker = Worker(LocalTransfer(channel), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                    "a" * 32, tmp_path / "worker", None, set(), transport_smoke=True)

    async def execute():
        await worker.hello()
        assert await worker.handle(f"{request['nonce']}.request.json")

    asyncio.run(execute())
    response = wait_response(channel, request, request_sha)
    assert response["data"]["ack"] == request["nonce"]
    assert response["usage"]["llm_calls"] == 0


@pytest.mark.parametrize("with_skill_trace", [False, True])
def test_worker_prioritizes_response_and_defers_diagnostics(setup, tmp_path, with_skill_trace):
    mission, context, config, channel = setup
    request = make_request(mission, context, config)
    request["kind"] = "transport-smoke"
    request_sha = publish_request(channel, request)
    output = tmp_path / "worker"
    local = output / request["nonce"]
    local.mkdir(parents=True)
    (local / "codex.jsonl").write_text("diagnostic only")
    (local / "invocation.json").write_text("{}")
    if with_skill_trace:
        (local / "skills-usage.json").write_text('{"report_status":"reported"}')
    uploads = []

    class OrderedTransfer(LocalTransfer):
        async def upload(self, source, destination):
            uploads.append(destination)
            return await super().upload(source, destination)

    worker = Worker(OrderedTransfer(channel),
        "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox", "a" * 32,
        output, None, set(), transport_smoke=True, defer_diagnostics=True)

    async def execute():
        assert await worker.handle(f"{request['nonce']}.request.json")
        assert len(uploads) == 2
        assert uploads[0].endswith(".response.json")
        assert uploads[1].endswith(".ready.json")
        assert wait_response(channel, request, request_sha)["usage"]["llm_calls"] == 0
        await worker.flush_diagnostics()
        assert len(uploads) == (5 if with_skill_trace else 4)
        assert all("/logs/" in value for value in uploads[2:])
        await worker.flush_diagnostics()
        assert len(uploads) == (5 if with_skill_trace else 4)
        if with_skill_trace:
            assert json.loads((channel / "logs" / f"{request['nonce']}.skills-usage.json").read_text()) == {
                "report_status": "reported"}
        assert not await worker.handle(f"{request['nonce']}.request.json")

    asyncio.run(execute())


def test_worker_crash_does_not_replay_a_potentially_charged_generation(setup, tmp_path, monkeypatch):
    mission, context, config, channel = setup
    request = make_request(mission, context, config)
    request_sha = publish_request(channel, request)
    output = tmp_path / "worker"
    (output / request["nonce"]).mkdir(parents=True)
    atomic_json(output / request["nonce"] / "generation-claimed.json", {"request_sha256": request_sha})
    worker = Worker(LocalTransfer(channel), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                    "a" * 32, output, None, set())
    monkeypatch.setattr("hpc_forest.codex_worker.run_codex", lambda *_: pytest.fail("Request replayed"))
    asyncio.run(worker.handle(f"{request['nonce']}.request.json"))
    response = wait_response(channel, request, request_sha)
    assert response["infrastructure_error"] and "not replayed" in response["error"]
    assert response["usage"]["tokens"] == TOKEN_CEILING


def test_worker_passes_mcp_binding_to_native_generation_and_checks_it_on_restart(setup, tmp_path, monkeypatch):
    mission, context, config, channel = setup
    request = make_request(mission, context, config)
    request_sha = publish_request(channel, request)
    mcp_config = tmp_path / "codex.toml"
    mcp_config.write_text('[mcp_servers.romeo]\ncommand="offline-fixture"')
    output = tmp_path / "worker"
    arguments = (LocalTransfer(channel), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                 "a" * 32, output, None, set())
    worker = Worker(*arguments, model_mcp_config=mcp_config)
    received = []
    def generate(request, sha, *args, romeo_mcp):
        received.append(romeo_mcp.receipt())
        return result(request, sha)
    monkeypatch.setattr("hpc_forest.codex_worker.run_codex", generate)
    assert asyncio.run(worker.handle(f"{request['nonce']}.request.json"))
    assert wait_response(channel, request, request_sha)["error"] is None
    assert received == [worker.romeo_mcp.receipt()]
    Worker(*arguments, model_mcp_config=mcp_config)
    with pytest.raises(InfrastructureError, match="binding changed"):
        Worker(*arguments)
    mcp_config.write_text('[mcp_servers.romeo]\ncommand="changed"')
    with pytest.raises(InfrastructureError, match="binding changed"):
        Worker(*arguments, model_mcp_config=mcp_config)


def test_worker_keeps_documentation_binding_for_native_calls_and_restart(setup, tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    pytest.importorskip("pypdf")
    mission, context, config, channel = setup
    arguments = (LocalTransfer(channel), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                 "a" * 32, tmp_path / "worker", None, set())
    worker = Worker(*arguments, documentation=True)
    received = []
    def generate(request, sha, *args, documentation_mcp):
        received.append(documentation_mcp.receipt())
        return result(request, sha)
    monkeypatch.setattr("hpc_forest.codex_worker.run_codex", generate)
    # Dependency imports are test setup, outside the short transport deadline.
    context["deadline"] = time.time() + 3
    request = make_request(mission, context, config)
    request_sha = publish_request(channel, request)
    assert asyncio.run(worker.handle(f"{request['nonce']}.request.json"))
    assert wait_response(channel, request, request_sha)["error"] is None
    assert received == [worker.documentation_mcp.receipt()]
    Worker(*arguments, documentation=True)
    with pytest.raises(InfrastructureError, match="documentation MCP binding changed"):
        Worker(*arguments)


def test_source_validation_is_atomic_when_one_file_escapes(setup, tmp_path):
    mission, context, config, channel = setup
    candidate = copy.deepcopy(data())
    candidate["files"].append({"path": "../trusted/test.py", "content": "forbidden"})

    def peer():
        while not list((channel / "requests").glob("*.json")):
            time.sleep(0.01)
        path = next((channel / "requests").glob("*.json"))
        request = bounded_json(path)
        publish_response(channel, result(request, sha256(path.read_bytes()), candidate))

    thread = threading.Thread(target=peer)
    thread.start()
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    thread.join(timeout=3)
    assert generated.error and (tmp_path / "tree/src/main.c").read_text() == "int original;\n"


def test_smoke_worker_cannot_answer_an_actual_source_request(setup, tmp_path):
    mission, context, config, channel = setup
    request = make_request(mission, context, config)
    publish_request(channel, request)
    worker = Worker(LocalTransfer(channel), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                    "a" * 32, tmp_path / "worker", None, set(), transport_smoke=True)
    with pytest.raises(InfrastructureError, match="cannot answer"):
        asyncio.run(worker.handle(f"{request['nonce']}.request.json"))


def test_exact_usage_above_reservation_is_not_hidden(setup, tmp_path):
    mission, context, config, channel = setup

    def peer():
        while not list((channel / "requests").glob("*.json")):
            time.sleep(0.01)
        path = next((channel / "requests").glob("*.json"))
        request = bounded_json(path)
        response = result(request, sha256(path.read_bytes()))
        response["usage"]["tokens"] = TOKEN_CEILING + 10
        publish_response(channel, response)

    thread = threading.Thread(target=peer)
    thread.start()
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    thread.join(timeout=3)
    assert generated.tokens == TOKEN_CEILING + 10 and generated.infrastructure_error
    assert (tmp_path / "tree/src/main.c").read_text() == "int original;\n"


def test_worker_end_of_window_budget_stop_is_not_classified_as_transport_failure(setup, tmp_path):
    mission, context, config, channel = setup
    context["deadline"] = time.time() + 2.0
    gate = tmp_path / "gate.json"
    atomic_json(
        gate,
        {
            "status": "deepseek_results_received_and_audited",
            "next_model": MODEL,
            "reasoning_effort": EFFORT,
            "finished_job_ids": [],
            "archives": [],
        },
    )
    worker = Worker(
        LocalTransfer(channel),
        "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
        "a" * 32,
        tmp_path / "worker",
        gate,
        set(),
        transport_smoke=False,
    )

    def peer():
        while not list((channel / "requests").glob("*.json")):
            time.sleep(0.01)
        path = next((channel / "requests").glob("*.json"))
        asyncio.run(worker.handle(path.name))

    thread = threading.Thread(target=peer)
    thread.start()
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    thread.join(timeout=3)
    assert generated.infrastructure_error is False
    assert generated.tokens == 0
    assert generated.usage["llm_calls"] == 0
    assert generated.usage["generation_not_started"] == "search_deadline"



def test_usage_ignores_stderr_noise_merged_into_the_native_log(tmp_path):
    path = tmp_path / "codex.jsonl"
    events = [{"type": "item.completed", "item": "not an object"},
              {"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 30}}]
    noise = [b"null", b"42", b'"plain stderr"', "Exp\u00e9riences".encode("cp1252")]
    path.write_bytes(b"\n".join([*noise, *(json.dumps(e).encode() for e in events)]))
    usage, tools = usage_from_events(path)
    assert usage["tokens"] == 150 and usage["token_accounting"] == "exact" and not tools


def test_native_log_events_are_whole_lines_holding_objects_read_lazily(tmp_path):
    from hpc_forest.codex_conversation import read_events

    path = tmp_path / "codex.jsonl"
    kept = {"type": "thread.started", "note": "a\u2028b"}  # Escaped by json.dumps: one line.
    raw = json.dumps({"type": "turn.completed", "note": "a\u2028b"}, ensure_ascii=False)
    lines = ["[1, 2]", "3", json.dumps(kept), raw, "{", json.dumps({"type": "last"})]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # str.splitlines splits the raw U+2028: neither half is JSON, so that event is dropped.
    assert list(read_events(path)) == [kept, {"type": "last"}]
    path.write_text(json.dumps(kept) + "\n" + "[" * 100000 + "\n", encoding="utf-8")
    events = read_events(path)
    assert next(events) == kept  # A later line is parsed only when the caller reaches it.
    with pytest.raises(RecursionError):
        next(events)
    with pytest.raises(FileNotFoundError):
        list(read_events(tmp_path / "missing.jsonl"))
    with pytest.raises(FileNotFoundError):
        usage_from_events(tmp_path / "missing.jsonl")


def test_a_turn_without_its_native_log_fails_without_being_interrupted(tmp_path):
    from hpc_forest.codex_conversation import first_turn, run_turn, workspace_for

    request = {"conversation": first_turn(), "session_id": "a" * 32, "model": MODEL,
               "reasoning_effort": EFFORT}
    output = tmp_path / "output"

    def invoke():
        output.mkdir()
        return {"error": None, "usage": {"token_accounting": "exact", "tokens": 3,
                                         "events": [{"input_tokens": 2, "output_tokens": 1}]}}

    response = run_turn(request, "1" * 64, output, invoke)
    assert response["error"] == "Native Mother did not identify one persisted conversation"
    assert response["infrastructure_error"] is True and "conversation" not in response
    state = workspace_for(request, output).parent / "state.json"
    assert json.loads(state.read_text(encoding="utf-8"))["status"] == "failed"


USAGE = ["backend", "tokens", "token_accounting", "llm_calls", "model", "reasoning_effort",
         "request_sha256"]
LESSONS = ["memory_lessons", "rejected_memory_lessons"]
LESSON = {"claim": "Blocking helped", "evidence_ids": ["known"], "applicability": "same target",
          "next_experiment": "larger tile"}
UNSEEN = {"index": 1, "reason": "Lesson references unseen or unrelated evidence"}


def memory():
    return {"enabled": True, "max_result_characters": 6000, "remaining_reads": 1,
            "evidence_ids": ["known"]}


def answer(monkeypatch, candidate):
    from hpc_forest import codex_mailbox

    monkeypatch.setattr(codex_mailbox, "wait_response",
                        lambda channel, request, sha: result(request, sha, candidate))


def logged(root):
    return sorted(path.name for path in (root / "logs" / "trial").iterdir())


@pytest.mark.parametrize("action", ["memory", "research"])
def test_mailbox_logs_read_actions_without_touching_source_or_mission(
    setup, tmp_path, monkeypatch, action
):
    mission, context, config, _ = setup
    before = copy.deepcopy(mission)
    candidate = {**data(), "files": []}
    if action == "memory":
        context["memory"] = memory()
        read = {**empty_read(), "operation": "search", "query": "tiling"}
        lessons = [LESSON, {**LESSON, "evidence_ids": ["unseen"]}]
        candidate.update(memory_read=read, memory_lessons=lessons)
        keys, name = [*LESSONS, "memory_request"], "agent-memory-request.json"
    else:
        context["node_research"] = {"enabled": True}
        read = {"queries": ["loop tiling"], "urls": []}
        candidate["research"] = read
        keys, name = ["research_request"], "agent-research-request.json"
    answer(monkeypatch, candidate)
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    assert generated.error is None and generated.tokens == 150
    assert list(generated.usage) == [*USAGE, *keys] and generated.usage[keys[-1]] == read
    if action == "memory":
        assert generated.usage["memory_lessons"] == [LESSON]
        assert generated.usage["rejected_memory_lessons"] == [UNSEEN]
    assert logged(tmp_path) == sorted([name, "codex-request.json", "codex-response.json"])
    assert json.loads((tmp_path / "logs" / "trial" / name).read_bytes()) == read
    assert (tmp_path / "tree/src/main.c").read_text() == "int original;\n" and mission == before


@pytest.mark.parametrize("with_memory", [False, True])
def test_mailbox_logs_the_applied_result_and_keeps_the_commits_of_retained_sources(
    setup, tmp_path, monkeypatch, with_memory
):
    mission, context, config, _ = setup
    mission.sources, mission.source_commits = ["s1", "s2"], ["c1", "c2"]
    files = [{"path": "src/main.c", "content": "int received;\r\n"},
             {"path": "src/sub/new.h", "content": "\xe9"}]
    proposal = {**data(), "hypothesis": "h" * 3001, "transformations": ["blocking"],
                "sources_kept": ["s2"], "files": files}
    candidate = dict(proposal)
    if with_memory:
        context["memory"] = memory()
        candidate.update(memory_read=empty_read(), memory_lessons=[LESSON])
    answer(monkeypatch, candidate)
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    assert generated.error is None
    assert list(generated.usage) == USAGE + (LESSONS if with_memory else [])
    assert logged(tmp_path) == ["agent-result.json", "codex-request.json", "codex-response.json"]
    assert json.loads((tmp_path / "logs" / "trial" / "agent-result.json").read_bytes()) == proposal
    assert (tmp_path / "tree/src/main.c").read_bytes() == b"int received;\r\n"
    assert (tmp_path / "tree/src/sub/new.h").read_bytes() == "\xe9".encode()
    assert mission.hypothesis == "h" * 3000
    assert mission.transformations == {"retained": ["blocking"],
                                       "files": ["src/main.c", "src/sub/new.h"]}
    assert (mission.sources, mission.source_commits) == (["s2"], ["c2"])


@pytest.mark.parametrize("research", [False, True])
def test_mailbox_lessons_survive_a_rejected_edit_but_not_a_rejected_documentation_action(
    setup, tmp_path, monkeypatch, research
):
    mission, context, config, _ = setup
    before = copy.deepcopy(mission)
    context["memory"] = memory()
    candidate = {**data(), "files": [{"path": "../trusted/test.py", "content": "forbidden"}],
                 "memory_read": empty_read(), "memory_lessons": [LESSON]}
    if research:
        context["node_research"] = {"enabled": True}
        candidate["research"] = {"queries": ["loop tiling"], "urls": []}
    answer(monkeypatch, candidate)
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    if research:
        assert generated.error == (
            "Invalid Codex source proposal: A documentation action cannot contain a candidate")
        assert list(generated.usage) == USAGE
    else:
        assert generated.error == ("Invalid Codex source proposal: "
                                   "Local model attempted to write outside allowed source paths")
        assert list(generated.usage) == [*USAGE, *LESSONS]
        assert generated.usage["memory_lessons"] == [LESSON]
        assert generated.usage["rejected_memory_lessons"] == []
    assert logged(tmp_path) == ["codex-request.json", "codex-response.json"]
    assert (tmp_path / "tree/src/main.c").read_text() == "int original;\n" and mission == before


def test_mailbox_lessons_are_kept_with_a_documentation_request(setup, tmp_path, monkeypatch):
    mission, context, config, _ = setup
    before = copy.deepcopy(mission)
    context.update(memory=memory(), node_research={"enabled": True})
    read = {"queries": ["loop tiling"], "urls": []}
    answer(monkeypatch, {**data(), "files": [], "memory_read": empty_read(),
                         "memory_lessons": [LESSON], "research": read})
    generated = CodexMailboxBackend().generate(mission, context, config, tmp_path)
    assert generated.error is None
    assert list(generated.usage) == [*USAGE, *LESSONS, "research_request"]
    assert generated.usage["memory_lessons"] == [LESSON]
    assert generated.usage["rejected_memory_lessons"] == []
    assert generated.usage["research_request"] == read
    assert logged(tmp_path) == ["agent-research-request.json", "codex-request.json",
                                "codex-response.json"]
    assert (tmp_path / "tree/src/main.c").read_text() == "int original;\n" and mission == before


def test_owner_identity_is_checked_by_controller_and_worker_with_their_own_messages(setup, tmp_path):
    channel = setup[3]
    identity = owner_identity("a" * 32, model=MODEL, effort=EFFORT)
    assert list(identity) == ["protocol", "session_id", "model", "reasoning_effort"]
    marker = json.loads((channel / "OWNER.json").read_text())
    assert list(marker) == ["protocol", "session_id", "owner", "model", "reasoning_effort"]
    assert identity == {key: marker[key] for key in identity}
    worker = Worker(LocalTransfer(channel), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                    "a" * 32, tmp_path / "worker", None, set(), transport_smoke=True)
    asyncio.run(worker.hello())
    ready = json.loads((tmp_path / "worker" / "worker-ready.json").read_text())
    assert list(ready)[:5] == [*identity, "mode"] and {key: ready[key] for key in identity} == identity
    for key in identity:
        atomic_json(channel / "OWNER.json", {**marker, key: "changed"})
        with pytest.raises(InfrastructureError, match="^Mailbox ownership/model contract changed$"):
            check_channel(channel, "a" * 32, model=MODEL, effort=EFFORT)
        with pytest.raises(InfrastructureError, match="^The remote channel owner does not match$"):
            asyncio.run(worker.hello())


def test_worker_lists_and_handles_only_exact_request_names(tmp_path):
    name = "a" * 32 + ".request.json"
    names = [name, "A" * 32 + ".request.json", name + "\n", "b" * 31 + ".request.json", name + ".writing"]
    files = RomeoFiles.__new__(RomeoFiles)

    async def listing(tool, **kwargs):
        return {"entries": [{"name": value} for value in names]
                + [{"name": "c" * 32 + ".request.json", "is_dir": True}]}

    files.call = listing
    assert asyncio.run(files.requests("/mailbox")) == [name]
    worker = Worker(LocalTransfer(tmp_path), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                    "a" * 32, tmp_path / "worker", None, set(), transport_smoke=True)
    worker.completed.add("a" * 32)
    assert asyncio.run(worker.handle(name)) is False
    for unsafe in names[1:]:
        with pytest.raises(InfrastructureError, match="^Unsafe request filename$"):
            asyncio.run(worker.handle(unsafe))


def test_generations_that_never_start_share_one_result_across_backends(setup, tmp_path, config, monkeypatch):
    first, second = deadline_not_started(), deadline_not_started()
    assert first == second == Generated(0, {"llm_calls": 0, "generation_not_started": "search_deadline"},
                                        error="Search generation deadline reached before invocation")
    assert first.usage is not second.usage and list(first.usage) == ["llm_calls", "generation_not_started"]
    assert NO_INTEGRATION_SOURCES == "No admissible integration sources"
    monkeypatch.setattr(ollama_backend, "resolve_model", lambda settings: pytest.fail("Model contacted"))
    mission = setup[0]
    expired = {"deadline": time.time() + 60, "generation_deadline": time.time() - 1}
    assert CodexMailboxBackend().generate(mission, expired, setup[2], tmp_path) == first
    assert ollama_backend.OllamaBackend().generate(mission, expired, config, tmp_path) == first
    mission.role = "G"
    for backend in (CodexMailboxBackend(), ollama_backend.OllamaBackend()):
        assert backend.generate(mission, {"sources": []}, config, tmp_path) == Generated(
            error=NO_INTEGRATION_SOURCES)


def test_worker_binds_web_research_for_native_calls_and_restart(setup, tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    pytest.importorskip("pypdf")
    mission, context, config, channel = setup
    arguments = (LocalTransfer(channel), "/scratch/hpc-forest-gpt61sol-max-test/results-1/mailbox",
                 "a" * 32, tmp_path / "worker", None, set())
    worker = Worker(*arguments, web_research=True)
    received = []
    def generate(request, sha, *args, web_mcp):
        received.append(web_mcp.receipt())
        return result(request, sha)
    monkeypatch.setattr("hpc_forest.codex_worker.run_codex", generate)
    context["deadline"] = time.time() + 3
    request = make_request(mission, context, config)
    request_sha = publish_request(channel, request)
    assert asyncio.run(worker.handle(f"{request['nonce']}.request.json"))
    assert wait_response(channel, request, request_sha)["error"] is None
    assert received == [worker.web_mcp.receipt()] and received[0]["server"] == "hpc_web"
    assert (tmp_path / "worker/web/web.sqlite3").is_file()
    Worker(*arguments, web_research=True)
    with pytest.raises(InfrastructureError, match="web research MCP binding changed"):
        Worker(*arguments)
