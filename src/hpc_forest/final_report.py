"""The end-of-campaign report: one fixed template, filled from recorded facts.

No model writes this report and none is called for it. fill() copies measurements, counts,
identifiers and durations from the campaign's records into fixed sections with fixed wording.
The only model text it carries is quoted from what the campaign already recorded: the tree
subjects and the proposal of the retained variant. markdown() renders the filled template;
the application renders the same structure, so the page and the file show the same report.
"""
from __future__ import annotations

import re
import statistics
import time

from .support.protocol import v2
from .support.protocol import version as protocol_version
from .support.validation import finite_number, positive_number

SCHEMA = "hpc-forest-final-report-v1"
TITLE = "Rapport de fin de campagne"
DASH = "—"
GROUP = "\u00a0"  # Thousands separator: a no-break space, wide enough to read in a table.

# Registry statuses of a campaign that has not reached its final confirmation.
ACTIVE = {"running": "running", "searching": "running", "initialized": "initialized",
          "checkpointed": "checkpointed", "failed": "failed", "confirming": "confirming",
          "postprocessing": "confirming"}
VERDICTS = {
    "confirmed": "Gain confirmé", "no_gain": "Aucun gain confirmé",
    "unconfirmed": "Résultat non confirmé", "running": "Recherche en cours",
    "confirming": "Confirmation en cours", "initialized": "Campagne initialisée",
    "checkpointed": "Campagne au point de reprise", "failed": "Campagne interrompue",
}
PHASES = {"search": "Recherche", "postprocess": "Assemblage final", "confirmation": "Confirmation"}
TRIAL_STATES = {"valid": "correct", "incorrect": "incorrect", "pending": "en attente",
                "infrastructure_error": "erreur d'infrastructure"}
STOPS = {"budget_exhausted": "budget de recherche atteint", "search_complete": "recherche terminée",
         "search_closed": "recherche close", "infrastructure_error": "erreurs d'infrastructure"}
ASSEMBLY = {"complete": "terminé, confirmation attendue", "started": "en cours",
            "interrupted": "interrompu"}
HOLDOUT_STATES = {"measured": "mesurée", "cancelled_budget": "non mesurée (budget épuisé)",
                  "incorrect": "sortie incorrecte", "runtime_failed": "échec à l'exécution",
                  "contract_violation": "contrat enfreint"}
TUNED_STATES = {"cancelled_budget": "non mesurée (budget épuisé)",
                "build_failed": "échec de la compilation optimisée",
                "incorrect": "référence optimisée incorrecte",
                "runtime_failed": "échec à l'exécution de la référence optimisée",
                "tuned_incorrect": "sortie incorrecte de la référence optimisée",
                "tuned_runtime_failed": "échec à l'exécution de la référence optimisée",
                "winner_incorrect": "sortie incorrecte de la version candidate",
                "winner_runtime_failed": "échec à l'exécution de la version candidate"}
RELIABILITY = ("Un essai dont les échantillons de tri annoncent le gain minimal est remesuré en paires "
               "neuves, entrelacées avec la référence. Sa récompense de recherche vient de cette série. "
               "Les charges réservées et la référence optimisée sont mesurées une fois, à la "
               "confirmation finale. La référence optimisée ne change pas la décision.")
MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
          "octobre", "novembre", "décembre")
# Bounds of the quoted model text: a report stays a page, the records keep the full text.
SUBJECT, STATEMENT, STATEMENTS, HYPOTHESIS, FILES = 140, 280, 6, 600, 8
QUOTED = ("Ces textes ont été enregistrés par le générateur de la version retenue avec sa "
          "proposition : ils décrivent son intention. Les temps et la correction viennent des "
          "mesures du contrôleur.")


def outcome(status, best, epoch, protocol_id) -> dict:
    """The displayed state and the confirmed times; the application and the report share this rule.

    A selection from another epoch or protocol, or one without two positive times, confirms
    nothing. A campaign still running keeps its state and any earlier confirmed selection.
    """
    if best and (best.get("epoch") != epoch or best.get("protocol_id") != protocol_id):
        best = None
    # Protocol 2 records its decision statistic (medians) beside the historical means.
    reference = best.get("reference_median_seconds", best.get("reference_seconds")) if best else None
    retained = best.get("median_seconds", best.get("mean_seconds")) if best else None
    if not (positive_number(reference) and positive_number(retained)):
        return {"state": ACTIVE.get(status, "unconfirmed"), "best": None,
                "reference_seconds": None, "seconds": None}
    state = ACTIVE.get(status) or (
        "no_gain" if best.get("is_baseline") or retained >= reference else "confirmed")
    return {"state": state, "best": best, "reference_seconds": reference, "seconds": retained}


def research(trial: dict) -> bool:
    """A trial of a research tree: neither an integration nor the final assembly."""
    return (trial["phase"] == "search" and trial["kind"] != "intermediate_integration"
            and trial["role"] != "G")


def research_trees(plan: dict | None, added, trials: list[dict]) -> list[dict]:
    """The research trees in display order, each as its recorded child.

    The plan's children, the trees added during the run other than intermediate integrations,
    then any other role holding a research trial. A role keeps its first record.
    """
    added = list(added.values()) if isinstance(added, dict) else added if isinstance(added, list) else []
    children = list((plan or {}).get("children") or [])
    children += [child for child in added if child.get("kind") != "intermediate_integration"]
    trees = {}
    for child in children:
        trees.setdefault(child["role"], child)
    for trial in trials:
        if research(trial):
            trees.setdefault(trial["role"], {"role": trial["role"]})
    return list(trees.values())


def _number(value, digits: int = 3) -> str:
    """French notation with at most `digits` decimals and no trailing zero."""
    text = f"{value:,.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", GROUP).replace(".", ",")


def seconds(value) -> str:
    """A duration in the unit the application shows it in: µs, ms or s."""
    if not finite_number(value) or value < 0:
        return DASH
    scale, unit = (1e6, "µs") if value < .001 else (1e3, "ms") if value < 1 else (1, "s")
    return _number(value * scale) + " " + unit


def _percent(fraction) -> str:
    return _number(100 * fraction, 1) + " %"


def _count(value) -> str:
    return _number(value, 0) if finite_number(value) else DASH


def _signed(fraction) -> str:
    """A relative gain with its sign: positive is faster, negative slower."""
    if not finite_number(fraction):
        return DASH
    return ("+" if fraction > 0 else "\u2212" if fraction < 0 else "") + _percent(abs(fraction))


def _median(times) -> float | None:
    """The median of recorded times, or None when one of them is not a positive number."""
    if not isinstance(times, list) or not times or not all(positive_number(value) for value in times):
        return None
    return statistics.median(times)


def _plural(count: int, one: str, many: str) -> str:
    """A count with its noun; French keeps the singular for zero and one."""
    return f"{_count(count)} {one if count < 2 else many}"


def _duration(value) -> str:
    if not finite_number(value) or value < 0:
        return DASH
    if value < 1:
        return "moins d'une seconde"
    hours, rest = divmod(round(value), 3600)
    minutes, secs = divmod(rest, 60)
    parts = [f"{hours} h"] if hours else []
    if minutes:
        parts.append(f"{minutes} min")
    if secs and not hours:
        parts.append(f"{secs} s")
    return " ".join(parts)


def _date(stamp) -> str:
    """A recorded instant in UTC, so the same campaign reads the same on every machine."""
    if not positive_number(stamp):
        return DASH
    try:
        moment = time.gmtime(stamp)
    except (OverflowError, OSError, ValueError):
        return DASH
    day = "1er" if moment.tm_mday == 1 else str(moment.tm_mday)
    return (f"{day} {MONTHS[moment.tm_mon - 1]} {moment.tm_year}, "
            f"{moment.tm_hour:02d}:{moment.tm_min:02d} UTC")


def _clip(value, limit: int) -> str:
    """Recorded text on one line, cut with an ellipsis beyond `limit` characters."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _row(label: str, value: str, code: bool = False) -> dict:
    return {"label": label, "value": value, "code": code}


def _fields(*rows) -> dict | None:
    rows = [row for row in rows if row]
    return {"kind": "fields", "rows": rows} if rows else None


def _note(text: str) -> dict:
    return {"kind": "note", "text": text}


def _table(columns: list[str], rows: list[list[str]], numeric=()) -> dict:
    return {"kind": "table", "columns": columns, "numeric": list(numeric), "rows": rows}


def _section(title: str, *blocks, wide: bool = False) -> dict:
    """A titled group of blocks; wide asks a two-column layout for the full width."""
    return {"title": title, "wide": wide, "blocks": [block for block in blocks if block]}


def _verdict(result: dict) -> tuple[str, str]:
    state, best = result["state"], result["best"]
    reference, retained = result["reference_seconds"], result["seconds"]
    label = VERDICTS.get(state, VERDICTS["unconfirmed"])
    if state == "confirmed":
        return label, (
            f"Le programme retenu est {_number(reference / retained)} fois plus rapide que le "
            f"programme initial : {seconds(retained)} au lieu de {seconds(reference)}, soit "
            f"{_percent(1 - retained / reference)} de temps en moins.")
    if state == "no_gain" and best.get("is_baseline"):
        return label, ("À la confirmation, aucune variante n'a atteint le gain minimal exigé : "
                       "le programme initial est conservé et aucun gain n'est annoncé.")
    if state == "no_gain":
        return label, (
            f"À la confirmation, la version retenue n'est pas plus rapide que le programme initial "
            f"({seconds(retained)} contre {seconds(reference)}) : aucun gain n'est annoncé.")
    if state == "unconfirmed":
        return label, "Aucune version n'a été confirmée : aucun gain ni code optimisé n'est annoncé."
    if state == "failed":
        return label, ("La campagne s'est interrompue avant sa confirmation finale. Ce rapport "
                       "décrit l'état enregistré et n'annonce aucun résultat final.")
    return label, ("La campagne n'est pas terminée. Ce rapport est provisoire : il décrit l'état "
                   "enregistré et n'annonce aucun résultat final.")


def _kind(trial: dict | None) -> str:
    if trial is None:
        return "Variante confirmée"
    if trial["kind"] == "intermediate_integration":
        return f"Intégration intermédiaire {trial['role']}"
    if not research(trial):
        return f"Assemblage final {trial['role']}"
    return f"Variante de l'arbre {trial['role']}"


def _saved(reference: float, retained: float) -> str:
    change = 1 - retained / reference
    if change > 0:
        return _percent(change)
    return "aucun" if change == 0 else f"aucun ({_percent(-change)} de temps en plus)"


# Output of the retained program's fresh confirmation runs, compared with the original's.
OUTPUTS = {"verified": "identique à celle du programme initial",
           "reference_unstable": "non comparée : la sortie du programme initial change d'une exécution à l'autre",
           "unverifiable": "non comparée : sortie absente ou trop volumineuse",
           "mismatch": "différente de celle du programme initial"}


def _output(best: dict, record) -> dict | None:
    """The row only when the recorded final series measured the retained program itself."""
    if (best.get("is_baseline") or not isinstance(record, dict)
            or record.get("winner") != best.get("experiment_id")):
        return None
    status = record.get("output_verification")
    return _row("Sortie du programme", OUTPUTS[status]) if status in OUTPUTS else None


def _result(result: dict, trial: dict | None, remeasure=None) -> dict:
    best, reference, retained = result["best"], result["reference_seconds"], result["seconds"]
    if best is None:
        return _section("Résultat", _fields(
            _row("Temps du programme initial", DASH), _row("Temps de la version retenue", DASH),
            _row("Accélération", DASH), _row("Temps gagné", DASH), _row("Version retenue", "aucune")))
    baseline = bool(best.get("is_baseline"))
    bound = best.get("improvement_lower_bound")
    median = best.get("statistic") == "median"
    commit = best.get("commit")
    return _section(
        "Résultat",
        _fields(
            _row("Temps du programme initial", seconds(reference)),
            _row("Temps de la version retenue", seconds(retained)),
            _row("Accélération", _number(reference / retained) + " ×"),
            _row("Temps gagné", _saved(reference, retained)),
            _output(best, remeasure),
            median and _row("Borne basse du gain à 95 %",
                            _percent(bound) if finite_number(bound) else "non établie"),
            _row("Calcul des temps", ("médiane" if median else "moyenne") + " des mesures de confirmation"),
            _row("Version retenue", "Programme initial" if baseline else _kind(trial)),
            not baseline and _row("Identifiant", str(best.get("experiment_id") or DASH), True),
            _row("Commit", commit[:12] if isinstance(commit, str) and commit else DASH, True)),
        result["state"] in ACTIVE.values() and _note(
            "Ces valeurs sont celles de la dernière confirmation enregistrée, antérieure à "
            "l'état actuel de la campagne."))


def _declared(value) -> tuple[list[str], str, list[str]]:
    """Files, a list title and one-line statements recorded with a proposal; other shapes give none."""
    if isinstance(value, list):
        return [], "Transformations déclarées", [item for item in value if isinstance(item, str)]
    if not isinstance(value, dict):
        return [], "", []
    files = value.get("files")
    files = [name for name in files if isinstance(name, str)] if isinstance(files, list) else []
    if isinstance(value.get("retained"), list):
        return files, "Transformations déclarées", [
            item for item in value["retained"] if isinstance(item, str)]
    # An offline recipe records its parameters instead of sentences.
    return files, "Paramètres de la variante", [
        f"{key} = {item}" for key, item in value.items()
        if key != "files" and type(item) in {int, float, str, bool}]


def _changes(result: dict, trial: dict | None, subjects: dict) -> dict:
    best, title = result["best"], "Ce qui a changé"
    if best is None:
        return _section(title, _note("Aucune version n'est retenue : il n'y a aucune modification à décrire."))
    if best.get("is_baseline"):
        return _section(title, _note("Le programme initial est conservé tel quel : aucun fichier n'est modifié."))
    if trial is None:
        return _section(title, _note("La proposition de la version retenue ne figure pas dans les preuves lues."))
    files, heading, statements = _declared(trial.get("transformations"))
    statements = [_clip(item, STATEMENT) for item in statements if item.strip()]
    if len(statements) > STATEMENTS:
        extra = len(statements) - STATEMENTS
        statements = statements[:STATEMENTS] + [
            f"… et {_plural(extra, 'autre déclaration enregistrée', 'autres déclarations enregistrées')}."]
    subject = subjects.get(trial["role"]) if research(trial) else ""
    sources = [str(source) for source in trial.get("sources") or []]
    hypothesis = trial.get("hypothesis")
    hypothesis = _clip(hypothesis, HYPOTHESIS) if isinstance(hypothesis, str) else ""
    shown = files[:FILES] + ([f"… et {len(files) - FILES} autres"] if len(files) > FILES else [])
    described = bool(statements or hypothesis)
    return _section(
        title,
        _fields(
            subject and _row("Sujet de l'arbre", subject),
            sources and _row("Variantes combinées", ", ".join(sources), True),
            shown and _row("Fichiers modifiés", ", ".join(shown), True)),
        statements and {"kind": "list", "title": heading, "items": statements},
        hypothesis and {"kind": "quote", "title": "Hypothèse de départ", "text": hypothesis},
        _note(QUOTED if described else "Le générateur n'a enregistré aucune description pour cette version."))


def _assembly(config: dict, postprocess: dict | None, final_g: dict | None, best: dict | None) -> str:
    final_g, postprocess = final_g or {}, postprocess or {}
    if final_g.get("status") == "confirmed":
        kept = best is not None and best.get("experiment_id") == final_g.get("experiment_id")
        return "confirmé correct et retenu" if kept else "confirmé correct, non retenu"
    if final_g.get("status") == "rejected":
        return "rejeté à la confirmation"
    if not postprocess and not (config.get("completion") or {}).get("confirm_final_g"):
        return "sans objet"
    return ASSEMBLY.get(str(postprocess.get("status")), "non réalisé")


def _progress(facts: dict, result: dict, trials: list[dict]) -> dict:
    timing, postprocess = facts.get("timing") or {}, facts.get("postprocess") or {}
    started, finished, closed = (timing.get(key) for key in ("started", "finished", "search_finished"))
    target = timing.get("target_seconds")

    def elapsed(end):
        return end - started if finite_number(started) and finite_number(end) and end >= started else None

    total = _duration(elapsed(finished))
    if total != DASH and positive_number(target):
        total += f" (durée cible : {_duration(target)})"
    correct = sum(trial["correct"] is True for trial in trials)
    incorrect = sum(trial["correct"] is False for trial in trials)
    tally = (f"({_plural(correct, 'correct', 'corrects')}, {_plural(incorrect, 'incorrect', 'incorrects')}, "
             f"{_count(len(trials) - correct - incorrect)} sans verdict)")
    recorded = max(facts.get("trial_count") or 0, len(trials))
    stop = str(postprocess.get("search_stop_reason") or "")
    return _section("Déroulement", _fields(
        _row("Début", _date(started)),
        _row("Fin", _date(finished)),
        _row("Durée totale", total),
        _row("Durée de la recherche", _duration(elapsed(closed))),
        _row("Durée de l'assemblage final", _duration(postprocess.get("elapsed_seconds"))),
        _row("Arrêt de la recherche", STOPS.get(stop, stop.replace("_", " ")) if stop else DASH),
        _row("Essais enregistrés", f"{_count(recorded)} {tally}" if recorded == len(trials) else
             f"{_count(recorded)}, dont les {_count(len(trials))} premiers lus {tally}"),
        _row("Assemblage final", _assembly(facts.get("config") or {}, postprocess,
                                           facts.get("final_g"), result["best"]))))


def _fastest(trials: list[dict]) -> str:
    times = [trial["seconds"] for trial in trials
             if trial["correct"] is True and positive_number(trial["seconds"])]
    return seconds(min(times)) if times else DASH


def _tally(name: str, subject: str, trials: list[dict]) -> list[str]:
    return [name, subject, _count(len(trials)),
            _count(sum(trial["correct"] is True for trial in trials)), _fastest(trials)]


def _trees(trees: list[dict], trials: list[dict]) -> dict:
    rows = [_tally(tree["role"], _clip(tree.get("subject") or "", SUBJECT) or DASH,
                   [trial for trial in trials if research(trial) and trial["role"] == tree["role"]])
            for tree in trees]
    combined = [trial for trial in trials if not research(trial)]
    if combined:
        rows.append(_tally("Intégrations", "Programmes combinés, évalués séparément des arbres", combined))
    if not rows:
        return _section("Arbres de recherche", _note("Aucun arbre de recherche enregistré."))
    return _section("Arbres de recherche", _table(
        ["Arbre", "Sujet", "Essais", "Corrects", "Meilleur temps"], rows, (2, 3, 4)), wide=True)


def _costs(costs: dict | None) -> dict:
    if not costs:
        return _section("Coûts", _note("Les coûts ne figurent pas dans les preuves lues."))
    total, phases = costs.get("total") or {}, costs.get("phases") or {}
    used = total.get("tokens_used", 0)
    rows = [[label, _count(phases[phase].get("tokens_used", 0))]
            for phase, label in PHASES.items() if phase in phases]
    other = used - sum(phases[phase].get("tokens_used", 0) for phase in PHASES if phase in phases)
    if other > 0:
        rows.append(["Autres phases", _count(other)])
    rows.append(["Total", _count(used)])
    unknown, bounded = total.get("unknown_usage_calls", 0), total.get("bounded_usage_calls", 0)
    return _section(
        "Coûts",
        _table(["Phase", "Tokens"], rows, (1,)),
        unknown and _note(_plural(unknown, "tâche n'a", "tâches n'ont")
                          + " pas de relevé d'usage complet : le total est approché."),
        bounded and _note(_plural(bounded, "tâche est comptée", "tâches sont comptées")
                          + " à son plafond : le total peut être surestimé."))


def _model(config: dict) -> tuple[str, str]:
    backend = config.get("backend")
    if backend == "recipe":
        return "aucun (recettes hors ligne)", ""
    settings = config.get("codex") or {} if backend == "codex" else config.get(backend) or {}
    name = settings.get("model") or backend or DASH
    effort = settings.get("reasoning_effort")
    pool = [f"{item.get('model')} ({item.get('reasoning_effort')})"
            for item in settings.get("generator_pool") or [] if isinstance(item, dict)]
    return str(name) + (f", effort {effort}" if effort else ""), ", ".join(pool)


def _conditions(facts: dict) -> dict:
    config, identity = facts.get("config") or {}, facts.get("identity") or {}
    protocol = config.get("protocol") or {}
    model, pool = _model(config)
    runs = [f"{_count(protocol[key])} {label}" for key, label in
            (("repetitions", "par essai"), ("confirmation_repetitions", "en confirmation"))
            if finite_number(protocol.get(key))]
    gain = config.get("minimum_gain")
    identifier = facts.get("protocol_id")
    # A campaign with an execution contract also recorded the processor, cores and GCC it ran on.
    allocation = identity.get("execution_validation")
    allocation = allocation if isinstance(allocation, dict) else {}
    processor = (allocation.get("cpu") or {}).get("model")
    cores, gcc = allocation.get("physical_cores"), (allocation.get("toolchains") or {}).get("gcc")
    return _section("Conditions de mesure", _fields(
        _row("Machine", str(identity.get("hostname") or DASH)),
        _row("Processeur", str(processor) if processor else DASH),
        _row("Cœurs alloués", _count(cores) if positive_number(cores) else DASH),
        _row("Architecture", str(identity.get("machine") or DASH)),
        _row("Compilateur", str((identity.get("compiler") or {}).get("flavor") or DASH)
             + (f" (GCC {gcc})" if gcc else "")),
        _row("Modèle", model),
        _row("Générateurs associés", pool or "aucun"),
        _row("Recherche", str(facts.get("search_policy") or DASH)),
        _row("Protocole", f"version {protocol_version(config)}"),
        _row("Identité du protocole", identifier[:16] if isinstance(identifier, str) and identifier
             else DASH, True),
        _row("Graine", _count(config.get("seed"))),
        _row("Répétitions", ", ".join(runs) or DASH),
        _row("Gain minimal exigé", _percent(gain) if finite_number(gain) else DASH)))


def _remeasure_pairs(config: dict) -> int | None:
    """Fresh pairs per search candidate claiming the minimum gain; None when the protocol has none."""
    pairs = (config.get("protocol") or {}).get("search_remeasure")
    return pairs if v2(config) and type(pairs) is int and pairs >= 0 else None


def _search_remeasure(config: dict, trials: list[dict]) -> list[dict]:
    """The setting and the recorded fresh series of search candidates that claimed the minimum gain."""
    pairs = _remeasure_pairs(config)
    setting = ("absente de cette campagne" if pairs is None else "désactivée" if pairs == 0
               else _plural(pairs, "paire neuve", "paires neuves") + " par gain annoncé")
    records = [trial["search_remeasure"] for trial in trials if isinstance(trial.get("search_remeasure"), dict)]
    completed = [record for record in records if record.get("status") == "completed"
                 and finite_number(record.get("gain")) and finite_number(record.get("screening_gain"))]
    faults = sum(record.get("status") == "candidate_fault" for record in records)
    stopped = sum(record.get("status") == "interrupted_by_deadline" for record in records)
    details = [text for text in (
        faults and _plural(faults, "échec du candidat", "échecs du candidat"),
        stopped and _plural(stopped, "interrompu par l'échéance", "interrompus par l'échéance")) if text]
    minimum = config.get("minimum_gain")
    kept = (f"{_count(sum(record['gain'] >= minimum for record in completed))} sur {_count(len(completed))}"
            if completed and finite_number(minimum) else DASH)
    means = (f"{_signed(statistics.mean(record['screening_gain'] for record in completed))} puis "
             f"{_signed(statistics.mean(record['gain'] for record in completed))}" if completed else DASH)
    return [_row("Remesure en recherche", setting),
            _row("Essais remesurés", _count(len(records)) + (f" ({', '.join(details)})" if details else "")),
            _row("Gain gardé après remesure", kept),
            _row("Gain moyen au tri puis après remesure", means)]


def _holdouts(protocol: dict, record: dict) -> tuple[str, dict | None]:
    """The summary of the holdout workloads of the final fresh series, and their table."""
    holdouts = [item for item in record.get("holdouts") or [] if isinstance(item, dict)]
    if not holdouts:
        return ("non mesurées" if protocol.get("holdout_benchmarks") else "aucune"), None
    measured = [item for item in holdouts if item.get("status") == "measured"]
    failed = [item for item in holdouts if item.get("status") not in {"measured", "cancelled_budget"}]
    slower = [item for item in measured if finite_number(item.get("upper_bound")) and item["upper_bound"] < 0]
    summary = f"{_plural(len(measured), 'mesurée', 'mesurées')} sur {_count(len(holdouts))}"
    if failed:
        summary += ", la version candidate échoue sur " + _plural(len(failed), "charge", "charges")
    elif slower:
        summary += (", la version candidate est significativement plus lente sur "
                    + _plural(len(slower), "charge", "charges"))
    elif measured:
        summary += ", aucun ralentissement significatif"
    rows = [[f"Charge {number}", HOLDOUT_STATES.get(str(item.get("status")), str(item.get("status")).replace("_", " ")),
             seconds(_median(item.get("reference_times"))), seconds(_median(item.get("winner_times"))),
             _signed(item.get("gain")), _signed(item.get("upper_bound"))]
            for number, item in enumerate(holdouts, 1)]
    return summary, _table(
        ["Charge réservée", "État", "Programme initial", "Version candidate", "Gain", "Borne haute à 95 %"],
        rows, (2, 3, 4, 5))


def _tuned(protocol: dict, record: dict) -> tuple[str, dict | None]:
    """The summary of the reference built with tuned options, and its table of median times."""
    tuned = record.get("tuned_reference")
    if not isinstance(tuned, dict):
        return ("non mesurée" if protocol.get("tuned_reference_build") else "non demandée"), None
    status = str(tuned.get("status"))
    if status != "measured":
        return TUNED_STATES.get(status, "échec : " + status.replace("_", " ")), None
    summary = (f"gain de la version candidate {_signed(tuned.get('gain'))}, borne basse "
               f"{_signed(tuned.get('lower_bound'))}, gain de la référence optimisée sur le programme "
               f"initial {_signed(tuned.get('tuned_gain'))}")
    if tuned.get("output_verification") == "mismatch":
        summary += ", sortie différente du programme initial"
    return summary, _table(["Programme", "Temps médian"], [
        ["Programme initial", seconds(_median(tuned.get("reference_times")))],
        ["Référence optimisée", seconds(_median(tuned.get("tuned_times")))],
        ["Version candidate", seconds(_median(tuned.get("winner_times")))]], (1,))


def _reliability(facts: dict, trials: list[dict]) -> dict:
    """Fresh series during the search, holdout workloads and the tuned reference of the final series."""
    config = facts.get("config") or {}
    protocol = config.get("protocol") or {}
    record = facts.get("remeasure") if isinstance(facts.get("remeasure"), dict) else {}
    search = _search_remeasure(config, trials)
    holdouts, holdout_table = _holdouts(protocol, record)
    tuned, tuned_table = _tuned(protocol, record)
    winner = record.get("winner")
    explained = bool(record or _remeasure_pairs(config)
                     or any(isinstance(trial.get("search_remeasure"), dict) for trial in trials))
    return _section(
        "Fiabilité des mesures",
        _fields(*search,
                _row("Candidat de la remesure finale", str(winner) if winner else DASH, bool(winner)),
                _row("Charges réservées", holdouts),
                _row("Référence optimisée", tuned)),
        holdout_table, tuned_table,
        explained and _note(RELIABILITY))


def _limits(config: dict, policy) -> dict:
    application = bool(config.get("app_protocol"))
    binary = ["Recherche binary-greedy : au plus deux enfants par nœud ; la branche écartée reste "
              "archivée et n'est plus développée."] if policy == "binary-greedy" else []
    return _section("Limites de lecture", {"kind": "list", "title": "", "items": binary + [
        "Ces mesures valent pour cette machine, ce compilateur et ce protocole ; elles ne se "
        "transposent pas telles quelles à une autre cible.",
        ("Les confirmations réexécutent la commande de test fournie, avec FOREST_PHASE=confirmation. "
         "L'application ne crée pas de cas de correction supplémentaires. Les tours de mesure sont "
         "entrelacés ; le temps porte sur la commande complète, lancement du programme compris.")
        if application else
        "Les confirmations utilisent d'autres cas de correction et des tours de mesure entrelacés.",
        "Un temps mesuré pendant la recherche ne remplace pas la confirmation finale.",
        "Une erreur d'infrastructure laisse un score absent ; un programme incorrect reçoit un "
        "score nul. Un doublon n'ajoute aucune observation à TreeQuest.",
        "Une démonstration avec recettes C ne mesure pas la qualité d'un LLM ni la supériorité de H sur U."
        if config.get("backend") == "recipe" else
        "Les essais ne constituent pas un classement contrôlé des modèles : ils portent sur des "
        "codes et des parents différents.",
    ]})


def _annex(trials: list[dict], recorded: int) -> dict:
    rows = []
    for trial in trials:
        state, commit = str(trial.get("state") or DASH), trial.get("commit")
        rows.append([
            str(trial["id"]), str(trial["role"]),
            PHASES.get(trial["phase"], str(trial["phase"])).lower(),
            TRIAL_STATES.get(state, state.replace("_", " ")),
            seconds(trial["seconds"]), commit[:12] if isinstance(commit, str) else DASH])
    return _section(
        "Annexe : essais enregistrés",
        _table(["Essai", "Arbre", "Phase", "État", "Temps mesuré", "Commit"], rows, (4,))
        if rows else _note("Aucun essai enregistré."),
        recorded > len(trials) and _note(
            f"Cette annexe liste les {_count(len(trials))} premiers essais sur {_count(recorded)}."),
        wide=True)


def fill(facts: dict, *, annex: bool = True) -> dict:
    """Fill the fixed template from a campaign's recorded facts.

    facts holds recorded values only, each optional except trials' keys:
    name, status, epoch, protocol_id, config, identity, search_policy, best_confirmed, final_g,
    postprocess; remeasure, the fresh series of the final confirmation; trees as [{"role",
    "subject"}] in display order; trials as [{"id", "role", "phase", "kind", "state", "correct",
    "seconds", "commit", "hypothesis", "transformations", "sources"}], each optionally with its
    "search_remeasure" record; trial_count, larger than len(trials) when the reader truncated them; costs as
    {"total", "phases"} of Registry.costs() records, or None; timing as {"started",
    "search_finished", "finished", "target_seconds"}; exports as the descriptions of the files
    written next to the report.
    """
    config, trials = facts.get("config") or {}, facts.get("trials") or []
    result = outcome(facts.get("status"), facts.get("best_confirmed"), facts.get("epoch"),
                     facts.get("protocol_id"))
    best = result["best"]
    trial = next((item for item in trials if item["id"] == best.get("experiment_id")),
                 None) if best and not best.get("is_baseline") else None
    trees = facts.get("trees") or []
    label, summary = _verdict(result)
    sections = [
        _result(result, trial, facts.get("remeasure")),
        _changes(result, trial, {tree["role"]: _clip(tree.get("subject") or "", SUBJECT)
                                 for tree in trees}),
        _progress(facts, result, trials),
        _conditions(facts),
        _reliability(facts, trials),
        _trees(trees, trials),
        _costs(facts.get("costs")),
        _limits(config, facts.get("search_policy")),
    ]
    if facts.get("exports"):
        sections.append(_section("Fichiers joints", {
            "kind": "list", "title": "", "items": list(facts["exports"])}))
    if annex:
        sections.append(_annex(trials, max(facts.get("trial_count") or 0, len(trials))))
    return {"schema": SCHEMA, "title": TITLE, "name": str(facts.get("name") or ""),
            "state": result["state"], "verdict": label, "summary": summary, "sections": sections}


def _text(value) -> str:
    """One line of Markdown that renders as the given text, whatever a model wrote in it.

    Every run of whitespace becomes one plain space, the no-break thousands separator included.
    """
    text = re.sub(r"([\\`*\[\]<>~$|])", r"\\\1", " ".join(str(value).split()))
    # Underscores inside a word stay readable: only a boundary one opens or closes emphasis.
    text = re.sub(r"(?<![A-Za-z0-9])_|_(?![A-Za-z0-9])", r"\\_", text)
    text = re.sub(r"&(?=#?\w+;)", r"\\&", text)
    return re.sub(r"^([-+#=]|\d+(?=[.)]))", r"\1\\" if text[:1].isdigit() else r"\\\1", text)


def _code(value) -> str:
    text = " ".join(str(value).split())
    return f"`{text}`" if text and "`" not in text else _text(text)


def _blocks(block: dict) -> list[str]:
    kind = block["kind"]
    if kind == "fields":
        return [f"- **{_text(row['label'])}** : {_code(row['value']) if row['code'] else _text(row['value'])}"
                for row in block["rows"]]
    if kind == "table":
        numeric = set(block["numeric"])
        rule = ["---:" if index in numeric else "---" for index in range(len(block["columns"]))]
        return ["| " + " | ".join(cells) + " |" for cells in (
            [_text(column) for column in block["columns"]], rule,
            *([_text(cell) for cell in row] for row in block["rows"]))]
    heading = [f"**{_text(block['title'])}**", ""] if block.get("title") else []
    if kind == "list":
        return heading + [f"- {_text(item)}" for item in block["items"]]
    if kind == "quote":
        return heading + [f"> {_text(block['text'])}"]
    return [_text(block["text"])]


def markdown(report: dict) -> str:
    """The filled template as a Markdown document."""
    lines = [f"# {_text(report['title'])}", ""]
    if report["name"]:
        lines += [f"Campagne : **{_text(report['name'])}**", ""]
    lines += [f"**{_text(report['verdict'])}.** {_text(report['summary'])}", ""]
    for section in report["sections"]:
        lines += [f"## {_text(section['title'])}", ""]
        for block in section["blocks"]:
            lines += [*_blocks(block), ""]
    return "\n".join(lines).rstrip("\n") + "\n"
