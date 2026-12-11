"""The end-of-campaign report: a fixed template filled from recorded facts, never by a model."""
import copy

import pytest

from hpc_forest.final_report import (
    FILES,
    HYPOTHESIS,
    SCHEMA,
    STATEMENT,
    STATEMENTS,
    SUBJECT,
    fill,
    markdown,
    outcome,
    research_trees,
    seconds,
)

BEST = {"epoch": 1, "protocol_id": "p", "experiment_id": "b2", "commit": "c" * 40,
        "reference_seconds": 0.2, "mean_seconds": 0.05, "is_baseline": False}
TITLES = ["Résultat", "Ce qui a changé", "Déroulement", "Conditions de mesure",
          "Fiabilité des mesures", "Arbres de recherche", "Coûts", "Limites de lecture"]


def trial(identifier, role="T1", **changes):
    return {"id": identifier, "role": role, "phase": "search", "kind": "research", "state": "valid",
            "correct": True, "seconds": 0.1, "commit": identifier * 20, "hypothesis": "",
            "transformations": {}, "sources": [], **changes}


def campaign(**changes):
    costs = {"slots": 4, "tokens_used": 1500, "unknown_usage_calls": 0, "bounded_usage_calls": 0}
    return {
        "name": "demo", "status": "confirmed", "epoch": 1, "protocol_id": "p",
        "config": {"backend": "codex", "codex": {"model": "gpt-6-luna", "reasoning_effort": "max"},
                   "protocol": {"repetitions": 3, "confirmation_repetitions": 5}, "minimum_gain": 0.03},
        "identity": {"hostname": "romeo-c040", "machine": "x86_64", "compiler": {"flavor": "gcc"}},
        "search_policy": "ab-mcts-a/gaussian", "best_confirmed": dict(BEST),
        "final_g": {"status": "confirmed", "experiment_id": "g1"},
        "postprocess": {"status": "complete", "elapsed_seconds": 95.4,
                        "search_stop_reason": "budget_exhausted"},
        "trees": [{"role": "T1", "subject": "Vectoriser la boucle"}, {"role": "T2"}],
        "trials": [
            trial("a1"), trial("a2", state="incorrect", correct=False, seconds=None),
            trial("b1", "T2", state="infrastructure_error", correct=None, seconds=None, commit=None),
            trial("b2", "T2", seconds=0.05, hypothesis="Aligner les tampons réduit les défauts de cache.",
                  transformations={"files": ["src/kernel.c"], "retained": ["Aligner sur 64 octets."]}),
            trial("g1", "G", phase="postprocess", seconds=0.06, sources=["a1", "b2"]),
        ],
        "trial_count": 5,
        "costs": {"total": costs, "phases": {
            "search": {**costs, "tokens_used": 1000}, "postprocess": {**costs, "tokens_used": 500},
            "confirmation": {**costs, "tokens_used": 0}}},
        "timing": {"started": 1793197067.5, "search_finished": 1793198280.0,
                   "finished": 1793198476.4, "target_seconds": 1800},
        **changes,
    }


def section(report, title):
    return next(item for item in report["sections"] if item["title"] == title)


def fields(report, title):
    return {row["label"]: row["value"] for block in section(report, title)["blocks"]
            if block["kind"] == "fields" for row in block["rows"]}


def texts(report, title):
    return [block["text"] for block in section(report, title)["blocks"] if block["kind"] == "note"]


def table(report, title):
    return next(block for block in section(report, title)["blocks"] if block["kind"] == "table")


@pytest.mark.parametrize(("status", "change", "state", "confirmed"), [
    ("confirmed", {}, "confirmed", True),
    ("confirmed", {"is_baseline": True, "mean_seconds": 0.2}, "no_gain", True),
    ("confirmed", {"mean_seconds": 0.3}, "no_gain", True),
    ("confirmed", {"median_seconds": 0.3, "reference_median_seconds": 0.25}, "no_gain", True),
    ("confirmed", {"epoch": 2}, "unconfirmed", False),
    ("confirmed", {"protocol_id": "other"}, "unconfirmed", False),
    ("confirmed", {"mean_seconds": 0}, "unconfirmed", False),
    ("confirmed", {"mean_seconds": float("nan")}, "unconfirmed", False),
    ("confirmed", {"reference_seconds": True}, "unconfirmed", False),
    ("searching", {}, "running", True),
    ("postprocessing", {"epoch": 2}, "confirming", False),
    ("failed", {}, "failed", True),
    ("confirmation_failed", {"epoch": 2}, "unconfirmed", False),
])
def test_outcome_keeps_one_rule_for_states_and_confirmed_times(status, change, state, confirmed):
    result = outcome(status, {**BEST, **change}, 1, "p")
    assert result["state"] == state
    assert (result["best"] is not None) is confirmed
    assert (result["seconds"] is not None) is (result["reference_seconds"] is not None) is confirmed
    assert outcome(status, None, 1, "p")["best"] is None


def test_outcome_decides_on_the_medians_when_the_protocol_recorded_them():
    result = outcome("confirmed", {**BEST, "median_seconds": 0.04, "reference_median_seconds": 0.16}, 1, "p")
    assert (result["reference_seconds"], result["seconds"]) == (0.16, 0.04)


def test_confirmed_campaign_fills_every_section_from_its_records():
    facts = campaign()
    before = copy.deepcopy(facts)
    report = fill(facts)
    assert facts == before and fill(facts) == report  # No clock, no randomness, no mutation.
    assert report["schema"] == SCHEMA and report["name"] == "demo"
    assert (report["state"], report["verdict"]) == ("confirmed", "Gain confirmé")
    assert report["summary"] == ("Le programme retenu est 4 fois plus rapide que le programme initial : "
                                 "50 ms au lieu de 200 ms, soit 75 % de temps en moins.")
    assert [item["title"] for item in report["sections"]] == TITLES + ["Annexe : essais enregistrés"]
    assert fields(report, "Résultat") == {
        "Temps du programme initial": "200 ms", "Temps de la version retenue": "50 ms",
        "Accélération": "4 ×", "Temps gagné": "75 %",
        "Calcul des temps": "moyenne des mesures de confirmation",
        "Version retenue": "Variante de l'arbre T2", "Identifiant": "b2", "Commit": "c" * 12}
    changes = section(report, "Ce qui a changé")["blocks"]
    assert [block["kind"] for block in changes] == ["fields", "list", "quote", "note"]
    assert changes[0]["rows"] == [{"label": "Fichiers modifiés", "value": "src/kernel.c", "code": True}]
    assert changes[1] == {"kind": "list", "title": "Transformations déclarées",
                          "items": ["Aligner sur 64 octets."]}
    assert changes[2]["text"] == "Aligner les tampons réduit les défauts de cache."
    assert "enregistrés par le générateur" in changes[3]["text"]
    assert fields(report, "Déroulement") == {
        "Début": "28 octobre 2026, 14:17 UTC", "Fin": "28 octobre 2026, 14:41 UTC",
        "Durée totale": "23 min 29 s (durée cible : 30 min)", "Durée de la recherche": "20 min 12 s",
        "Durée de l'assemblage final": "1 min 35 s", "Arrêt de la recherche": "budget de recherche atteint",
        "Essais enregistrés": "5 (3 corrects, 1 incorrect, 1 sans verdict)",
        "Assemblage final": "confirmé correct, non retenu"}
    assert fields(report, "Conditions de mesure") == {
        "Machine": "romeo-c040", "Processeur": "—", "Cœurs alloués": "—", "Architecture": "x86_64",
        "Compilateur": "gcc",
        "Modèle": "gpt-6-luna, effort max", "Générateurs associés": "aucun",
        "Recherche": "ab-mcts-a/gaussian", "Protocole": "version 1",
        "Identité du protocole": "p", "Graine": "—", "Répétitions": "3 par essai, 5 en confirmation",
        "Gain minimal exigé": "3 %"}
    assert fields(report, "Fiabilité des mesures") == {
        "Remesure en recherche": "absente de cette campagne", "Essais remesurés": "0",
        "Gain gardé après remesure": "—", "Gain moyen au tri puis après remesure": "—",
        "Candidat de la remesure finale": "—", "Charges réservées": "aucune",
        "Référence optimisée": "non demandée"}
    assert texts(report, "Fiabilité des mesures") == []
    assert table(report, "Arbres de recherche")["rows"] == [
        ["T1", "Vectoriser la boucle", "2", "1", "100 ms"], ["T2", "—", "2", "1", "50 ms"],
        ["Intégrations", "Programmes combinés, évalués séparément des arbres", "1", "1", "60 ms"]]
    assert table(report, "Coûts")["rows"] == [
        ["Recherche", "1\u00a0000"], ["Assemblage final", "500"], ["Confirmation", "0"],
        ["Total", "1\u00a0500"]]
    assert table(report, "Annexe : essais enregistrés")["rows"][2:] == [
        ["b1", "T2", "recherche", "erreur d'infrastructure", "—", "—"],
        ["b2", "T2", "recherche", "correct", "50 ms", "b2" * 6],
        ["g1", "G", "assemblage final", "correct", "60 ms", "g1" * 6]]
    assert [item["title"] for item in fill(facts, annex=False)["sections"]] == TITLES
    assert [item["title"] for item in fill({**facts, "exports": ["experiments.csv : un essai par ligne"]},
                                           annex=False)["sections"]] == TITLES + ["Fichiers joints"]


@pytest.mark.parametrize("facts", [
    campaign(), campaign(status="searching", best_confirmed=None), campaign(best_confirmed=None),
    campaign(best_confirmed={**BEST, "is_baseline": True, "mean_seconds": 0.2}),
    {"trials": []}, {},
], ids=["confirmed", "running", "unconfirmed", "baseline", "bare", "empty"])
def test_template_keeps_its_sections_and_labels_whatever_the_campaign(facts):
    report, reference = fill(facts, annex=False), fill(campaign(), annex=False)
    assert [item["title"] for item in report["sections"]] == TITLES
    for title in ("Déroulement", "Conditions de mesure", "Fiabilité des mesures"):
        assert list(fields(report, title)) == list(fields(reference, title))
    assert set(fields(report, "Résultat")) <= set(fields(reference, "Résultat"))
    assert markdown(report).startswith("# Rapport de fin de campagne\n")


def test_retained_initial_program_is_never_reported_as_a_gain():
    report = fill(campaign(best_confirmed={**BEST, "experiment_id": "baseline-1", "is_baseline": True,
                                           "mean_seconds": 0.2}))
    assert (report["state"], report["verdict"]) == ("no_gain", "Aucun gain confirmé")
    assert "aucun gain n'est annoncé" in report["summary"] and "fois plus rapide" not in report["summary"]
    result = fields(report, "Résultat")
    assert (result["Accélération"], result["Temps gagné"], result["Version retenue"]) == (
        "1 ×", "aucun", "Programme initial")
    assert "Identifiant" not in result
    assert texts(report, "Ce qui a changé") == [
        "Le programme initial est conservé tel quel : aucun fichier n'est modifié."]
    slower = fill(campaign(best_confirmed={**BEST, "mean_seconds": 0.25}))
    assert slower["state"] == "no_gain" and "250 ms contre 200 ms" in slower["summary"]
    assert fields(slower, "Résultat")["Temps gagné"] == "aucun (25 % de temps en plus)"


@pytest.mark.parametrize(("status", "verdict", "words"), [
    ("confirmation_failed", "Résultat non confirmé", "aucun gain ni code optimisé n'est annoncé"),
    ("searching", "Recherche en cours", "provisoire"),
    ("postprocessing", "Confirmation en cours", "provisoire"),
    ("failed", "Campagne interrompue", "n'annonce aucun résultat final"),
])
def test_unfinished_or_unconfirmed_campaign_announces_no_result(status, verdict, words):
    report = fill(campaign(status=status, best_confirmed=None, final_g=None, postprocess=None,
                           timing={"started": 1793197067.5}))
    assert report["verdict"] == verdict and words in report["summary"]
    assert fields(report, "Résultat") == {
        "Temps du programme initial": "—", "Temps de la version retenue": "—", "Accélération": "—",
        "Temps gagné": "—", "Version retenue": "aucune"}
    assert texts(report, "Ce qui a changé") == [
        "Aucune version n'est retenue : il n'y a aucune modification à décrire."]
    progress = fields(report, "Déroulement")
    assert (progress["Fin"], progress["Durée totale"], progress["Arrêt de la recherche"]) == ("—", "—", "—")
    assert progress["Assemblage final"] == "sans objet"


def test_earlier_confirmation_of_a_running_campaign_is_labelled_as_such():
    report = fill(campaign(status="searching"))
    assert report["state"] == "running" and "fois plus rapide" not in report["summary"]
    assert fields(report, "Résultat")["Accélération"] == "4 ×"
    assert texts(report, "Résultat") == [
        "Ces valeurs sont celles de la dernière confirmation enregistrée, antérieure à l'état actuel "
        "de la campagne."]


def test_protocol_two_shows_its_median_and_its_gain_bound():
    best = {**BEST, "statistic": "median", "median_seconds": 0.04, "reference_median_seconds": 0.16,
            "improvement_lower_bound": 0.7123}
    result = fields(fill(campaign(best_confirmed=best, config={"protocol": {"version": 2}})), "Résultat")
    assert (result["Calcul des temps"], result["Borne basse du gain à 95 %"]) == (
        "médiane des mesures de confirmation", "71,2 %")
    assert (result["Temps du programme initial"], result["Temps de la version retenue"]) == ("160 ms", "40 ms")
    unbounded = fields(fill(campaign(best_confirmed={**best, "improvement_lower_bound": None})), "Résultat")
    assert unbounded["Borne basse du gain à 95 %"] == "non établie"


@pytest.mark.parametrize(("final_g", "postprocess", "completion", "expected"), [
    ({"status": "confirmed", "experiment_id": "b2"}, {"status": "complete"}, {}, "confirmé correct et retenu"),
    ({"status": "rejected", "experiment_id": "g1"}, {"status": "complete"}, {}, "rejeté à la confirmation"),
    (None, {"status": "complete"}, {}, "terminé, confirmation attendue"),
    (None, {"status": "interrupted"}, {}, "interrompu"),
    (None, None, {"confirm_final_g": True}, "non réalisé"),
    (None, None, {}, "sans objet"),
])
def test_final_assembly_reads_its_recorded_verdict(final_g, postprocess, completion, expected):
    report = fill(campaign(final_g=final_g, postprocess=postprocess, config={"completion": completion}))
    assert fields(report, "Déroulement")["Assemblage final"] == expected


def test_retained_integration_names_its_sources_and_a_recipe_its_parameters():
    facts = campaign(best_confirmed={**BEST, "experiment_id": "m1"})
    facts["trials"].append(trial("m1", "Gm1", kind="intermediate_integration", sources=["a1", "b2"],
                                 transformations={"block": 64, "unroll": 4, "files": "ignored", "extra": [1]}))
    report = fill(facts)
    assert fields(report, "Résultat")["Version retenue"] == "Intégration intermédiaire Gm1"
    blocks = section(report, "Ce qui a changé")["blocks"]
    assert blocks[0]["rows"] == [{"label": "Variantes combinées", "value": "a1, b2", "code": True}]
    assert blocks[1] == {"kind": "list", "title": "Paramètres de la variante",
                         "items": ["block = 64", "unroll = 4"]}
    assert table(report, "Arbres de recherche")["rows"][-1][2:4] == ["2", "2"]
    final = fill(campaign(best_confirmed={**BEST, "experiment_id": "g1"}))
    assert fields(final, "Résultat")["Version retenue"] == "Assemblage final G"
    assert fields(final, "Déroulement")["Assemblage final"] == "confirmé correct et retenu"
    assert texts(final, "Ce qui a changé") == [
        "Le générateur n'a enregistré aucune description pour cette version."]
    missing = fill(campaign(best_confirmed={**BEST, "experiment_id": "absent"}))
    assert fields(missing, "Résultat")["Version retenue"] == "Variante confirmée"
    assert texts(missing, "Ce qui a changé") == [
        "La proposition de la version retenue ne figure pas dans les preuves lues."]


def test_quoted_model_text_is_bounded_and_kept_on_one_line():
    facts = campaign()
    facts["trees"][1]["subject"] = "Sujet\nsur deux lignes " + "x" * 400
    facts["trials"][3].update(
        hypothesis="h" * 5000,
        transformations={"files": [f"src/f{index}.c" for index in range(20)] + [7],
                         "retained": ["  ", 3, "long " + "y" * 900] + [f"t{index}" for index in range(20)]})
    report = fill(facts)
    rows, statements, quote, _ = section(report, "Ce qui a changé")["blocks"]
    assert rows["rows"][0]["value"].startswith("Sujet sur deux lignes x") and rows["rows"][0]["value"].endswith("…")
    assert len(rows["rows"][0]["value"]) == SUBJECT
    assert rows["rows"][1]["value"].count(",") == FILES
    assert rows["rows"][1]["value"].endswith(f"… et {20 - FILES} autres")
    assert len(statements["items"]) == STATEMENTS + 1 and len(statements["items"][0]) == STATEMENT
    assert statements["items"][1:3] == ["t0", "t1"]
    assert statements["items"][-1] == f"… et {21 - STATEMENTS} autres déclarations enregistrées."
    assert len(quote["text"]) == HYPOTHESIS and quote["text"].endswith("…")
    assert max(SUBJECT, STATEMENT, HYPOTHESIS) <= 600 and STATEMENTS <= 8  # A report stays a page.
    assert table(report, "Arbres de recherche")["rows"][1][1] == rows["rows"][0]["value"]


def test_counts_agree_in_french_for_zero_one_and_many():
    facts = campaign(trial_count=0)
    facts["trials"] = [trial("a1")]
    assert fields(fill(facts), "Déroulement")["Essais enregistrés"] == "1 (1 correct, 0 incorrect, 0 sans verdict)"
    facts["trials"] = [trial("a1", correct=False), trial("a2", correct=False)]
    assert fields(fill(facts), "Déroulement")["Essais enregistrés"] == "2 (0 correct, 2 incorrects, 0 sans verdict)"
    facts["trials"][0].update(correct=True, transformations={"retained": [f"t{index}" for index in range(STATEMENTS + 1)]})
    report = fill({**facts, "best_confirmed": {**BEST, "experiment_id": "a1"}})
    statements = next(block for block in section(report, "Ce qui a changé")["blocks"] if block["kind"] == "list")
    assert statements["items"][-1] == "… et 1 autre déclaration enregistrée."


def test_missing_or_incomplete_accounting_is_stated_not_guessed():
    assert texts(fill(campaign(costs=None)), "Coûts") == ["Les coûts ne figurent pas dans les preuves lues."]
    total = {"tokens_used": 900, "unknown_usage_calls": 2, "bounded_usage_calls": 1}
    report = fill(campaign(costs={"total": total, "phases": {"search": {"tokens_used": 600}}}))
    assert table(report, "Coûts")["rows"] == [["Recherche", "600"], ["Autres phases", "300"], ["Total", "900"]]
    assert texts(report, "Coûts") == [
        "2 tâches n'ont pas de relevé d'usage complet : le total est approché.",
        "1 tâche est comptée à son plafond : le total peut être surestimé."]


def test_truncated_evidence_is_disclosed_in_the_counts_and_the_annex():
    report = fill(campaign(trial_count=4200))
    assert fields(report, "Déroulement")["Essais enregistrés"] == (
        "4\u00a0200, dont les 5 premiers lus (3 corrects, 1 incorrect, 1 sans verdict)")
    assert texts(report, "Annexe : essais enregistrés") == [
        "Cette annexe liste les 5 premiers essais sur 4\u00a0200."]
    empty = fill({})
    assert texts(empty, "Annexe : essais enregistrés") == ["Aucun essai enregistré."]
    assert texts(empty, "Arbres de recherche") == ["Aucun arbre de recherche enregistré."]


def test_limits_follow_the_measurement_contract_of_the_campaign():
    def limits(**config):
        return section(fill(campaign(config=config)), "Limites de lecture")["blocks"][0]["items"]

    assert any("d'autres cas de correction" in item for item in limits())
    application = limits(app_protocol={"binary": "program"})
    assert any("commande de test fournie" in item and "commande complète" in item for item in application)
    assert not any("d'autres cas de correction" in item for item in application)
    assert any("recettes C" in item for item in limits(backend="recipe"))
    assert not any("recettes C" in item for item in limits(backend="codex"))
    binary = section(fill(campaign(search_policy="binary-greedy")), "Limites de lecture")["blocks"][0]["items"]
    assert binary[0].startswith("Recherche binary-greedy") and len(binary) == len(limits()) + 1


def test_models_are_described_from_the_frozen_configuration():
    def model(**config):
        return fields(fill(campaign(config=config)), "Conditions de mesure")

    assert model(backend="recipe")["Modèle"] == "aucun (recettes hors ligne)"
    assert model(backend="ollama", ollama={"model": "qwen2.5-coder:7b"})["Modèle"] == "qwen2.5-coder:7b"
    pool = model(backend="codex", codex={"model": "a", "reasoning_effort": "max", "generator_pool": [
        {"model": "a", "reasoning_effort": "max"}, {"model": "b", "reasoning_effort": "high"}]})
    assert pool["Générateurs associés"] == "a (max), b (high)"
    assert (model()["Modèle"], model()["Répétitions"], model()["Gain minimal exigé"]) == ("—", "—", "—")
    assert model(backend="codex", codex={"model": "a"})["Générateurs associés"] == "aucun"


def test_execution_contract_evidence_names_the_processor_cores_and_gcc():
    identity = {"hostname": "romeo-c021", "machine": "x86_64", "compiler": {"flavor": "gcc-compatible"},
                "execution_validation": {"status": "passed", "physical_cores": 128, "allowed_cpus": list(range(128)),
                                         "cpu": {"model": "AMD EPYC 9654 96-Core Processor", "vendor": "AuthenticAMD"},
                                         "toolchains": {"gcc": "14.2.0", "g++": "14.2.0"}}}
    conditions = fields(fill(campaign(identity=identity)), "Conditions de mesure")
    assert (conditions["Processeur"], conditions["Cœurs alloués"], conditions["Compilateur"]) == (
        "AMD EPYC 9654 96-Core Processor", "128", "gcc-compatible (GCC 14.2.0)")
    for odd in ("passed", {"cpu": None, "physical_cores": True, "toolchains": None}, {"physical_cores": 0}):
        conditions = fields(fill(campaign(identity={**identity, "execution_validation": odd})),
                            "Conditions de mesure")
        assert (conditions["Processeur"], conditions["Cœurs alloués"], conditions["Compilateur"]) == (
            "—", "—", "gcc-compatible")


def test_research_trees_keep_plan_order_then_added_trees_then_seen_roles():
    plan = {"children": [{"role": "T1", "subject": "plan"}, {"role": "T2"}]}
    added = {"x": {"role": "T1", "subject": "later record"}, "y": {"role": "Gm1", "kind": "intermediate_integration"},
             "z": {"role": "T3", "subject": "added"}}
    trials = [trial("a", "T9"), trial("b", "G", phase="postprocess"), trial("c", "T1")]
    trees = research_trees(plan, added, trials)
    assert [(tree["role"], tree.get("subject")) for tree in trees] == [
        ("T1", "plan"), ("T2", None), ("T3", "added"), ("T9", None)]
    assert research_trees(None, list(added.values()), []) == [added["x"], added["z"]]
    assert research_trees(None, None, []) == research_trees({}, "unexpected", []) == []
    with pytest.raises(KeyError):
        research_trees({"children": [{"subject": "no role"}]}, None, [])


def test_times_use_the_units_and_notation_of_the_application():
    assert [seconds(value) for value in (0.005869904622, 14.9938, 4e-6, 1234.5, 0, 0.001, 1)] == [
        "5,87 ms", "14,994 s", "4 µs", "1\u00a0234,5 s", "0 µs", "1 ms", "1 s"]
    assert {seconds(value) for value in (None, -1, float("inf"), float("nan"), True, "1.2")} == {"—"}


HOSTILE = "*gras* _mm512_add_ps __attribute__ `code` [lien](http://x) <script>x</script> a|b &amp; ~~non~~ $x$ \\n"


def test_markdown_shows_model_text_as_text():
    facts = campaign()
    facts["name"] = "# titre <b>"
    facts["trees"][1]["subject"] = "sujet | colonne\n| autre"
    facts["trials"][3].update(hypothesis="> citation\n\n" + HOSTILE,
                              transformations={"files": ["src/a`b.c"], "retained": [
                                  "- puce", "1. numéro", "# titre", HOSTILE]})
    text = markdown(fill(facts))
    lines = text.splitlines()
    # A leading list or heading marker is escaped wherever the text lands.
    assert "Campagne : **\\# titre \\<b\\>**" in lines
    escaped = ("\\*gras\\* \\_mm512_add_ps \\_\\_attribute\\_\\_ \\`code\\` \\[lien\\](http://x) "
               "\\<script\\>x\\</script\\> a\\|b \\&amp; \\~\\~non\\~\\~ \\$x\\$ \\\\n")
    assert "- " + escaped in lines and "> \\> citation " + escaped in lines
    assert {"- \\- puce", "- 1\\. numéro", "- \\# titre"} <= set(lines)
    assert "- **Fichiers modifiés** : src/a\\`b.c" in lines  # No code span can hold a backtick safely.
    assert "- **Identifiant** : `b2`" in lines
    # Every table row keeps its column count: a recorded pipe or newline never adds a cell.
    for start, columns in ((lines.index("## Arbres de recherche") + 2, 5),
                           (lines.index("## Annexe : essais enregistrés") + 2, 6)):
        rows = lines[start:(lines + [""]).index("", start)]
        assert len(rows) >= 3 and all(len(row.replace("\\|", "").split("|")) == columns + 2 for row in rows)
    assert "| T2 | sujet \\| colonne \\| autre | 2 | 1 | 50 ms |" in lines
    costs = lines.index("## Coûts")
    # A file keeps plain spaces: the no-break separator of the page is whitespace like any other.
    assert lines[costs + 3:costs + 5] == ["| --- | ---: |", "| Recherche | 1 000 |"]


def test_markdown_renders_each_block_kind_once_per_block():
    text = markdown(fill(campaign(), annex=False))
    assert text.count("\n## ") == len(TITLES)
    assert "**Gain confirmé.** Le programme retenu est 4 fois plus rapide" in text
    assert "\n**Transformations déclarées**\n\n- Aligner sur 64 octets.\n" in text
    assert "\n**Hypothèse de départ**\n\n> Aligner les tampons réduit les défauts de cache.\n" in text
    assert "\n- **Temps gagné** : 75 %\n" in text and "\n- **Commit** : `cccccccccccc`\n" in text
    assert "\n\n\n" not in text and text.endswith("\n") and not text.endswith("\n\n")


def remeasured(status="completed", screening=0.12, fresh=0.05):
    return {"pairs": 3, "status": status, "screening_gain": screening, "gain": fresh,
            "lower_bound": fresh - 0.02, "upper_bound": fresh + 0.02}


V2 = {"version": 2, "repetitions": 3, "confirmation_repetitions": 5, "search_remeasure": 3,
      "holdout_benchmarks": [["{build}/solution", "512"], ["{build}/solution", "64"]],
      "tuned_reference_build": ["make", "tuned"]}


def test_reliability_reports_fresh_search_series_holdouts_and_the_tuned_reference():
    config = {**campaign()["config"], "seed": 777, "protocol": V2}
    trials = [trial("a1", search_remeasure=remeasured(screening=0.12, fresh=0.05)),
              trial("a2", search_remeasure=remeasured(screening=0.06, fresh=0.01)),
              trial("b1", "T2", search_remeasure=remeasured("candidate_fault")),
              trial("b2", "T2", search_remeasure=remeasured("interrupted_by_deadline")),
              trial("g1", "G", phase="postprocess")]
    record = {"winner": "b2", "holdouts": [
        {"status": "measured", "reference_times": [0.4, 0.42, 0.41], "winner_times": [0.3, 0.31, 0.29],
         "gain": 0.27, "lower_bound": 0.2, "upper_bound": 0.3},
        {"status": "measured", "reference_times": [0.1, 0.1, 0.1], "winner_times": [0.12, 0.12, 0.13],
         "gain": -0.2, "lower_bound": -0.3, "upper_bound": -0.1}],
        "tuned_reference": {"status": "measured", "reference_times": [0.2, 0.2, 0.2],
                            "tuned_times": [0.1, 0.1, 0.1], "winner_times": [0.05, 0.05, 0.05],
                            "tuned_gain": 0.5, "gain": 0.5, "lower_bound": 0.45, "upper_bound": 0.55,
                            "output_verification": "verified"}}
    report = fill(campaign(config=config, trials=trials, remeasure=record))
    assert fields(report, "Conditions de mesure")["Graine"] == "777"
    assert fields(report, "Fiabilité des mesures") == {
        "Remesure en recherche": "3 paires neuves par gain annoncé",
        "Essais remesurés": "4 (1 échec du candidat, 1 interrompu par l'échéance)",
        "Gain gardé après remesure": "1 sur 2",
        "Gain moyen au tri puis après remesure": "+9 % puis +3 %",
        "Candidat de la remesure finale": "b2",
        "Charges réservées": "2 mesurées sur 2, la version candidate est significativement plus lente sur 1 charge",
        "Référence optimisée": ("gain de la version candidate +50 %, borne basse +45 %, gain de la référence "
                                "optimisée sur le programme initial +50 %")}
    holdouts, tuned = [block for block in section(report, "Fiabilité des mesures")["blocks"]
                       if block["kind"] == "table"]
    assert holdouts["rows"] == [["Charge 1", "mesurée", "410 ms", "300 ms", "+27 %", "+30 %"],
                                ["Charge 2", "mesurée", "100 ms", "120 ms", "\u221220 %", "\u221210 %"]]
    assert tuned["rows"] == [["Programme initial", "200 ms"], ["Référence optimisée", "100 ms"],
                             ["Version candidate", "50 ms"]]
    assert texts(report, "Fiabilité des mesures")[0].startswith("Un essai dont les échantillons de tri")
    text = markdown(report)
    assert "## Fiabilité des mesures\n" in text
    assert "| Charge 2 | mesurée | 100 ms | 120 ms | \u221220 % | \u221210 % |" in text.splitlines()


def test_reliability_states_failures_and_missing_series_without_inventing_measures():
    config = {**campaign()["config"], "protocol": {**V2, "search_remeasure": 0}}
    pending = fields(fill(campaign(config=config)), "Fiabilité des mesures")
    assert (pending["Remesure en recherche"], pending["Charges réservées"], pending["Référence optimisée"]) == (
        "désactivée", "non mesurées", "non mesurée")
    record = {"winner": "b2", "holdouts": [{"status": "incorrect", "reference_times": [0.1], "winner_times": []},
                                           {"status": "cancelled_budget", "reference_times": [], "winner_times": []}],
              "tuned_reference": {"status": "build_failed", "reason": "missing flag"}}
    report = fill(campaign(config=config, remeasure=record))
    reliability = fields(report, "Fiabilité des mesures")
    assert reliability["Charges réservées"] == "0 mesurée sur 2, la version candidate échoue sur 1 charge"
    assert reliability["Référence optimisée"] == "échec de la compilation optimisée"
    assert table(report, "Fiabilité des mesures")["rows"] == [
        ["Charge 1", "sortie incorrecte", "100 ms", "—", "—", "—"],
        ["Charge 2", "non mesurée (budget épuisé)", "—", "—", "—", "—"]]
    for status, shown in (("winner_runtime_failed", "échec à l'exécution de la version candidate"),
                          ("tuned_odd_state", "échec : tuned odd state")):
        odd = fill(campaign(config=config, remeasure={"winner": "b2", "tuned_reference": {"status": status}}))
        assert fields(odd, "Fiabilité des mesures")["Référence optimisée"] == shown
    mismatch = {"winner": "b2", "tuned_reference": {**record["tuned_reference"], "status": "measured", "gain": 0.1,
                                                     "lower_bound": 0.05, "tuned_gain": 0.2,
                                                     "output_verification": "mismatch"}}
    assert fields(fill(campaign(config=config, remeasure=mismatch)), "Fiabilité des mesures")[
        "Référence optimisée"].endswith(", sortie différente du programme initial")
    broken = fill(campaign(config=config, trials=[trial("a1", search_remeasure={"status": "completed", "gain": None})]))
    assert fields(broken, "Fiabilité des mesures")["Gain gardé après remesure"] == "—"



@pytest.mark.parametrize(("status", "words"), [
    ("verified", "identique à celle du programme initial"),
    ("reference_unstable", "change d'une exécution à l'autre"),
])
def test_result_says_whether_the_retained_output_matched_the_original(status, words):
    record = {"winner": BEST["experiment_id"], "output_verification": status,
              "reference_times": [0.2] * 5, "winner_times": [0.05] * 5}
    assert words in fields(fill(campaign(remeasure=record)), "Résultat")["Sortie du programme"]
    other = fill(campaign(remeasure={**record, "winner": "another"}))
    assert "Sortie du programme" not in fields(other, "Résultat")
