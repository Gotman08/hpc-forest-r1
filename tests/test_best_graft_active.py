"""best-graft-v1 under the application's settings: active full mode, active memory and the harness.

Reuses the full native pipeline of test_active_pipeline, with its real C builds, TreeQuest and
confirmation, and only changes the frozen settings it starts from.
"""
import copy
import json

import test_active_pipeline as pipeline
import test_mother_conversation as conversation

from hpc_forest import completion
from hpc_forest.forest import BEST_GRAFT
from hpc_forest.registry import Registry

# One more than the other trees' best programs (T1, T2, T3 and Gm1, less the base's tree), so that
# the loop reaches the registry's ideas: the default 3 rounds usually stop before them.
ROUNDS = 4


def test_grafts_keep_their_links_and_evidence_and_reach_registry_ideas(tmp_path, monkeypatch, need_compiler):
    settings = pipeline.persistent_settings

    def graft_settings(path):
        config = settings(path)
        config["forest"]["integration"] = BEST_GRAFT
        return config

    campaign = pipeline.native_campaign

    def application_campaign(path, patch, count):
        # The pipeline freezes its memory and harness settings just before this call.
        frozen = conversation.persistent_settings

        def application(path):
            config = frozen(path)
            config["memory"]["assembly_rounds"] = ROUNDS
            config["harness"]["max_attempts"] = 2  # As webapp/runner_support.py freezes it.
            return config

        patch.setattr(conversation, "persistent_settings", application)
        return campaign(path, patch, count)

    contexts = []
    mission = completion._mission

    def observed(controller, epoch, baseline, state, *, sources=None, merge=None):
        result = mission(controller, epoch, baseline, state, sources=sources, merge=merge)
        contexts.append(copy.deepcopy(result[1]))
        return result

    monkeypatch.setattr(pipeline, "persistent_settings", graft_settings)
    monkeypatch.setattr(pipeline, "native_campaign", application_campaign)
    monkeypatch.setattr(completion, "_mission", observed)
    pipeline.test_live_loop_branches_integrates_closes_and_confirms(tmp_path, monkeypatch, None, False, True)

    root = tmp_path / "campaign"
    db = Registry(root / "registry.sqlite3", readonly=True)
    try:
        post = db.get("postprocess:1")
        assert post["status"] == "complete" and post["integration_policy"] == BEST_GRAFT
        # closure_guards reserve the two code turns of the witness; the other steps stay optional.
        assert post["limits"] == {"limit": ROUNDS, "reserved": 2, "code_calls_per_step": 2 + 3}
        assert db.get("control_contracts")["integration"] == BEST_GRAFT
        assert db.get("final_g_confirmation:1")["experiment_id"] == post["mission_id"]
        assert post["steps"] and len(contexts) == len(post["steps"])
        for number, (step, context) in enumerate(zip(post["steps"], contexts, strict=True), 1):
            row = db.one("SELECT mission,result FROM trials WHERE id=?", (step["mission_id"],))
            trial, outcome = json.loads(row["mission"]), json.loads(row["result"])
            assert step["status"] == "complete" and outcome["correct"] is True
            assert trial["tree_id"] == f"e1:G-graft-{number}" and trial["parent_id"] is None
            assert trial["delegation_parent"] == "R/G" and trial["budget_phase"] == "postprocess"
            assert trial["base_source_id"] == step["base_id"]
            assert trial["sources"] == step["input_ids"] == [step["base_id"], step["candidate_id"]]
            # The graft sees its base and candidate as memory evidence, like its own turn's files.
            assert set(step["input_ids"]) <= set(context["memory"]["evidence_ids"])
            assert context["integration_graft"]["candidate"]["id"] == step["candidate_id"]
            assert context["integration_graft"]["base"]["id"] == step["base_id"]
            assert "integration_pair" not in context and "integration_ideas" not in context
        categories = [step["candidate"]["category"] for step in post["steps"]]
        assert "registry_idea" in categories  # After the other trees' best programs, never before.
        assert categories == sorted(categories, key=["tree_best", "registry_idea"].index)
        idea = next(step for step in post["steps"] if step["candidate"]["category"] == "registry_idea")
        assert idea["candidate"]["effect_on_own_base"]["own_base_id"]
        assert idea["candidate"]["transformations"] and idea["candidate"]["hypothesis"]
    finally:
        db.close()
    label = json.loads((root / "report/experiments.json").read_text(encoding="utf8"))["forest_integration"]
    assert label["mechanism"]["registry_ideas_attempted"] == categories.count("registry_idea") > 0
    assert label["mechanism"]["tree_bests_attempted"] == categories.count("tree_best")
    assert label["mechanism"]["registry_ideas_queued"] >= label["mechanism"]["registry_ideas_attempted"]
    assert "idées du registre essayées" in (root / "report/rapport.md").read_text(encoding="utf8")
