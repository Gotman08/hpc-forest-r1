"""Persisted timing and accounting reports, without model calls or benchmarks."""

import json

import pytest

from hpc_forest.registry import Registry
from hpc_forest.reporting import _facts, report
from hpc_forest.webapp.campaigns import Campaigns
from hpc_forest.webapp.store import Store


@pytest.mark.parametrize("application", [False, True])
def test_report_distinguishes_admission_deadline_drain_and_postprocessing(tmp_path, finish_started_config, application):
    finish_started_config["budget"]["wall_seconds"] = 1800
    if application:
        finish_started_config["app_protocol"] = {"binary": "program"}
    root = tmp_path / "campaign"
    root.mkdir()
    registry = Registry(root / "registry.sqlite3")
    try:
        registry.set("config", finish_started_config)
        registry.set("current_epoch", 1)
        registry.set("started", 100)
        registry.set("deadline", 1900)
        registry.set("search_closed:1", 1800)
        registry.set("postprocess:1", {"status": "complete", "elapsed_seconds": 50})
        registry.set("confirmation_deadline:1", 2030)
    finally:
        registry.close()
    report(root)
    data = json.loads((root / "report/experiments.json").read_text())
    assert data["timing"]["search_admission_deadline"] == 1720
    assert data["timing"]["search_elapsed_seconds"] == 1700
    assert data["timing"]["drain_seconds"] == 80
    assert data["timing"]["postprocess_elapsed_seconds"] == 50
    assert data["timing"]["confirmation_deadline"] == 2030
    assert set(data["phase_costs"]) == {"search", "postprocess", "confirmation"}
    text = (root / "report/rapport.md").read_text(encoding="utf-8")
    assert ("d'autres cas de correction" in text) is not application
    if application:
        assert "commande de test fournie" in text
        assert "commande complète" in text


def test_application_fills_the_same_report_as_the_one_stored_with_the_campaign(tmp_path, finish_started_config):
    """Two readers, one template: the engine's registry and the application's read-only copy."""
    finish_started_config["budget"]["wall_seconds"] = 1800
    finish_started_config["protocol"].update(search_remeasure=3, tuned_reference_build=["make", "tuned"])
    root = tmp_path / "campaign"
    root.mkdir()
    protocol = "5" * 64
    registry = Registry(root / "registry.sqlite3")
    try:
        for key, value in {
            "config": finish_started_config, "current_epoch": 1, "status": "confirmed",
            "protocol_id": protocol, "started": 1793197067.5, "deadline": 1793198867.5,
            "identity": {"hostname": "node-1", "machine": "x86_64", "compiler": {"flavor": "gcc-compatible"}},
            "search_closed:1": 1793198280.0, "confirmation_finished:1": 1793198476.4,
            "pipeline_finished:1": 1793198480.0,
            "postprocess:1": {"status": "complete", "elapsed_seconds": 50,
                              "search_stop_reason": "budget_exhausted"},
            "final_g_confirmation:1": {"status": "rejected", "experiment_id": "final"},
            "confirmation_remeasure:1": {"winner": "final", "tuned_reference": {"status": "cancelled_budget"}},
            "forest_plan:1": {"children": [{"role": "T1", "subject": "Blocage | cache", "objective": "Mesurer"}]},
            "best_confirmed": {"epoch": 1, "protocol_id": protocol, "experiment_id": "reference",
                               "commit": "a" * 40, "is_baseline": True, "mean_seconds": 0.5,
                               "reference_seconds": 0.5, "improvement_fraction": 0.0},
        }.items():
            registry.set(key, value)
        with registry.connection:
            registry.connection.executemany(
                "INSERT INTO slots(id,phase,purpose,tokens_reserved,tokens_used,usage_known,created,tokens_settled) "
                "VALUES(?,?,'purpose',0,?,?,1,1)",
                [("s1", "search", 1200, 1), ("s2", "search", 300, 0), ("s3", "postprocess", 500, 2),
                 ("s4", "confirmation", 0, 1)])
    finally:
        registry.close()
    stored = report(root).read_text(encoding="utf-8")
    service = Campaigns(Store(tmp_path / "store"))
    shown = service.report(service.register(root, finish_started_config["problem"])["id"])
    # Only the stored file lists the exports written beside it.
    body, files = stored.split("## Fichiers joints\n", 1)
    assert files.startswith("\n- experiments.json : ") and "\n- experiments.csv : un essai par ligne\n" in files
    assert shown == body + files[files.index("## Annexe : essais enregistrés"):]
    for line in ("**Aucun gain confirmé.** À la confirmation, aucune variante n'a atteint le gain minimal exigé : "
                 "le programme initial est conservé et aucun gain n'est annoncé.",
                 "- **Durée totale** : 23 min 29 s (durée cible : 30 min)",
                 "- **Durée de la recherche** : 20 min 12 s", "- **Assemblage final** : rejeté à la confirmation",
                 "- **Machine** : node-1", "- **Identité du protocole** : `5555555555555555`",
                 "- **Remesure en recherche** : 3 paires neuves par gain annoncé",
                 "- **Candidat de la remesure finale** : `final`",
                 "- **Référence optimisée** : non mesurée (budget épuisé)",
                 "| T1 | Blocage \\| cache | 0 | 0 | — |", "| Recherche | 1 500 |", "| Total | 2 000 |",
                 "1 tâche n'a pas de relevé d'usage complet : le total est approché."):
        assert line in shown.splitlines(), line


def test_stored_report_covers_the_current_epoch_like_the_application(tmp_path):
    def row(identifier, epoch, role="T1", **changes):
        return {"id": identifier, "epoch": epoch, "role": role, "budget_phase": "search", "kind": "research",
                "state": "valid", "correct": True, "mean_seconds": 0.1, "commit": identifier * 20,
                "hypothesis": "", "transformations": {}, "sources": [], **changes}

    payload = {
        "config": {"problem": "matmul"}, "status": "confirmed", "protocol_id": "p", "identity": {},
        "best_confirmed": None, "final_g_confirmation": None, "postprocess": None, "forest_plan": None,
        "active_architecture": {"mode": "off"}, "costs": {"tokens_used": 0}, "phase_costs": {},
        "timing": {"started_at": 100, "search_finished_at": None, "confirmation_finished_at": None,
                   "pipeline_finished_at": 400, "target_seconds": 600},
        "experiments": [row("a", 1), row("b", 1, "T2"), row("c", 2, search_remeasure={"status": "completed"}),
                        row("d", 2, "G", budget_phase="postprocess")],
        "confirmation_remeasure": {"winner": "c"},
    }
    (tmp_path / "experiments.csv").write_text("id")
    facts = _facts(payload, 2, tmp_path)
    assert [(trial["id"], trial["phase"], trial["seconds"]) for trial in facts["trials"]] == [
        ("c", "search", 0.1), ("d", "postprocess", 0.1)]
    assert (facts["trial_count"], [tree["role"] for tree in facts["trees"]]) == (2, ["T1"])
    assert facts["timing"] == {"started": 100, "search_finished": None, "finished": 400, "target_seconds": 600}
    assert facts["exports"] == ["experiments.csv : un essai par ligne"]
    assert (facts["name"], facts["epoch"], facts["search_policy"]) == ("matmul", 2, "ab-mcts-a/gaussian")
    assert [trial["search_remeasure"] for trial in facts["trials"]] == [{"status": "completed"}, None]
    assert facts["remeasure"] == {"winner": "c"}
