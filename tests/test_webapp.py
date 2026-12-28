"""The UI must preserve evidence and imported files without launching compute."""
import csv
import hashlib
import io
import json
import shutil
import sqlite3
import stat
import zipfile

import pytest

from hpc_forest.webapp.campaigns import Campaigns
from hpc_forest.webapp.paths import AppError, relative_name
from hpc_forest.webapp.projects import Projects, unpack, validate_contract
from hpc_forest.webapp.store import Store


def zip_bytes(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.fixture
def projects(tmp_path):
    return Projects(Store(tmp_path / "app"))


@pytest.fixture
def project(projects):
    return projects.import_files("Produit <x>", [
        ("project/src/main.cpp", b"int main() { return 0; }\n"),
        ("project/CMakeLists.txt", b"add_executable(main src/main.cpp)\nadd_test(NAME ok COMMAND main)"),
        ("project/tests/input.txt", b"expected"),
        ("project/.git/config", b"ignored"),
    ])


def complete(project):
    return {**project["contract"], "benchmark_command": "./build/main 4096",
            "expected_result": "Sortie identique, code de retour 0"}


def test_target_description_is_optional_bounded_and_frozen(projects, project):
    original = complete(project)
    original.pop("target_description", None)
    assert validate_contract(original)["target_description"] == ""
    description = "Contest: EPYC 7713, 256 threads, 512 GB. Measurements: EPYC 9654, 128 cores."
    projects.update(project["id"], original | {"target_description": description})
    prepared = projects.prepare(project["id"])
    projects.update(project["id"], original | {"target_description": "Another target"})
    assert prepared["contract"]["contract"]["target_description"] == description
    for invalid in (None, {}, "x" * 6001):
        with pytest.raises(AppError, match="invalide ou trop long"):
            validate_contract(original | {"target_description": invalid})


@pytest.mark.parametrize("path", [
    "../oops", "a/../../oops", "/absolute", "C:\\Windows\\oops", "a:secret", "a//b",
    "a/./b", "NUL.cpp", "lpt1", "a/b.", "a/b ", "a/\x00x", ".git/config", "a\\..\\b",
])
def test_reject_nonportable_and_escape_paths(path):
    with pytest.raises(AppError):
        relative_name(path)
    with pytest.raises(AppError):
        unpack([("x.zip", zip_bytes([(path, b"x")]))])


@pytest.mark.parametrize("entries", [
    [("a.cpp", b"1"), ("A.cpp", b"2")],
    [("a.cpp", b"1"), ("a.cpp/child", b"2")],
])
def test_reject_conflicting_uploads(entries):
    with pytest.raises(AppError):
        unpack(entries)


def test_reject_zip_symlinks_and_expansion_limit(monkeypatch):
    entry = zipfile.ZipInfo("link.cpp")
    entry.create_system = 3
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(AppError, match="liens"):
        unpack([("p.zip", zip_bytes([(entry, b"../outside")]))])
    monkeypatch.setattr("hpc_forest.webapp.projects.MAX_EXPANDED", 5)
    with pytest.raises(AppError, match="limites"):
        unpack([("p.zip", zip_bytes([("a.cpp", b"123456")]))])


def test_project_persists_and_prepare_freezes_original(projects, project):
    assert project["ignored_files"] == 1
    assert project["ready"] is False
    assert "--no-tests=error" in project["contract"]["test_command"]
    with pytest.raises(AppError, match="Complétez"):
        projects.prepare(project["id"])
    projects.update(project["id"], complete(project))
    projects.attach(project["id"], "statement", "spec.md", b"User constraints")
    restarted = Projects(Store(projects.store.root))
    mission = restarted.prepare(project["id"])
    other = restarted.prepare(project["id"])
    assert mission["id"] != other["id"]
    assert not mission["submitted"]
    with zipfile.ZipFile(projects.store.root / "prepared" / mission["id"] / "input.zip") as archive:
        manifest = json.loads(archive.read("forest-project.json"))
        assert manifest["model"] == "gpt-6-luna"
        assert manifest["reasoning_effort"] == "max"
        assert manifest["execution"] == "ROMEO"
        assert manifest["verification"] == "not_run"
        assert manifest["memory"] == "fresh"
        assert not manifest["submitted"]
        for item in manifest["files"]:
            assert hashlib.sha256(archive.read("source/" + item["path"])).hexdigest() == item["sha256"]
        assert archive.read("attachments/" + manifest["attachments"][0]["stored"]) == b"User constraints"
    original = projects.store.root / "projects" / project["id"] / "source/src/main.cpp"
    original.write_bytes(b"changed")
    with pytest.raises(AppError, match="changé"):
        restarted.prepare(project["id"])
    assert len(list((projects.store.root / "prepared").iterdir())) == 2


@pytest.mark.parametrize(("role", "name", "data", "message"), [
    ("test_data", "SPEC.md", b"other", "porte déjà ce nom"),
    ("statement", "sujet.odt", b"text", "TXT, Markdown, PDF ou DOCX"),
    ("statement", "sujet.txt", "énoncé".encode("cp1252"), "UTF-8"),
])
def test_documents_refused_on_the_node_are_refused_at_import(projects, project, role, name, data, message):
    projects.attach(project["id"], "statement", "spec.md", "Énoncé".encode())
    with pytest.raises(AppError, match=message):
        projects.attach(project["id"], role, name, data)
    record = projects.store.get(project["id"], "project")
    assert [item["name"] for item in record["attachments"]] == ["spec.md"]
    # A refused document leaves no orphan file; test data keeps any format and encoding.
    folder = projects.store.root / "projects" / project["id"] / "attachments"
    assert [path.name for path in folder.iterdir()] == [record["attachments"][0]["stored"]]
    projects.attach(project["id"], "test_data", "cases.bin", b"\xff\x00")


@pytest.mark.parametrize(("key", "value"), [
    ("duration_minutes", True), ("duration_minutes", 0), ("duration_minutes", 1441),
    ("target", []), ("target", "external"), ("editable_paths", ["tests/"]),
    ("editable_paths", ["tests\\input.txt"]), ("editable_paths", ["src/tests/test.cpp"]),
    ("editable_paths", ["../code.cpp"]), ("build_command", "cc 'unfinished"),
])
def test_invalid_contract_rejected(project, key, value):
    with pytest.raises(AppError):
        validate_contract({**complete(project), key: value})


def test_contract_model_is_fixed_and_whitespace_not_ready(projects, project):
    with pytest.raises(AppError):
        projects.update(project["id"], {**complete(project), "model": "other"})
    value = projects.update(project["id"], {**complete(project), "test_command": "  \n "})
    assert not value["ready"]
    value = projects.update(project["id"], {**complete(project), "editable_paths": ["missing.cpp"]})
    assert not value["ready"]


@pytest.fixture
def campaign(tmp_path):
    root = tmp_path / "campaign"
    root.mkdir()
    with sqlite3.connect(root / "registry.sqlite3") as db:
        db.executescript("""
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE trials(id TEXT,trial_id TEXT,tree_id TEXT,role TEXT,state TEXT,
                                mission TEXT,result TEXT,created REAL,epoch INTEGER);
            CREATE TABLE evaluations(id INTEGER,experiment_id TEXT,phase TEXT,payload TEXT,
                                     created REAL,epoch INTEGER);
            CREATE TABLE events(id INTEGER,kind TEXT,payload TEXT,created REAL);
        """)
        metadata = {
            "current_epoch": 1, "status": "confirmed", "protocol_id": "same-machine-protocol",
            "config": {"codex": {"model": "gpt-6-luna", "reasoning_effort": "max"}},
            "identity": {"hostname": "romeo-c040", "machine": "x86_64"},
            "best_confirmed": {"epoch": 1, "protocol_id": "same-machine-protocol",
                               "reference_seconds": 0.2, "mean_seconds": 0.1},
            "forest_plan:1": {"children": [{"role": "T1", "subject": "Vectoriser"}]},
            "active_forest:1": {"analysts": {}, "decisions": []},
            "postprocess:1": {"status": "complete", "search_stop_reason": "budget_exhausted"},
            "final_g_confirmation:1": {"status": "confirmed"},
        }
        db.executemany("INSERT INTO metadata VALUES(?,?)", [(k, json.dumps(v)) for k, v in metadata.items()])
        for index, (identifier, correct, score, phase) in enumerate([
            ("a", True, 2.0, "search"), ("b", False, 0, "search"),
            ("c", None, None, "search"), ("g", True, 2.0, "postprocess"),
        ]):
            db.execute("INSERT INTO trials VALUES(?,?,?,?,?,?,?,?,?)", (
                identifier, "treequest-" + identifier, "tree-1", "G" if identifier == "g" else "T1",
                "done", json.dumps({"parent_id": "treequest-a" if identifier == "b" else None,
                                    "budget_phase": phase, "delegation_parent": "R/T1"}),
                json.dumps({"status": "infrastructure_error" if correct is None else "valid" if correct else "incorrect",
                            "correct": correct, "score": score, "mean_seconds": 0.1 if correct else None,
                            "times": [0.1] if correct else [], "reason": "=danger"}), index, 1))
        db.execute("INSERT INTO evaluations VALUES(1,'a','search','{}',1,1)")
    for folder, text in [("worktrees/a/src", "int main(){return 1;}\n"),
                         ("repo/src", "int main(){return 0;}\n")]:
        (root / folder).mkdir(parents=True)
        (root / folder / "main.cpp").write_text(text)
    (root / "submission.zip").write_bytes(zip_bytes([("src/main.cpp", b"code")]))
    (root / "report").mkdir()
    (root / "report/rapport.md").write_text("Report")
    return root


def test_a_campaign_record_is_named_by_the_digest_of_its_resolved_root(tmp_path, campaign):
    record = Campaigns(Store(tmp_path / "store")).register(campaign)
    root = str(campaign.resolve(strict=True))
    assert record["id"] == hashlib.sha256(root.encode()).hexdigest()[:32]  # A persisted name.


def test_evidence_is_read_only_and_preserves_outcomes(tmp_path, campaign):
    before = (campaign / "registry.sqlite3").read_bytes()
    service = Campaigns(Store(tmp_path / "store"))
    record = service.register(campaign)
    assert service.register(campaign)["id"] == record["id"]
    value = service.snapshot(record["id"])
    assert value["speedup"] == 2
    assert value["trial_count"] == 4
    assert len(value["trees"]) == 1
    assert len(value["integrations"]) == 1
    assert value["analyses"] == []
    assert value["decisions"] == []
    assert value["trees"][0]["nodes"][1]["parent"] == "treequest-a"
    assert service.trial(record["id"], "b")["score"] == 0
    assert service.trial(record["id"], "c")["score"] is None
    source = service.source(record["id"], "a", "src/main.cpp")
    assert source["comparison"] == "reference"
    assert "-int main(){return 0;}" in source["diff"]
    assert "+int main(){return 1;}" in source["diff"]
    with pytest.raises(AppError):
        service.source(record["id"], "a", "../../registry.sqlite3")
    with pytest.raises(AppError):
        service.source(record["id"], "other", "src/main.cpp")
    assert "'=danger" in service.csv(record["id"])
    assert service.download(record["id"], "code").name == "submission.zip"
    assert (campaign / "registry.sqlite3").read_bytes() == before


def report_fields(report, title):
    section = next(item for item in report["sections"] if item["title"] == title)
    return {row["label"]: row["value"] for block in section["blocks"] if block["kind"] == "fields"
            for row in block["rows"]}


def test_results_carry_the_end_report_filled_from_the_evidence(tmp_path, campaign):
    before = (campaign / "registry.sqlite3").read_bytes()
    service = Campaigns(Store(tmp_path / "store"))
    identifier = service.register(campaign, "Produit <x>")["id"]
    value = service.snapshot(identifier)
    report = value["final_report"]
    assert (report["name"], report["state"], report["verdict"]) == ("Produit <x>", value["state"], "Gain confirmé")
    assert report["summary"].startswith("Le programme retenu est 2 fois plus rapide que le programme initial")
    # The page keeps the fixed sections; the list of trials stays in the downloaded file.
    assert [section["title"] for section in report["sections"]] == [
        "Résultat", "Ce qui a changé", "Déroulement", "Conditions de mesure", "Fiabilité des mesures",
        "Arbres de recherche", "Coûts", "Limites de lecture"]
    result = report_fields(report, "Résultat")
    assert (result["Temps du programme initial"], result["Temps de la version retenue"]) == ("200 ms", "100 ms")
    progress = report_fields(report, "Déroulement")
    assert progress["Essais enregistrés"] == "4 (2 corrects, 1 incorrect, 1 sans verdict)"
    assert progress["Arrêt de la recherche"] == "budget de recherche atteint"
    conditions = report_fields(report, "Conditions de mesure")
    assert (conditions["Machine"], conditions["Architecture"]) == ("romeo-c040", "x86_64")
    trees = next(item for item in report["sections"] if item["title"] == "Arbres de recherche")
    assert trees["blocks"][0]["rows"] == [
        ["T1", "Vectoriser", "3", "1", "100 ms"],
        ["Intégrations", "Programmes combinés, évalués séparément des arbres", "1", "1", "100 ms"]]
    # This synthetic evidence has no slots table: its costs are stated as absent, not as zero.
    costs = next(item for item in report["sections"] if item["title"] == "Coûts")
    assert costs["blocks"] == [{"kind": "note", "text": "Les coûts ne figurent pas dans les preuves lues."}]
    assert value["downloads"]["report"] is True
    text = service.report(identifier)
    assert text.startswith("# Rapport de fin de campagne\n\nCampagne : **Produit \\<x\\>**\n")
    assert "\n## Annexe : essais enregistrés\n" in text
    assert "\n| c | T1 | recherche | erreur d'infrastructure | — | — |\n" in text
    assert "\n| g | G | assemblage final | correct | 100 ms | — |\n" in text
    # The file kept in the campaign folder is not what the application serves.
    assert (campaign / "report/rapport.md").read_text() == "Report"
    with pytest.raises(AppError):
        service.download(identifier, "report")
    assert (campaign / "registry.sqlite3").read_bytes() == before


def test_end_report_counts_tokens_by_phase_and_follows_the_displayed_state(tmp_path, campaign):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        db.execute("CREATE TABLE slots(id TEXT,phase TEXT,purpose TEXT,tokens_reserved INTEGER,"
                   "tokens_used INTEGER,usage_known INTEGER,created REAL)")
        db.executemany("INSERT INTO slots VALUES(?,?,'p',0,?,?,1)", [
            ("s1", "search", 1200, 1), ("s2", "search", 300, 0), ("s3", "postprocess", 500, 2),
            ("s4", "confirmation", 0, 1), ("s5", "investigation", 7, 1)])
        db.execute("UPDATE metadata SET value=? WHERE key='status'", (json.dumps("searching"),))
    service = Campaigns(Store(tmp_path / "store"))
    value = service.snapshot(service.register(campaign)["id"])
    report = value["final_report"]
    assert (value["state"], report["state"], report["verdict"]) == ("running", "running", "Recherche en cours")
    assert "provisoire" in report["summary"] and "fois plus rapide" not in report["summary"]
    costs = next(item for item in report["sections"] if item["title"] == "Coûts")["blocks"]
    assert costs[0]["rows"] == [["Recherche", "1\u00a0500"], ["Assemblage final", "500"], ["Confirmation", "0"],
                                ["Autres phases", "7"], ["Total", "2\u00a0007"]]
    assert [block["text"] for block in costs[1:]] == [
        "1 tâche n'a pas de relevé d'usage complet : le total est approché.",
        "1 tâche est comptée à son plafond : le total peut être surestimé."]


def test_intermediate_integration_is_not_a_research_tree(tmp_path, campaign):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        db.execute("UPDATE trials SET role='Gm1',mission=? WHERE id='c'", (json.dumps({
            "budget_phase": "search", "kind": "intermediate_integration", "sources": ["a", "b"],
            "base_source_id": "a",
        }),))
        db.execute("UPDATE metadata SET value=? WHERE key='active_forest:1'", (json.dumps({
            "children": [{"role": "Gm1", "kind": "intermediate_integration"},
                         {"role": "T2", "subject": "Nouvelle piste"}],
        }),))
    service = Campaigns(Store(tmp_path / "store"))
    value = service.snapshot(service.register(campaign)["id"])
    assert [tree["id"] for tree in value["trees"]] == ["T1", "T2"]
    assert len(value["integrations"]) == 2
    assert value["integrations"][0]["base_source_id"] == "a"
    assert len(value["trees"][0]["nodes"]) == 2


@pytest.mark.parametrize("backend", ["recipe", "codex"])
def test_csv_does_not_attribute_recipe_trials_to_the_default_model(tmp_path, campaign, backend):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        config = json.loads(db.execute("SELECT value FROM metadata WHERE key='config'").fetchone()[0])
        config.update(backend=backend, codex={"model": "gpt-6-luna", "reasoning_effort": "max"})
        db.execute("UPDATE metadata SET value=? WHERE key='config'", (json.dumps(config),))
    service = Campaigns(Store(tmp_path / "store"))
    identifier = service.register(campaign)["id"]
    rows = list(csv.DictReader(io.StringIO(service.csv(identifier))))
    assert {row["generator_model"] for row in rows} == ({"gpt-6-luna"} if backend == "codex" else {""})
    assert {row["generator_effort"] for row in rows} == ({"max"} if backend == "codex" else {""})


def test_large_reference_is_not_misrepresented_as_a_new_file(tmp_path, campaign):
    (campaign / "repo/src/main.cpp").write_text("x" * (256 * 1024 + 1))
    service = Campaigns(Store(tmp_path / "store"))
    value = service.source(service.register(campaign)["id"], "a", "src/main.cpp")
    assert not value["diff_available"]
    assert value["diff"] == ""
    assert "int main" in value["content"]


def test_unfinished_analyst_calls_are_not_counted_as_reports(tmp_path, campaign):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        db.execute("UPDATE metadata SET value=? WHERE key='active_forest:1'", (json.dumps({
            "analysts": {
                "T1": {"status": "running"}, "T2": {"status": "unavailable"},
                "T3": {"status": "complete", "report_id": "proof-1", "report": {"action": "report"}},
            },
        }),))
    service = Campaigns(Store(tmp_path / "store"))
    value = service.snapshot(service.register(campaign)["id"])
    assert len(value["analyses"]) == 1
    assert value["analyses"][0]["role"] == "T3"
    assert value["analyses"][0]["report_id"] == "proof-1"


def test_engine_record_with_receipts_reports_and_closure_is_displayed(tmp_path, campaign):
    closing = {"id": "active-mother-1:0", "requested_at": 2.0, "evidence_ids": ["a"]}
    history = [{"decision_id": "active-mother-0:0", "closure_deferred": "protected_experiments",
                "resumed_roles": ["T1"]}]
    receipt = {"snapshot_id": "s", "plan_revision": 0, "resulting_revision": 1, "applied_at": 2.0,
               "newer_evidence_ids": [], "actions": [{
                   "id": "active-mother-1:0", "status": "applied", "closure_pending": True,
                   "reason": "drain_and_review", "action": {"kind": "close", "rationale": "Revue"}}]}
    record = {"version": "hpc-forest-active-v5-batched-exploration", "revision": 1,
              "children": [{"role": "T2", "subject": "Nouvelle piste", "objective": "Mesurer",
                            "kind": "research"}],
              "suspended": [], "imports": {}, "advice": {}, "jobs": ["active-analyst-1"],
              "analysts": {"T1": {"status": "complete", "report_id": "active-analyst-1",
                                  "report": {"action": "report"}, "reviewed_ids": ["a"]}},
              "decisions": {"active-mother-1": receipt}, "mother_watermark": None, "closed": False,
              "lifecycle": {"closing": closing, "review_revision": 2, "observed_ids": ["a"],
                            "protections": {"T1": {"source_id": "a", "remaining": 1,
                                                   "reason": "first_correct", "admissions": []}},
                            "protected_seconds_reserved": 0.0, "protection_limit_seconds": 60,
                            "idle_review_key": None, "closure_history": history}}
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        db.execute("UPDATE metadata SET value=? WHERE key='active_forest:1'", (json.dumps(record),))
    service = Campaigns(Store(tmp_path / "store"))
    value = service.snapshot(service.register(campaign)["id"])
    assert [(tree["id"], tree["subject"]) for tree in value["trees"]] == [
        ("T1", "Vectoriser"), ("T2", "Nouvelle piste")]
    assert [(a["role"], a["report_id"]) for a in value["analyses"]] == [("T1", "active-analyst-1")]
    assert value["decisions"] == [receipt]
    assert value["closure"] == closing and value["closure_history"] == history


def test_incomplete_pipeline_does_not_expose_stale_archive(tmp_path, campaign):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        db.execute("DELETE FROM metadata WHERE key='postprocess:1'")
    service = Campaigns(Store(tmp_path / "store"))
    identifier = service.register(campaign)["id"]
    assert not service.snapshot(identifier)["downloads"]["code"]
    with pytest.raises(AppError):
        service.download(identifier, "code")


def test_confirmed_slow_candidate_is_not_claimed_as_a_gain(tmp_path, campaign):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        best = json.loads(db.execute("SELECT value FROM metadata WHERE key='best_confirmed'").fetchone()[0])
        db.execute("UPDATE metadata SET value=? WHERE key='best_confirmed'", (json.dumps({**best, "mean_seconds": 0.3}),))
    service = Campaigns(Store(tmp_path / "store"))
    value = service.snapshot(service.register(campaign)["id"])
    assert value["state"] == "no_gain"
    assert value["speedup"] == pytest.approx(2 / 3)


def test_previous_confirmation_does_not_hide_a_running_search(tmp_path, campaign):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        db.execute("UPDATE metadata SET value=? WHERE key='status'", (json.dumps("searching"),))
    service = Campaigns(Store(tmp_path / "store"))
    value = service.snapshot(service.register(campaign)["id"])
    assert value["state"] == "running"
    assert value["speedup"] == 2  # The earlier verified result remains explicitly recorded.


@pytest.mark.parametrize("change", [{"epoch": 2}, {"protocol_id": "different"},
                                     {"mean_seconds": float("nan")}, {"mean_seconds": 0}])
def test_unconfirmed_or_stale_evidence_never_claims_gain(tmp_path, campaign, change):
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        best = json.loads(db.execute("SELECT value FROM metadata WHERE key='best_confirmed'").fetchone()[0])
        db.execute("UPDATE metadata SET value=? WHERE key='best_confirmed'", (json.dumps({**best, **change}),))
    service = Campaigns(Store(tmp_path / "store"))
    identifier = service.register(campaign)["id"]
    value = service.snapshot(identifier)
    assert value["speedup"] is None
    assert value["state"] == "unconfirmed"
    assert value["downloads"]["code"] is False
    with pytest.raises(AppError):
        service.download(identifier, "code")


@pytest.fixture
def client(tmp_path, campaign):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from hpc_forest.webapp.api import create_app

    with TestClient(create_app(tmp_path / "http-app", [campaign]), base_url="http://127.0.0.1") as client:
        yield client


def test_api_end_to_end_with_uploaded_folder(client):
    headers = {"X-Forest-Request": "1"}
    files = [("files", ("main.cpp", b"int main(){}")),
             ("files", ("Makefile", b"all:\n\ttrue\ntest:\n\ttrue"))]
    response = client.post("/api/projects", headers=headers, files=files,
                           data={"paths": '["demo/src/main.cpp","demo/Makefile"]', "name": "demo"})
    assert response.status_code == 201
    project = response.json()
    assert not project["ready"]
    identifier = project["id"]
    assert client.post(f"/api/projects/{identifier}/prepare", headers=headers).status_code == 400
    response = client.put(f"/api/projects/{identifier}/contract", headers=headers, json=complete(project))
    assert response.status_code == 200
    assert response.json()["ready"]
    mission = client.post(f"/api/projects/{identifier}/prepare", headers=headers).json()
    response = client.get(f'/api/prepared/{mission["id"]}/download')
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read("source/src/main.cpp") == b"int main(){}"
    assert len(client.get("/api/history").json()) == 3
    info = client.get("/api/info").json()
    assert info["model"] == "gpt-6-luna"
    assert info["effort"] == "max"
    assert not info["submission_enabled"]
    campaign = client.get("/api/campaigns").json()[0]
    assert client.get(f'/api/campaigns/{campaign["id"]}/download/code').status_code == 200
    for url in ["/", "/assets/app.mjs", "/assets/views.mjs", "/assets/styles.css"]:
        response = client.get(url)
        assert response.status_code == 200
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_api_rejects_cross_site_writes_and_rebinding(client):
    assert client.post("/api/projects").status_code == 403
    assert client.get("/api/info", headers={"Host": "malicious.example"}).status_code == 403
    assert client.post("/api/projects", headers={"X-Forest-Request": "1", "Origin": "https://other.example"}).status_code == 403
    assert client.post("/api/projects", headers={"X-Forest-Request": "1", "Content-Length": str(100 * 1024**2)}).status_code == 413
    assert client.get("/api/projects/unknown").status_code == 404
    assert client.get("/assets/../../pyproject.toml").status_code == 404
    streamed = client.put("/api/projects/unknown/contract", headers={"X-Forest-Request": "1", "Content-Type": "application/json"},
                           content=iter([b"x" * (1024 * 1024), b"x"]))
    assert streamed.status_code == 413


@pytest.mark.parametrize("unavailable", [False, True])
def test_history_shows_one_entry_per_submitted_mission(client, unavailable):
    store = client.app.state.store
    campaign = store.list("campaign")[0]
    mission = store.create("mission", {"name": "Submitted", "state": "completed",
                                      "prepared_id": "a" * 32, "campaign_id": campaign["id"]})
    payload = {**campaign, "mission_id": mission["id"], "project_id": "b" * 32}
    if unavailable:
        payload["source_root"] = str(store.root / "offline")
    store.update(campaign["id"], payload, kind="campaign")
    records = client.get("/api/history").json()
    assert [(r["kind"], r["id"]) for r in records] == [("mission", mission["id"])]


@pytest.mark.parametrize("preparation", [{}, {"prepared_id": None}])
def test_history_preserves_synced_missions_without_local_preparation(client, preparation):
    store = client.app.state.store
    campaign = store.list("campaign")[0]
    synced = store.create("mission", {"name": "Synchronized", "state": "completed",
                                      "campaign_id": campaign["id"], **preparation})
    launched = store.create("prepared", {"name": "Launched", "state": "prepared"})
    waiting = store.create("prepared", {"name": "Waiting", "state": "prepared"})
    local = store.create("mission", {"name": "Local", "state": "completed",
                                     "prepared_id": launched["id"]})

    response = client.get("/api/history")

    assert response.status_code == 200
    records = response.json()
    assert len(records) == 3
    assert {(r["kind"], r["id"]) for r in records} == {
        ("mission", synced["id"]), ("mission", local["id"]), ("prepared", waiting["id"]),
    }
    assert store.get(synced["id"], "mission") == synced
    assert store.get(campaign["id"], "campaign") == campaign
    assert store.get(launched["id"], "prepared") == launched


def test_one_malformed_registry_does_not_hide_the_other_campaigns(tmp_path, client, campaign):
    odd = tmp_path / "odd-campaign"
    shutil.copytree(campaign, odd)
    db = sqlite3.connect(odd / "registry.sqlite3")
    try:
        db.execute("UPDATE metadata SET value=? WHERE key='forest_plan:1'",
                   (json.dumps({"children": [{"subject": "Plan child without a role"}]}),))
        db.commit()
    finally:
        db.close()
    broken = client.app.state.campaigns.register(odd)
    response = client.get("/api/campaigns")
    assert response.status_code == 200
    states = {item["id"]: item["state"] for item in response.json()}
    assert len(states) == 2 and states[broken["id"]] == "unavailable"
    assert client.get("/api/history").status_code == 200


def test_missing_records_and_evidence_are_not_found_errors(client):
    assert client.get("/api/missions/unknown").status_code == 404
    campaign = client.get("/api/campaigns").json()[0]["id"]
    assert client.get(f"/api/campaigns/{campaign}/trials/unknown").status_code == 404
    missing = client.get(f"/api/campaigns/{campaign}/trials/a/source", params={"path": "src/absent.cpp"})
    assert missing.status_code == 404 and missing.json()["error"]
    # Validation errors keep FastAPI's field list for the interface to name.
    invalid = client.get(f"/api/campaigns/{campaign}/trials/a/source")
    assert invalid.status_code == 422 and isinstance(invalid.json()["detail"], list)


def test_api_malformed_contract_and_paths_are_errors_not_crashes(client):
    headers = {"X-Forest-Request": "1"}
    response = client.post("/api/projects", headers=headers, files={"files": ("main.cpp", b"code")},
                           data={"paths": '["../main.cpp"]'})
    assert response.status_code == 400
    project = client.post("/api/projects", headers=headers, files={"files": ("main.cpp", b"code")}).json()
    response = client.put(f'/api/projects/{project["id"]}/contract', headers=headers, json=[])
    assert response.status_code == 400
    response = client.put(f'/api/projects/{project["id"]}/contract', headers=headers, content="not-json")
    assert response.status_code == 400


def test_end_report_reads_the_fresh_series_of_the_search_and_of_the_final_confirmation(tmp_path, campaign):
    holdout = {"status": "measured", "reference_times": [0.2, 0.2, 0.2], "winner_times": [0.1, 0.1, 0.1],
               "gain": 0.5, "lower_bound": 0.4, "upper_bound": 0.6}
    with sqlite3.connect(campaign / "registry.sqlite3") as db:
        db.execute("UPDATE metadata SET value=? WHERE key='config'", (json.dumps({
            "codex": {"model": "gpt-6-luna", "reasoning_effort": "max"}, "seed": 29, "minimum_gain": 0.03,
            "protocol": {"version": 2, "search_remeasure": 3}}),))
        db.execute("INSERT INTO metadata VALUES(?,?)", ("confirmation_remeasure:1", json.dumps(
            {"winner": "a", "holdouts": [holdout]})))
        db.execute("UPDATE trials SET result=? WHERE id='a'", (json.dumps({
            "status": "valid", "correct": True, "score": 2.0, "mean_seconds": 0.1, "times": [0.1],
            "search_remeasure": {"status": "completed", "screening_gain": 0.2, "gain": 0.1}}),))
    service = Campaigns(Store(tmp_path / "store"))
    report = service.snapshot(service.register(campaign)["id"])["final_report"]
    assert report_fields(report, "Conditions de mesure")["Graine"] == "29"
    reliability = report_fields(report, "Fiabilité des mesures")
    assert (reliability["Remesure en recherche"], reliability["Essais remesurés"],
            reliability["Gain moyen au tri puis après remesure"]) == (
        "3 paires neuves par gain annoncé", "1", "+20 % puis +10 %")
    assert (reliability["Candidat de la remesure finale"], reliability["Charges réservées"]) == (
        "a", "1 mesurée sur 1, aucun ralentissement significatif")
