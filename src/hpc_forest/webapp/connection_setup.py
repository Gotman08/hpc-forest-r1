"""The ROMEO connection assistant: writes romeo.json from a few answers, then tests it.

A first user knows a ROMEO login, not runtime paths or Spack hashes. The assistant proposes every
path from the login and the values verified on ROMEO, keeps any other setting already present in
romeo.json, and checks through the existing ROMEO connector that each path exists. It never
starts a job, a model or a gateway, and never reads the gateway key itself.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path, PurePosixPath

from ..core import InfrastructureError, atomic_json
from ..dsh_romeo import validate_remote as validate_dsh
from ..model_mcp import load_server
from .paths import AppError

LOGIN = re.compile(r"[a-z][a-z0-9._-]{0,31}")
# Verified on ROMEO's x64cpu nodes: GCC 14.2.0 and MAQAO 2026.1.1 (Spack hashes).
SPACK_PACKAGES = ["/fmrcj5jrubquulzxeqmhucxqunhodrxp", "/inu4pfxxynd7yw3gqabj5xsa27nfv6qk"]
KEY_COMMANDS = ("umask 077 && mkdir -p ~/.config/forest && "
                "/apps/romeotools/romeollmtool/romeollmtool gateway show-key > {path} && chmod 600 {path}")
GATEWAY = re.compile(r"Gateway active\s*:\s*(https?://\S+)")
FIELDS = ("login", "codex_config", "base_dir", "codex_home", "python", "codex", "spack_packages",
          "dsh_base_url", "dsh_api_key_file")


def default_codex_config() -> Path:
    return Path.home() / ".codex" / "config.toml"


def connector_status(path: str) -> str | None:
    """None when the file declares a usable local ROMEO connector, else the reason in words."""
    try:
        load_server(Path(path))
    except FileNotFoundError:
        return "Fichier introuvable."
    except (OSError, ValueError) as exc:
        return "Connecteur ROMEO absent ou invalide dans ce fichier (" + str(exc) + ")."
    return None


def login_of(settings: dict) -> str:
    parts = PurePosixPath(str(settings.get("base_dir", ""))).parts
    return parts[2] if len(parts) > 2 and parts[1] in {"scratch_p", "scratch", "home"} else ""


# Paths derived from the login, as in docs/romeo.example.json; the form fills them as the login is typed.
TEMPLATES = {"base_dir": "/scratch_p/{login}/forest-app", "codex_home": "/home/{login}/.codex-forest-romeo",
             "python": "/scratch_p/{login}/forest-runtime/venv/bin/python",
             "codex": "/scratch_p/{login}/forest-runtime/bin/codex",
             "dsh_api_key_file": "/home/{login}/.config/forest/romeo-llm.key"}


def proposal(login: str) -> dict:
    """Every answer the assistant can derive from a ROMEO login."""
    return {"login": login, "codex_config": str(default_codex_config()), "spack_packages": list(SPACK_PACKAGES),
            "dsh_base_url": "", **{key: value.format(login=login) if login else "" for key, value in TEMPLATES.items()}}


def current(path: Path) -> dict:
    """The assistant's form: the saved values when romeo.json exists, else a proposal."""
    try:
        saved = json.loads(path.read_text(encoding="utf8")) if path.is_file() else None
    except (OSError, ValueError):
        saved = None
    if not isinstance(saved, dict):
        value = proposal("")
    else:
        cpu = (saved.get("profiles") or {}).get("cpu") or {}
        dsh = saved.get("dsh_romeo") or {}
        value = {**proposal(login_of(saved)),
                 **{key: saved[key] for key in ("codex_config", "base_dir", "codex_home") if key in saved},
                 **{key: cpu[key] for key in ("python", "codex", "spack_packages") if key in cpu},
                 "dsh_base_url": dsh.get("base_url", "")}
        value["dsh_api_key_file"] = dsh.get("api_key_file") or value["dsh_api_key_file"]
    return {"path": str(path), "exists": path.is_file(), "values": value, "templates": TEMPLATES,
            "default_codex_config": str(default_codex_config()),
            "connector_problem": connector_status(value["codex_config"]) if value["codex_config"] else None}


def _absolute(value, label: str) -> str:
    if (not isinstance(value, str) or not PurePosixPath(value).is_absolute()
            or ".." in PurePosixPath(value).parts or any(c.isspace() or ord(c) < 32 for c in value)):
        raise AppError(label + " : indiquez un chemin absolu sur ROMEO, sans espace.")
    return value


def settings_from(answers: dict, existing: dict | None) -> dict:
    """romeo.json from the answers, keeping every other setting already saved."""
    if not isinstance(answers, dict) or set(answers) - set(FIELDS):
        raise AppError("Réponses de connexion non reconnues.")
    login = answers.get("login", "")
    if not isinstance(login, str) or not LOGIN.fullmatch(login):
        raise AppError("Identifiant ROMEO invalide : lettres minuscules, chiffres, point, tiret ou souligné.")
    values = {**proposal(login), **{k: v for k, v in answers.items() if v not in (None, "")}}
    codex_config = values["codex_config"]
    if not isinstance(codex_config, str) or not codex_config.strip():
        raise AppError("Indiquez le fichier de configuration du connecteur ROMEO.")
    problem = connector_status(codex_config)
    if problem:
        raise AppError("Connecteur ROMEO : " + problem)
    packages = values["spack_packages"]
    if isinstance(packages, str):
        packages = [line.strip() for line in packages.splitlines() if line.strip()]
    if (not isinstance(packages, list) or len(packages) > 20
            or not all(isinstance(p, str) and re.fullmatch(r"/[a-z0-9]{32}|[A-Za-z0-9@._+-]{1,80}", p)
                       for p in packages)):
        raise AppError("Paquets Spack invalides : une empreinte /… ou un nom par ligne.")
    result = dict(existing or {})
    result.update(codex_config=codex_config, base_dir=_absolute(values["base_dir"], "Dossier de travail"),
                  codex_home=_absolute(values["codex_home"], "Profil Codex sur ROMEO"))
    profiles = dict(result.get("profiles") or {})
    profiles["cpu"] = {**(profiles.get("cpu") or {}), "architecture": "x86_64",
                       "python": _absolute(values["python"], "Python de Forest"),
                       "codex": _absolute(values["codex"], "Client Codex"), "spack_packages": packages}
    result["profiles"] = profiles
    url, key = values.get("dsh_base_url", ""), values.get("dsh_api_key_file", "")
    if url:
        try:
            result["dsh_romeo"] = validate_dsh({"base_url": url, "api_key_file": key})
        except InfrastructureError as exc:
            raise AppError("Passerelle DeepSeek : " + str(exc)) from exc
    elif "dsh_base_url" in answers:
        result.pop("dsh_romeo", None)  # Cleared on purpose: OpenAI models only.
    return result


def save(path: Path, answers: dict) -> dict:
    try:
        existing = json.loads(path.read_text(encoding="utf8")) if path.is_file() else None
    except (OSError, ValueError):
        existing = None
    value = settings_from(answers, existing if isinstance(existing, dict) else None)
    if path.is_file():
        shutil.copyfile(path, path.with_name(path.name + ".previous"))
    atomic_json(path, value)
    return current(path)


async def _entries(client, folder: str) -> list[dict]:
    try:
        listing = await client.call("list_dir", path=folder, limit=5000)
    except InfrastructureError:
        return []
    return [entry for entry in listing.get("entries", []) if isinstance(entry, dict)]


async def _present(client, path: str) -> bool:
    entries = await _entries(client, str(PurePosixPath(path).parent))
    return any(entry.get("name") == PurePosixPath(path).name for entry in entries)


async def _exists(client, path: str) -> bool:
    try:
        await client.call("list_dir", path=path, limit=1)
    except InfrastructureError:
        return False
    return True


async def test(settings: dict, connector) -> dict:
    """Plain checks of a saved romeo.json through the ROMEO connector; nothing is started."""
    checks, suggestions = [], {}

    def check(label, ok, detail=""):
        checks.append({"label": label, "ok": bool(ok), "detail": "" if ok else detail})

    login = login_of(settings)
    cpu = (settings.get("profiles") or {}).get("cpu") or {}
    try:
        async with connector(Path(settings["codex_config"])) as client:
            check("Connecteur ROMEO", True)
            check("Compte ROMEO", await _exists(client, f"/home/{login}"),
                  f"Le dossier /home/{login} est introuvable : vérifiez l'identifiant.")
            parent = str(PurePosixPath(settings["base_dir"]).parent)
            check("Dossier de travail", await _exists(client, parent),
                  f"Le dossier {parent} est introuvable sur ROMEO.")
            for label, key in (("Python de Forest", "python"), ("Client Codex", "codex")):
                check(label, await _present(client, cpu.get(key, "")),
                      f"{cpu.get(key)} est introuvable : le runtime Forest n'est pas installé à cet "
                      "endroit (guide : docs/APPLICATION.md, section Configuration ROMEO).")
            dsh = settings.get("dsh_romeo")
            observed = None
            try:
                status = await client.call("romeollm_gateway_status")
                match = GATEWAY.search(str(status.get("output", "")))
                observed = match and match.group(1)
            except (InfrastructureError, AttributeError):
                status = None
            if observed and (not dsh or dsh.get("base_url") != observed):
                suggestions["dsh_base_url"] = observed
            if dsh:
                key = dsh["api_key_file"]
                present = await _present(client, key)
                check("Clé de la passerelle DeepSeek", present,
                      "Clé absente. Sur ROMEO : " + KEY_COMMANDS.format(path=key))
                if not present:
                    # A key saved earlier under a dated name, e.g. romeo-llm-20261207.key.
                    folder = f"/home/{login}/.config/forest"
                    keys = sorted((e for e in await _entries(client, folder)
                                   if str(e.get("name", "")).startswith("romeo-llm") and not e.get("is_dir")),
                                  key=lambda e: str(e.get("modified", "")))
                    if keys:
                        suggestions["dsh_api_key_file"] = folder + "/" + keys[-1]["name"]
                ready = bool(status) and "dsh-deepseek-v4.1-flash-1017-1m : prêt" in str(status.get("output", ""))
                check("Passerelle DeepSeek", observed == dsh["base_url"] and ready,
                      ("Passerelle observée : " + observed + ". Reprenez cette adresse." if observed and
                       observed != dsh["base_url"] else
                       "Aucune passerelle DeepSeek prête sur ROMEO : démarrez dsh-romeo et son modèle."))
            else:
                check("Passerelle DeepSeek", False,
                      "Non configurée : le modèle par défaut, DeepSeek, ne pourra pas être lancé."
                      + (" Passerelle observée : " + observed + "." if observed else ""))
    except (OSError, ValueError, InfrastructureError) as exc:
        check("Connecteur ROMEO", False, "Le connecteur ROMEO ne répond pas : " + str(exc)
              + ". Vérifiez qu'il fonctionne dans Codex sur ce poste.")
    return {"ok": all(item["ok"] for item in checks), "checks": checks, "suggestions": suggestions}
