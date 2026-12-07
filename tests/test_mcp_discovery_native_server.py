"""Codex 0.164 reports built-in MCP discovery under the inspected server.

Observed on ROMEO (ablation mission 73ed48e2, 2026-12-07): a DeepSeek Mother
called list_mcp_resources and list_mcp_resource_templates; Codex reported them as
{"server": "hpc_diagnostics", "tool": "list_mcp_resources",
 "arguments": {"server": "hpc_diagnostics"}}. The guard only knew the older
"codex" server form, so a read-only discovery failed the whole turn.
"""
import json

import pytest

from hpc_forest.codex_process import usage_from_events

DIAGNOSTIC_TOOLS = ("diagnostic_capabilities", "diagnostic_read")


def _usage(tmp_path, items, *, romeo=False, documentation=True, diagnostics=True):
    log = tmp_path / "native.jsonl"
    events = []
    for item in items:
        events += [{"type": "item.started", "item": {**item, "status": "in_progress"}},
                   {"type": "item.completed", "item": {**item, "status": "completed"}}]
    events.append({"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 3}})
    log.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    return usage_from_events(log, allow_romeo_mcp=romeo, allow_documentation=documentation,
                             diagnostic_tools=DIAGNOSTIC_TOOLS if diagnostics else ())


def test_observed_romeo_discovery_is_allowed(tmp_path):
    items = [
        {"id": "item_3", "type": "mcp_tool_call", "server": "hpc_diagnostics",
         "tool": "diagnostic_capabilities", "arguments": {"probe": True}},
        {"id": "item_21", "type": "mcp_tool_call", "server": "hpc_diagnostics",
         "tool": "list_mcp_resources", "arguments": {"server": "hpc_diagnostics"}},
        {"id": "item_22", "type": "mcp_tool_call", "server": "hpc_diagnostics",
         "tool": "list_mcp_resource_templates", "arguments": {"server": "hpc_diagnostics"}},
        {"id": "item_23", "type": "mcp_tool_call", "server": "hpc_docs",
         "tool": "list_mcp_resources", "arguments": {"server": "hpc_docs"}},
    ]
    usage, forbidden = _usage(tmp_path, items)
    assert not forbidden
    assert usage["forbidden_tool_events"] == []
    assert [call["allowed"] for call in usage["mcp_tool_calls"]] == [True] * 4


@pytest.mark.parametrize("tool", ["list_mcp_resources", "list_mcp_resource_templates"])
@pytest.mark.parametrize("server,arguments,documentation,diagnostics,allowed", [
    ("hpc_docs", {"server": "hpc_docs", "cursor": "next"}, True, False, True),
    ("hpc_diagnostics", {"server": "hpc_diagnostics"}, False, True, True),
    # The inspected server must be bound and must be the one named in the arguments.
    ("hpc_docs", {"server": "hpc_docs"}, False, True, False),
    ("hpc_diagnostics", {"server": "hpc_diagnostics"}, True, False, False),
    ("hpc_docs", {"server": "hpc_diagnostics"}, True, True, False),
    ("hpc_docs", {}, True, True, False),
    ("hpc_docs", {"server": None}, True, True, False),
    ("other", {"server": "other"}, True, True, False),
    ("romeo", {"server": "romeo"}, True, True, False),
    # No other argument, and only a textual cursor.
    ("hpc_docs", {"server": "hpc_docs", "uri": "file:///private"}, True, True, False),
    ("hpc_docs", {"server": "hpc_docs", "cursor": 42}, True, True, False),
    ("hpc_docs", None, True, True, False),
])
def test_native_server_form_is_limited_to_bound_servers(
    tmp_path, tool, server, arguments, documentation, diagnostics, allowed,
):
    item = {"id": "call", "type": "mcp_tool_call", "server": server, "tool": tool,
            "arguments": arguments}
    usage, forbidden = _usage(tmp_path, [item], documentation=documentation, diagnostics=diagnostics)
    assert forbidden is not allowed
    assert usage["mcp_tool_calls"][0]["allowed"] is allowed


@pytest.mark.parametrize("kind,server,tool", [
    ("mcp_tool_call", "hpc_docs", "read_mcp_resource"),
    ("mcp_tool_call", "hpc_diagnostics", "exec_command"),
    ("command_execution", "hpc_docs", "list_mcp_resources"),
    ("file_change", "hpc_diagnostics", "list_mcp_resource_templates"),
])
def test_native_server_form_does_not_authorize_other_actions(tmp_path, kind, server, tool):
    item = {"id": "call", "type": kind, "server": server, "tool": tool,
            "arguments": {"server": server}}
    assert _usage(tmp_path, [item])[1]


def test_unhashable_server_is_refused_without_crashing(tmp_path):
    item = {"id": "call", "type": "mcp_tool_call", "server": ["hpc_docs"],
            "tool": "list_mcp_resources", "arguments": {"server": "hpc_docs"}}
    assert _usage(tmp_path, [item])[1]
