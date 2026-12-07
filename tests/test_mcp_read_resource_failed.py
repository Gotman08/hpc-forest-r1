"""A failed read_mcp_resource on a bound Forest server reads nothing.

Observed on ROMEO (job 852277, Amazon Ergo): a generator called Codex's built-in
read_mcp_resource on hpc_docs and on hpc_diagnostics. Forest's servers publish no
resource: Codex failed the read ("Unknown resource") and nothing was read, but the
guard ended the turn as an infrastructure error. Only that failed form is accepted.
"""
import json

import pytest

from hpc_forest.codex_process import usage_from_events

DIAGNOSTIC_TOOLS = ("diagnostic_capabilities", "diagnostic_read")
CALL = {"id": "item_5", "type": "mcp_tool_call", "server": "hpc_docs", "tool": "read_mcp_resource",
        "arguments": {"server": "hpc_docs", "uri": "hpc-docs://catalog"}, "result": None}
OBSERVED = [
    {"type": "item.started", "item": {**CALL, "error": None, "status": "in_progress"}},
    {"type": "item.completed", "item": {**CALL, "status": "failed", "error": {"message": (
        "resources/read failed: resources/read failed for `hpc_docs` (hpc-docs://catalog): "
        "Mcp error: 0: Unknown resource: hpc-docs://catalog")}}},
]


def _replay(tmp_path, events, *, documentation=True, diagnostics=True):
    log = tmp_path / "observed.jsonl"
    events = [*events, {"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 3}}]
    log.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    return usage_from_events(log, allow_documentation=documentation,
                             diagnostic_tools=DIAGNOSTIC_TOOLS if diagnostics else ())


def _with(change):
    return [{**event, "item": {**event["item"], **change}} for event in OBSERVED]


def test_observed_failed_read_is_allowed(tmp_path):
    usage, forbidden = _replay(tmp_path, OBSERVED)
    assert not forbidden and usage["forbidden_tool_events"] == []
    assert [call["allowed"] for call in usage["mcp_tool_calls"]] == [True]


def test_failed_read_on_the_diagnostics_server_is_allowed(tmp_path):
    events = _with({"server": "hpc_diagnostics", "arguments": {"server": "hpc_diagnostics", "uri": "x://y"}})
    assert not _replay(tmp_path, events)[1]


@pytest.mark.parametrize("change,documentation,diagnostics", [
    # A read that returned something is refused, whatever its status.
    ({"result": {"contents": [{"text": "secret"}]}}, True, True),
    ({"status": "completed"}, True, True),
    # The server must be bound and named identically in the arguments.
    ({}, False, True),
    ({"arguments": {"server": "hpc_diagnostics", "uri": "x://y"}}, True, True),
    ({"server": "romeo", "arguments": {"server": "romeo", "uri": "x://y"}}, True, True),
    ({"server": "null", "arguments": {"server": "null", "uri": "x://y"}}, True, True),
    # Exactly a server and a textual uri.
    ({"arguments": {"server": "hpc_docs"}}, True, True),
    ({"arguments": {"server": "hpc_docs", "uri": 3}}, True, True),
    ({"arguments": {"server": "hpc_docs", "uri": "x://y", "cursor": "c"}}, True, True),
    ({"arguments": None}, True, True),
])
def test_any_other_resource_read_is_refused(tmp_path, change, documentation, diagnostics):
    usage, forbidden = _replay(tmp_path, _with(change), documentation=documentation, diagnostics=diagnostics)
    assert forbidden
