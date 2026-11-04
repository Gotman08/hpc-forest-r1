"""Keep the advertised Mother text contract aligned with accepted plans."""
import pytest

from hpc_forest.core import InfrastructureError
from hpc_forest.mother import INVESTIGATION_SCHEMA, plan_for, render_plan, validated_plan
from hpc_forest.mother_review import review_messages, revise


@pytest.mark.parametrize("field", ["analysis", "G", "subject", "objective"])
@pytest.mark.parametrize("length", [17_873, 20_000, 20_001])
def test_decomposition_text_boundary(field, length):
    plan = {"analysis": "Measured evidence", "G": "Integrate valid programs",
            "children": [{"subject": "Research subject", "objective": "Research objective"}]}
    target = plan["children"][0] if field in {"subject", "objective"} else plan
    target[field] = "x" * length
    if length <= 20_000:
        assert validated_plan(plan, choose_trees=True) == plan
    else:
        with pytest.raises(InfrastructureError):
            validated_plan(plan, choose_trees=True)


@pytest.mark.parametrize("roles", [None, ["T1"]])
def test_fixed_and_recorded_role_plans_accept_twenty_thousand_characters(roles):
    keys = ["analysis", "G", *(roles if roles is not None else ["A", "B", "C"])]
    plan = dict.fromkeys(keys, "x" * 20_000)
    assert validated_plan(plan, roles) == plan
    plan["G"] += "x"
    with pytest.raises(InfrastructureError, match="bounded text contract"):
        validated_plan(plan, roles)


@pytest.mark.parametrize("phase", ["investigation", "preparation", "synthesis"])
@pytest.mark.parametrize("roles,choose_trees", [(None, False), (["T1"], False), ([], True)])
def test_generation_announces_the_same_text_limit(phase, roles, choose_trees):
    rendered = render_plan(phase, {}, "Problem statement", {}, roles=roles, choose_trees=choose_trees)
    assert "20000" in rendered["messages"][0]["content"]

    def check_strings(schema):
        if schema.get("type") == "string":
            assert schema["maxLength"] == 20_000
        for child in schema.get("properties", {}).values():
            check_strings(child)
        if "items" in schema:
            check_strings(schema["items"])

    check_strings(rendered["schema"])


@pytest.mark.parametrize("field", INVESTIGATION_SCHEMA["required"])
@pytest.mark.parametrize("length", [20_000, 20_001])
def test_investigation_report_text_boundary(mother_setup, monkeypatch, field, length):
    # plan_for checks the report itself; the schema bound alone does not reject a reply.
    controller, mission, context = mother_setup
    report = dict.fromkeys(INVESTIGATION_SCHEMA["required"], "Measured evidence")
    report[field] = "x" * length
    monkeypatch.setattr("hpc_forest.mother.mailbox.publish_request", lambda *_: "a" * 64)
    monkeypatch.setattr("hpc_forest.mother.mailbox.wait_response", lambda *_: {
        "usage": {"token_accounting": "exact", "tokens": 17, "llm_calls": 1}, "data": report})
    result = plan_for(controller, mission, context, "investigation")
    if length <= 20_000:
        assert (result["status"], result["plan"]) == ("complete", report)
    else:
        assert result["status"] == "invalid_model_plan" and "plan" not in result
        assert result["error"] == "Mother returned an invalid investigation report"


def test_review_can_return_a_twenty_thousand_character_objective():
    plan = {"analysis": "Evidence", "G": "Integration",
            "children": [{"subject": "Subject", "objective": "Objective"}]}
    page = [{"role": "T1", **plan["children"][0]}]
    rendered = review_messages(page, 1, "")
    properties = rendered["schema"]["properties"]["revisions"]["items"]["properties"]
    assert properties["subject"]["maxLength"] == properties["objective"]["maxLength"] == 20_000
    value = {"analysis": "Review", "shared_assumptions": "", "revisions": [
        {"role": "T1", "subject": "Subject", "objective": "x" * 20_000}]}
    assert len(revise(plan, page, value)["children"][0]["objective"]) == 20_000
    value["revisions"][0]["objective"] += "x"
    with pytest.raises(InfrastructureError):
        revise(plan, page, value)
