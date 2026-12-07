"""A selection turn whose answer fails its schema keeps Mother's assembly chain.

Observed on ROMEO (job 852182, 2026-12-07, DeepSeek): in the second assembly round
Mother answered the selection turn with a code proposal (hypothesis, files, ...).
The answer failed its schema ("$ (required)"), "Mother selection failed" ended the
final assembly, and the mission failed although it had six valid trials and a valid
first assembled G. A completed native turn whose answer is rejected now continues the
same thread, as Mother's code turns already did: the selection is recorded as
rejected, Mother retries while turns remain, then the controller's fallback applies.
Transport failures and unverified turns still stop the assembly.
"""
import json
from types import SimpleNamespace

import pytest
from test_memory import fact
from test_memory import memory_db as memory_fixture
from test_memory_integration import campaign
from test_mother_conversation import complete_turn, request_for

from hpc_forest import codex_process
from hpc_forest.codex_conversation import first_turn, next_turn, run_turn
from hpc_forest.core import InfrastructureError
from hpc_forest.integration_policy import _select

memory_db = memory_fixture
REJECTED = ("Codex returned no valid structured proposal: "
            "Response violates the requested JSON schema at $ (required)")
CONTINUATION = {"reason": "invalid_structured_output", "continuation": "same_native_thread"}


@pytest.mark.parametrize("meta_role,recovered", [
    ("mother-memory-selection", True), ("mother-final-assembly", True),
    ("mother-plan-review", False), (None, False)])
def test_rejected_assembly_turns_keep_the_native_thread(tmp_path, meta_role, recovered):
    start = request_for(first_turn())
    first = complete_turn(start, "1" * 64, tmp_path / "first")
    request = {**start, "conversation": next_turn(first["conversation"])}
    if meta_role:
        request["meta_role"] = meta_role
    output = tmp_path / "second"
    output.mkdir()

    def invoke():
        (output / "codex.jsonl").write_text("\n".join(json.dumps(event) for event in [
            {"type": "thread.started", "thread_id": first["conversation"]["thread_id"]},
            {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3}}]))
        return {"data": None, "error": REJECTED, "infrastructure_error": False,
                "rejection": {"reason": "invalid_structured_output"},
                "usage": {"tokens": 10, "token_accounting": "exact",
                          "events": [{"input_tokens": 7, "output_tokens": 3}]}}

    result = run_turn(request, "2" * 64, output, invoke)
    assert result["data"] is None and result["error"] == REJECTED
    if recovered:
        assert result["recovery"] == CONTINUATION
        later = complete_turn({**start, "conversation": next_turn(result["conversation"])},
                              "3" * 64, tmp_path / "third")
        assert later["conversation"]["thread_id"] == first["conversation"]["thread_id"]
        assert later["conversation"]["turn"] == 2
    else:
        assert "conversation" not in result and "recovery" not in result


def selector(memory_db, monkeypatch, outcomes):
    db, store, config, root = memory_db
    fact(store, "baseline-e1")
    slot = db.reserve("search", "selection-fixture")
    monkeypatch.setattr(db, "reserve", lambda *args: slot)
    monkeypatch.setattr("hpc_forest.mother.mother_context", lambda c, m, x: {
        **x, "mother_conversation": {"id": "mother"}})
    monkeypatch.setattr("hpc_forest.memory.context.attach_memory", lambda c, m, x: {
        **x, "memory": {"page": {"items": []}, "catalog": {"items": [], "total": 600}}})
    monkeypatch.setattr("hpc_forest.independent_budget.assembly_admission", lambda db: {"can_read": True})
    seen = []

    def generate(mission, context, config, root):
        seen.append(dict(context["assembly_selection"]))
        return outcomes[len(seen) - 1]

    return SimpleNamespace(db=db, config=config, root=root, backend=SimpleNamespace(generate=generate)), seen


def rejected_turn(**changes):
    value = {"tokens": 0, "tokens_upper_bound": False, "error": REJECTED, "infrastructure_error": False,
             "usage": {"rejected_assembly_continuation": CONTINUATION}}
    return SimpleNamespace(**{**value, **changes})


def test_a_rejected_selection_is_retried_then_falls_back(memory_db, monkeypatch):
    controller, seen = selector(memory_db, monkeypatch, [rejected_turn(), rejected_turn()])
    state = {"steps": [], "selections": []}
    result = _select(controller, {"id": 1, "protocol_id": "p", "base_commit": "base"},
                     {"mean_seconds": 4}, state, 1, {"rounds": 2, "selection_calls_per_round": 2})
    assert [entry["status"] for entry in state["selections"]] == ["rejected", "rejected"]
    assert all(REJECTED in entry["error"] for entry in state["selections"])
    assert "previous_selection_error" not in seen[0]
    assert REJECTED in seen[1]["previous_selection_error"] and seen[1]["must_decide"]
    assert result["action"] == "integrate" and result["controller_fallback"]
    assert result["base_id"] == "baseline-e1"


@pytest.mark.parametrize("turn", [
    rejected_turn(infrastructure_error=True),
    rejected_turn(usage={}),
    rejected_turn(error="Codex failed or exceeded the generation deadline; inspect its log",
                  infrastructure_error=True, usage={}),
])
def test_transport_and_unverified_failures_still_stop_the_assembly(memory_db, monkeypatch, turn):
    controller, _ = selector(memory_db, monkeypatch, [turn])
    state = {"steps": [], "selections": []}
    with pytest.raises(InfrastructureError, match="Mother selection failed"):
        _select(controller, {"id": 1, "protocol_id": "p", "base_commit": "base"},
                {"mean_seconds": 4}, state, 1, {"rounds": 2, "selection_calls_per_round": 2})
    assert state["selections"][0]["status"] == "failed"


def test_unreadable_selection_answer_keeps_the_assembly_and_its_confirmation(
    tmp_path, monkeypatch, need_compiler,
):
    root, controller, fixture = campaign(tmp_path, monkeypatch)
    corrupted = []

    def process(argv, output, log, timeout, **kwargs):
        result = fixture.process(argv, output, log, timeout, **kwargs)
        request = json.loads((output / "request.json").read_text(encoding="utf8"))
        if request.get("meta_role") == "mother-memory-selection" and not corrupted:
            corrupted.append(request["conversation"]["turn"])
            (output / "agent-result.json").write_text("I will now write the integrated code.", encoding="utf8")
        return result

    monkeypatch.setattr(codex_process, "run_process", process)
    with controller:
        state = controller.run()
        post = state["postprocess"]
        assert post["status"] == "complete", post
        assert corrupted == [1]
        assert post["selections"][0]["status"] == "rejected"
        assert "no valid structured proposal" in post["selections"][0]["error"]
        assert post["steps"][0]["outcome"]["correct"] is True
        assembly = [r for r in fixture.calls if r.get("conversation", {}).get("phase") == "assembly"]
        thread = state["forest_plan"]["conversation"]["thread_id"]
        assert len(assembly) >= 2
        assert all(r["conversation"]["thread_id"] == thread for r in assembly)
        assert [r["conversation"]["turn"] for r in assembly] == list(range(1, len(assembly) + 1))
        controller.confirm()
        assert controller.db.get("final_g_confirmation:1")["status"] == "confirmed"
