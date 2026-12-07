"""The ROMEO connection assistant writes a valid romeo.json from a login and tests it read-only."""
import asyncio
import json
from pathlib import PurePosixPath

import pytest

from hpc_forest.core import InfrastructureError
from hpc_forest.webapp import connection_setup
from hpc_forest.webapp.execution import connection
from hpc_forest.webapp.paths import AppError

GATEWAY = ("Gateway active : http://romeo1.univ-reims.fr:11354/v1 — arrêt dans 4 h\n"
           "  dsh-deepseek-v4.1-flash-1017-1m : prêt (jobs 852670)\n")


@pytest.fixture
def codex_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[mcp_servers.romeo]\ncommand = "romeo-mcp"\n', encoding="utf8")
    return str(path)


class FakeRomeo:
    """list_dir and romeollm_gateway_status over a set of existing ROMEO paths."""
    def __init__(self, paths, gateway=GATEWAY):
        self.paths, self.gateway, self.calls = set(paths), gateway, []

    def __call__(self, _config):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def call(self, name, /, **arguments):
        self.calls.append(name)
        if name == "romeollm_gateway_status":
            if self.gateway is None:
                raise InfrastructureError("no gateway")
            return {"ok": True, "output": self.gateway}
        assert name == "list_dir"
        folder = arguments["path"]
        known = {str(p) for path in self.paths for p in [PurePosixPath(path), *PurePosixPath(path).parents]}
        if folder not in known:
            raise InfrastructureError("ROMEO file operation failed: list_dir")
        children = {PurePosixPath(p).name for p in known if str(PurePosixPath(p).parent) == folder and p != folder}
        return {"ok": True, "entries": [{"name": n, "is_dir": False, "modified": "2026-12-07 01:51"}
                                        for n in sorted(children)]}


def installed(login, *extra):
    return [f"/home/{login}/x", f"/scratch_p/{login}/x", f"/scratch_p/{login}/forest-runtime/venv/bin/python",
            f"/scratch_p/{login}/forest-runtime/bin/codex", *extra]


def test_a_login_is_enough_for_a_valid_connection_file(tmp_path, codex_config):
    path = tmp_path / "romeo.json"
    shown = connection_setup.save(path, {"login": "jdupont", "codex_config": codex_config})
    saved = connection(path)
    assert saved["base_dir"] == "/scratch_p/jdupont/forest-app"
    assert saved["codex_home"] == "/home/jdupont/.codex-forest-romeo"
    assert saved["profiles"]["cpu"] == {
        "architecture": "x86_64", "python": "/scratch_p/jdupont/forest-runtime/venv/bin/python",
        "codex": "/scratch_p/jdupont/forest-runtime/bin/codex", "spack_packages": connection_setup.SPACK_PACKAGES}
    assert "dsh_romeo" not in saved
    assert shown["exists"] and shown["values"]["login"] == "jdupont" and shown["connector_problem"] is None


def test_saving_keeps_other_settings_and_the_previous_file(tmp_path, codex_config):
    path = tmp_path / "romeo.json"
    before = {"codex_config": codex_config, "base_dir": "/scratch_p/old/forest-app", "codex_home": "/home/old/.c",
              "extra": {"kept": True}, "profiles": {
                  "cpu": {"architecture": "x86_64", "python": "/p", "codex": "/c", "spack_packages": [],
                          "search_algorithms": ["ab-mcts-m"]},
                  "gpu": {"architecture": "aarch64", "python": "/g", "codex": "/gc"}},
              "dsh_romeo": {"base_url": "http://romeo1.univ-reims.fr:1/v1", "api_key_file": "/home/old/k"}}
    path.write_text(json.dumps(before), encoding="utf8")
    form = connection_setup.current(path)["values"]
    assert form["login"] == "old" and form["python"] == "/p" and form["dsh_api_key_file"] == "/home/old/k"
    connection_setup.save(path, {**form, "login": "old", "dsh_base_url": "http://romeo1.univ-reims.fr:11354/v1"})
    saved = json.loads(path.read_text(encoding="utf8"))
    assert saved["extra"] == {"kept": True} and saved["profiles"]["gpu"] == before["profiles"]["gpu"]
    assert saved["profiles"]["cpu"]["search_algorithms"] == ["ab-mcts-m"]
    assert saved["dsh_romeo"] == {"base_url": "http://romeo1.univ-reims.fr:11354/v1", "api_key_file": "/home/old/k"}
    assert json.loads((tmp_path / "romeo.json.previous").read_text(encoding="utf8")) == before
    connection_setup.save(path, {**form, "dsh_base_url": ""})
    assert "dsh_romeo" not in json.loads(path.read_text(encoding="utf8")), "A cleared gateway is removed"


@pytest.mark.parametrize(("answers", "message"), [
    ({"login": "Jean Dupont"}, "Identifiant ROMEO invalide"),
    ({"login": "jdupont", "codex_config": "/nowhere/config.toml"}, "Fichier introuvable"),
    ({"login": "jdupont", "base_dir": "scratch/relative"}, "Dossier de travail"),
    ({"login": "jdupont", "dsh_base_url": "http://localhost:11361/v1"}, "Passerelle DeepSeek"),
    ({"login": "jdupont", "spack_packages": "gcc; rm -rf /"}, "Paquets Spack invalides"),
    ({"login": "jdupont", "password": "x"}, "non reconnues"),
])
def test_wrong_answers_are_refused_in_words_and_nothing_is_written(tmp_path, codex_config, answers, message):
    path = tmp_path / "romeo.json"
    with pytest.raises(AppError, match=message):
        connection_setup.save(path, {"codex_config": codex_config, **answers})
    assert not path.exists()


def test_the_connection_test_lists_what_to_fix_and_proposes_observed_values(tmp_path, codex_config):
    path = tmp_path / "romeo.json"
    connection_setup.save(path, {"login": "jdupont", "codex_config": codex_config})
    result = asyncio.run(connection_setup.test(connection(path), FakeRomeo(installed("jdupont"))))
    checks = {c["label"]: c for c in result["checks"]}
    assert all(checks[label]["ok"] for label in ("Connecteur ROMEO", "Compte ROMEO", "Dossier de travail",
                                                  "Python de Forest", "Client Codex"))
    assert not checks["Passerelle DeepSeek"]["ok"] and "Non configurée" in checks["Passerelle DeepSeek"]["detail"]
    assert result == {**result, "ok": False, "suggestions": {"dsh_base_url": "http://romeo1.univ-reims.fr:11354/v1"}}

    connection_setup.save(path, {**connection_setup.current(path)["values"],
                                 "dsh_base_url": "http://romeo1.univ-reims.fr:11354/v1"})
    dated = "/home/jdupont/.config/forest/romeo-llm-20261207.key"
    result = asyncio.run(connection_setup.test(connection(path), FakeRomeo(installed("jdupont", dated))))
    checks = {c["label"]: c for c in result["checks"]}
    assert checks["Passerelle DeepSeek"]["ok"]
    assert "gateway show-key > /home/jdupont/.config/forest/romeo-llm.key" in checks[
        "Clé de la passerelle DeepSeek"]["detail"]
    assert result["suggestions"] == {"dsh_api_key_file": dated}

    connection_setup.save(path, {**connection_setup.current(path)["values"], "dsh_api_key_file": dated})
    result = asyncio.run(connection_setup.test(connection(path), FakeRomeo(installed("jdupont", dated))))
    assert result == {"ok": True, "checks": result["checks"], "suggestions": {}}
    assert all(item["detail"] == "" for item in result["checks"])


def test_a_missing_runtime_or_account_is_named_and_a_dead_connector_is_one_check(tmp_path, codex_config):
    path = tmp_path / "romeo.json"
    connection_setup.save(path, {"login": "jdupont", "codex_config": codex_config})
    fake = FakeRomeo(["/home/jdupont/x"], gateway=None)
    result = asyncio.run(connection_setup.test(connection(path), fake))
    failed = {c["label"]: c["detail"] for c in result["checks"] if not c["ok"]}
    assert "le runtime Forest n'est pas installé" in failed["Python de Forest"]
    assert "/scratch_p/jdupont est introuvable" in failed["Dossier de travail"]
    assert set(fake.calls) == {"list_dir", "romeollm_gateway_status"}, "The test only reads"

    def dead(_config):
        raise InfrastructureError("ROMEO MCP file tools are unavailable")
    result = asyncio.run(connection_setup.test(connection(path), dead))
    assert result == {"ok": False, "suggestions": {}, "checks": [
        {"label": "Connecteur ROMEO", "ok": False,
         "detail": "Le connecteur ROMEO ne répond pas : ROMEO MCP file tools are unavailable. "
                  "Vérifiez qu'il fonctionne dans Codex sur ce poste."}]}


def test_connection_routes_write_the_file_the_launch_reads(tmp_path, codex_config, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from hpc_forest.webapp.api import create_app

    with TestClient(create_app(tmp_path / "app"), base_url="http://127.0.0.1") as client:
        headers = {"X-Forest-Request": "1"}
        assert client.get("/api/connection").json()["exists"] is False
        assert client.post("/api/connection/test", headers=headers).json() == {
            "error": "Enregistrez d'abord la connexion."}
        refused = client.put("/api/connection", headers=headers, json={"login": "Jean"})
        assert refused.status_code == 400 and "Identifiant ROMEO invalide" in refused.json()["error"]
        saved = client.put("/api/connection", headers=headers, json={"login": "jdupont", "codex_config": codex_config})
        assert saved.status_code == 200 and saved.json()["values"]["base_dir"] == "/scratch_p/jdupont/forest-app"
        assert client.get("/api/info").json()["submission_enabled"] is True
        monkeypatch.setattr(client.app.state.missions, "connector", FakeRomeo(installed("jdupont")))
        tested = client.post("/api/connection/test", headers=headers).json()
        assert [c["label"] for c in tested["checks"] if not c["ok"]] == ["Passerelle DeepSeek"]
