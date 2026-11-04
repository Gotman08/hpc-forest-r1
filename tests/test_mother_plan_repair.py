"""Rejected initial JSON may be corrected, never replayed or accepted as a plan."""
import json
import time
from types import SimpleNamespace

import pytest
from test_memory import memory_db as memory_fixture
from test_mother_conversation import (
    first_turn,
    native_campaign,
    persistent_settings,
    receipt_for,
    request_for,
)
from test_mother_forest import AMPLE_SECONDS, decomposition

from hpc_forest import codex_mailbox as mailbox
from hpc_forest import codex_process, mother
from hpc_forest.codex_conversation import run_turn
from hpc_forest.core import InfrastructureError, digest

memory_db = memory_fixture


@pytest.mark.parametrize("fault", [None, "transport", "forbidden_tool", "runtime", "failed_turn",
                                   "two_terminals", "unproven", "partial", "not_initial"])
def test_rejected_planning_receipt_requires_safe_completed_turn(tmp_path, fault):
    request = {**request_for(first_turn()), "meta_role": "mother-preparation"}
    if fault == "not_initial":
        request["meta_role"] = "mother-investigation"

    def invoke():
        terminal = {"type": "turn.completed", "usage": {"input_tokens": 2, "output_tokens": 1}}
        if fault == "failed_turn":
            terminal = {"type": "turn.failed"}
        events = [{"type": "thread.started", "thread_id": "00000000-0000-0000-0000-000000000010"}, terminal]
        if fault == "two_terminals":
            events.append(terminal)
        (tmp_path / "codex.jsonl").write_text("\n".join(json.dumps(v) for v in events))
        return {"error": "Invalid structured JSON", "data": {} if fault == "partial" else None,
                "infrastructure_error": fault == "transport",
                "rejection": None if fault == "unproven" else {"reason": "invalid_structured_output"},
                "usage": {"tokens": 3, "token_accounting": "exact",
                          "events": [{"input_tokens": 2, "output_tokens": 1}],
                          "forbidden_tool_events": ["shell"] if fault == "forbidden_tool" else [],
                          "tool_runtime_errors": ["Error"] if fault == "runtime" else []}}

    result = run_turn(request, "1" * 64, tmp_path, invoke)
    assert result["error"] and result["usage"]["tokens"] == 3
    assert ("conversation" in result) == (fault is None)
    assert ("recovery" in result) == (fault is None)
    with pytest.raises(InfrastructureError, match="already claimed"):
        run_turn(request, "1" * 64, tmp_path, lambda: pytest.fail("Never replay"))


@pytest.mark.parametrize("failed_repair", [False, True])
def test_initial_plan_correction_precedes_dispatch_and_preserves_native_chain(
    tmp_path, monkeypatch, need_compiler, failed_repair,
):
    # The correction is admitted against the measured forecast, however slow the baseline was.
    root, controller, fixture = native_campaign(tmp_path, monkeypatch, 1, skills=True,
                                                target_id=str(tmp_path), wall_seconds=AMPLE_SECONDS)
    fixture.expire_in_planning = False

    def process(argv, output, log, timeout, **kwargs):
        request = json.loads((output / "request.json").read_text())
        result = fixture.process(argv, output, log, timeout, **kwargs)
        if request.get("meta_role") == "mother-preparation" or (
                failed_repair and request.get("meta_role") == "mother-plan-repair"):
            (output / "agent-result.json").write_text('{"children": [')
        if request.get("meta_role") == "mother-plan-repair":
            assert "resume" in argv and "--ephemeral" not in argv and "--output-schema" in argv
            assert request["conversation"]["turn"] == 1 and request.get("diagnostics") is None
            assert not controller.db.get("forest_plan:1")
            invocation = json.loads((output / "invocation.json").read_text())
            assert not invocation["source_execution_allowed"]
        return result

    monkeypatch.setattr(codex_process, "run_process", process)
    with controller:
        if failed_repair:
            with pytest.raises(InfrastructureError, match="correction failed"):
                controller.run(max_batches=1)
            assert not controller.db.get("forest_plan:1")
            with pytest.raises(InfrastructureError):
                controller.run(max_batches=1)
            assert len(fixture.calls) == 2  # No loop and no fresh conversation.
        else:
            assert controller.run(max_batches=1)["status"] == "checkpointed"
            result = controller.db.get("mother_plan:preparation:1")
            assert result["repaired_initial_plan"] and result["model_calls"] == 2
            assert result["conversation"]["turn"] == 1
            first, repair = fixture.calls[:2]
            assert first["nonce"] != repair["nonce"] and first["schema"] == repair["schema"]
            assert repair["conversation"]["id"] == first["conversation"]["id"]
            original = json.loads((root / "logs" / first["mission_id"] / "result.json").read_text())
            assert original["status"] == "model_or_interface_failure"
            assert original["response"]["data"] is None
            correction = controller.db.get("mother_plan_repair:1")
            assert original["response"]["usage"]["tokens"] == correction["response"]["usage"]["tokens"] == 3
            controller.db.set("deadline", time.time() - 1)
            state = controller.run()
            assert state["postprocess"]["status"] == "complete"
            assert fixture.calls[-1]["conversation"]["thread_id"] == result["conversation"]["thread_id"]
            assert fixture.calls[-1]["conversation"]["turn"] == 2
            before = len(fixture.calls)
            controller.run()
            assert len(fixture.calls) == before


def rejected_plan_fixture(memory_db, monkeypatch, repaired):
    """Persistent planning whose initial JSON is rejected; the correction returns repaired."""
    db, _, _, root = memory_db
    config = persistent_settings(root)
    db.set("config", config)
    (root / "tree" / "src").mkdir(parents=True)
    (root / "tree" / "src" / "main.c").write_text("int main(void) { return 0; }\n")
    calls = []

    def receive(channel, request, sha):
        calls.append(request["meta_role"])
        reply = {"conversation": receipt_for(request, sha),
                 "usage": {"tokens": 3, "token_accounting": "exact", "llm_calls": 1}}
        if request["meta_role"] != "mother-preparation":
            return {**reply, "data": repaired}
        rejection = {"reason": "invalid_structured_output"}
        return {**reply, "error": "Invalid structured JSON", "data": None, "rejection": rejection,
                "recovery": {**rejection, "continuation": "same_native_thread"}}

    monkeypatch.setattr(mailbox, "publish_request", lambda channel, request: digest(request))
    monkeypatch.setattr(mailbox, "wait_response", receive)
    controller = SimpleNamespace(db=db, config=config, root=root, statement="Offline fixture")
    mission = SimpleNamespace(id="mother-root-e1", epoch=1, worktree=str(root / "tree"))
    return controller, mission, calls


def initial_plan(controller, mission):
    return mother.plan_for(controller, mission, {"deadline_policy": "finish-started"}, "preparation")


@pytest.mark.parametrize("frozen", [False, True])
def test_runtime_replaced_validator_governs_plan_repair(memory_db, monkeypatch, frozen):
    # Controlled studies replace mother.validated_plan to freeze the initial plan.
    controller, mission, calls = rejected_plan_fixture(memory_db, monkeypatch, decomposition(3))
    validate, expected = mother.validated_plan, decomposition(2)

    def unchanged(value, roles=None, *, choose_trees=False):
        result = validate(value, roles, choose_trees=choose_trees)
        if choose_trees and result != expected:
            raise InfrastructureError("Mother changed the frozen initial plan; research must not start")
        return result

    if frozen:
        monkeypatch.setattr(mother, "validated_plan", unchanged)
        with pytest.raises(InfrastructureError, match="correction failed: Mother changed the frozen"):
            initial_plan(controller, mission)
        assert controller.db.get("mother_plan_repair:1")["status"] == "failed_not_replayed"
    else:
        result = initial_plan(controller, mission)
        assert result["repaired_initial_plan"] and result["plan"] == decomposition(3)
    assert calls == ["mother-preparation", "mother-plan-repair"]


def test_plan_for_hands_repair_the_current_mother_validator(memory_db, monkeypatch):
    controller, mission, calls = rejected_plan_fixture(memory_db, monkeypatch, decomposition(1))
    seen = []

    def replaced(value, roles=None, *, choose_trees=False):
        return value

    def repair(controller, epoch, request, result, validate=None):
        seen.append(validate)
        return result

    monkeypatch.setattr(mother, "validated_plan", replaced)
    monkeypatch.setattr(mother, "repair_plan", repair)
    assert initial_plan(controller, mission)["status"] == "model_or_interface_failure"
    assert calls == ["mother-preparation"]
    assert len(seen) == 1 and seen[0] is replaced is mother.validated_plan
