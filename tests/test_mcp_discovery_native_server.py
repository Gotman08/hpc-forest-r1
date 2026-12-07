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


# Ablation v4 mission 0867b325 (2026-12-07): a DeepSeek Mother sent the text "null" as
# server and cursor. Codex 0.164 failed the lookup of an unknown server "null". These
# are the exact observed events; the guard ended the investigation for them.
NULL_SERVER = [
    {"type": "item.started", "item": {"id": "item_30", "type": "mcp_tool_call", "server": "null",
     "tool": "list_mcp_resources", "arguments": {"cursor": "null", "server": "null"},
     "result": None, "error": None, "status": "in_progress"}},
    {"type": "item.completed", "item": {"id": "item_30", "type": "mcp_tool_call", "server": "null",
     "tool": "list_mcp_resources", "arguments": {"cursor": "null", "server": "null"}, "result": None,
     "error": {"message": "resources/list failed: unknown MCP server 'null'"}, "status": "failed"}},
    {"type": "item.started", "item": {"id": "item_31", "type": "mcp_tool_call", "server": "null",
     "tool": "list_mcp_resource_templates", "arguments": {"cursor": "null", "server": "null"},
     "result": None, "error": None, "status": "in_progress"}},
    {"type": "item.completed", "item": {"id": "item_31", "type": "mcp_tool_call", "server": "null",
     "tool": "list_mcp_resource_templates", "arguments": {"cursor": "null", "server": "null"}, "result": None,
     "error": {"message": "resources/templates/list failed: unknown MCP server 'null'"}, "status": "failed"}},
]


def _replay(tmp_path, events, *, documentation=True, diagnostics=True):
    log = tmp_path / "observed.jsonl"
    events = [*events, {"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 3}}]
    log.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    return usage_from_events(log, allow_documentation=documentation,
                             diagnostic_tools=DIAGNOSTIC_TOOLS if diagnostics else ())


def test_observed_failed_lookup_of_a_null_server_is_allowed(tmp_path):
    usage, forbidden = _replay(tmp_path, NULL_SERVER)
    assert not forbidden and usage["forbidden_tool_events"] == []
    assert [call["allowed"] for call in usage["mcp_tool_calls"]] == [True, True]


@pytest.mark.parametrize("change", [
    {"status": "completed", "result": {"content": []}},
    {"result": {"content": [{"type": "text", "text": "resources"}]}},
    {"status": "completed"},
    {"arguments": {"server": "null", "uri": "file:///private"}},
    {"arguments": {"server": "null", "cursor": 3}},
    {"arguments": {"server": "hpc_docs"}},
    {"arguments": {}},
    {"server": "hpc_docs"},
    {"tool": "read_mcp_resource"},
    {"type": "command_execution"},
])
def test_the_null_server_form_stays_narrow(tmp_path, change):
    item = {**NULL_SERVER[1]["item"], **change}
    assert _replay(tmp_path, [{"type": "item.completed", "item": item}])[1]


def test_the_null_server_form_needs_a_bound_mcp_server(tmp_path):
    assert _replay(tmp_path, NULL_SERVER, documentation=False, diagnostics=False)[1]
