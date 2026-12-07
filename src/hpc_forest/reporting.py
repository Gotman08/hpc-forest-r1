from __future__ import annotations

import csv
import io
import json
import time
import zipfile
from pathlib import Path

from hpc_forest.memory.store import memory_summary
from hpc_forest.search import Search
from hpc_forest.search.diagnostics import diagnostics, trial_generator
from hpc_forest.search.policy import label as search_label

from .active_reporting import export as export_active
from .adaptive_budget import admission_deadline
from .compatibility import RETIRED_SETTINGS, historical_advisor, recorded_topology
from .core import (
    FileLock,
    ForestError,
    atomic_json,
    baseline_experiment,
    digest,
    file_digest,
    mission_provenance,
    verify_protected,
)
from .evolution_archive import view as diversity_view
from .forest import (
    BEST_GRAFT,
    assignment,
    best_graft_mother,
    forest_plan,
    pre_assembly_programs,
    research_roles,
    tree_leaders,
)
from .gitops import git
from .model_skills import campaign_traces
from .performance_evidence import thread_decomposition, timing_profile
from .registry import Registry
from .submission import delivery_manifest
from .support.budgets import mandatory_final_g
from .support.spreadsheet import inert_row


def assembly_loss(root: Path, db, epoch: int) -> dict:
    """(best K x best sqrt(P) among the finalists) / confirmed gain of the retained program.

    The finalists are the best program of every tree before the assembly, whether or not it
    reaches the confirmation plan: a program strong only in K or only in sqrt(P) is what an
    assembly can lose. K is a finalist's 1-thread gain over the reference and sqrt(P) its
    further p-thread factor, from the search samples of both. A descriptive ratio of measured
    factors: never a score, a reward or a sum of gains. It applies to any campaign, so that
    both arms of a pair read the same definition.
    """
    best = db.get("best_confirmed")
    if not best or best.get("epoch") != epoch:
        return {"status": "unavailable", "reason": "no_confirmed_program"}
    leaders = tree_leaders(pre_assembly_programs(db.archive(epoch)))
    if not leaders:
        return {"status": "unavailable", "reason": "no_finalist"}
    reference = baseline_experiment(epoch)
    profiles = {reference: timing_profile(root, db.evaluation_payload(reference) or {}),
                **{row["id"]: timing_profile(root, row) for row in leaders.values()}}
    unreadable = [identity for identity, timing in profiles.items() if timing["unavailable_logs"]]
    if unreadable:
        return {"status": "unavailable", "reason": "timing_logs_unavailable", "program_ids": unreadable}
    finalists = []
    for row in leaders.values():
        split = thread_decomposition(profiles[row["id"]], profiles[reference])
        if split:
            finalists.append({"id": row["id"], "tree_id": row["tree_id"], **split})
    if not finalists:
        # The protocol's samples record no matched 1-thread and p-thread configurations.
        return {"status": "unavailable", "reason": "no_thread_configurations"}
    retained = (best["reference_median_seconds"] / best["median_seconds"] if best.get("statistic") == "median"
                else best["reference_seconds"] / best["mean_seconds"])
    kernel = max(finalists, key=lambda finalist: finalist["kernel_gain"])
    threads = max(finalists, key=lambda finalist: finalist["thread_factor"])
    return {"status": "available", "finalists": finalists, "retained_id": best["experiment_id"],
            "retained_gain": retained,
            "best_kernel_gain": {"id": kernel["id"], "value": kernel["kernel_gain"]},
            "best_thread_factor": {"id": threads["id"], "value": threads["thread_factor"]},
            "lost_factor": kernel["kernel_gain"] * threads["thread_factor"] / retained,
            "interpretation": "Descriptive ratio of measured factors; never a score or a sum of gains"}


def graft_mechanism(post: dict) -> dict:
    """How far best-graft-v1 operated, to read before concluding on a pair; never a score.

    A step counts once it has a verdict: an infrastructure failure tried nothing. A retest is a
    registry idea that was neutral or deleterious on its own base.
    """
    queue = post.get("candidate_queue", [])
    tried = [step for step in post.get("steps", []) if step.get("verdict")]
    ideas = [step for step in tried if (step.get("candidate") or {}).get("category") == "registry_idea"]
    return {"tree_bests_queued": sum(item["category"] == "tree_best" for item in queue),
            "tree_bests_attempted": sum((step.get("candidate") or {}).get("category") == "tree_best"
                                        for step in tried),
            "registry_ideas_queued": sum(item["category"] == "registry_idea" for item in queue),
            "registry_ideas_attempted": len(ideas),
            "registry_ideas_retested": sum(step["candidate"]["effect_on_own_base"].get("effect")
                                           in {"neutral", "deleterious"} for step in ideas),
            "grafts_kept": sum(step["verdict"]["decision"] == "kept" for step in tried),
            # The winner's curse caught: grafts the search samples alone would have kept.
            "grafts_remeasured": sum(bool(step["verdict"].get("remeasurement")) for step in tried),
            "screen_gains_rejected_by_remeasure": sum(
                (step["verdict"].get("screen") or {}).get("decision") == "kept"
                and step["verdict"]["decision"] != "kept" for step in tried)}


def _graft_lines(post: dict, loss: dict) -> list[str]:
    """rapport.md: every best-graft-v1 step with its base, candidate, measures and verdict."""
    origin = {"tree_best": "meilleur d'un autre arbre", "registry_idea": "idée du registre"}
    decision = {"kept": "gardé", "rejected": "non gardé"}
    reasons = {"faster_beyond_threshold": "plus rapide au-delà du seuil", "below_threshold": "sous le seuil",
               "not_faster": "pas plus rapide", "incorrect": "incorrect", "unmeasured": "non mesuré",
               "duplicate_without_new_measurement": "doublon, aucune nouvelle mesure",
               "lower_bound_reaches_minimum_gain": "borne basse à 95 % au moins égale au gain minimal",
               "lower_bound_below_minimum_gain": "borne basse à 95 % sous le gain minimal",
               "remeasure_incorrect": "incorrect à la remesure", "remeasure_unavailable": "remesure impossible"}

    def seconds(value):
        return "—" if value is None else f"{value:.6f}"

    def share(value):
        return "—" if value is None else f"{value:.1%}"

    lines = [f"Intégration finale : `{BEST_GRAFT}`, assemblage glouton sur le meilleur programme. "
             f"Base initiale : `{post.get('initial_base_id')}` ; base finale : `{post.get('base_id')}`. "
             "Une greffe correcte et plus rapide sur ses échantillons de recherche est remesurée contre "
             "la base, en série neuve et entrelacée. Elle devient la base seulement si la borne basse "
             "bootstrap à 95 % de son gain médian atteint le gain minimal, comme une promotion finale. "
             "Les temps et le gain viennent de cette remesure quand elle a eu lieu.", "",
             "| Étape | Base | Candidat | Origine | Programme | Base (s) | Programme (s) | Gain "
             "| Borne basse 95 % | Gain minimal | Verdict |",
             "|---:|---|---|---|---|---:|---:|---:|---:|---:|---|"]
    for step in post.get("steps", []):
        verdict, candidate = step.get("verdict") or {}, step.get("candidate") or {}
        outcome = decision.get(verdict.get("decision"), "échec, score absent")
        lines.append(
            f"| {step['step']} | {step['base_id']} | {candidate.get('id', '—')} "
            f"| {origin.get(candidate.get('category'), 'aucun candidat')} | {step.get('mission_id', '—')} "
            f"| {seconds(verdict.get('base_seconds'))} | {seconds(verdict.get('result_seconds'))} "
            f"| {share(verdict.get('gain'))} | {share(verdict.get('lower_bound'))} "
            f"| {share(verdict.get('threshold'))} "
            f"| {outcome}{' (' + reasons.get(verdict['reason'], verdict['reason']) + ')' if verdict.get('reason') else ''} |")
    if post.get("stop_decision"):
        lines += ["", f"Arrêt de l'assemblage : {post['stop_decision'].get('reason', '')}."]
    mechanism = graft_mechanism(post)
    lines += ["", "Mécanisme : meilleurs d'autres arbres essayés "
              f"{mechanism['tree_bests_attempted']}/{mechanism['tree_bests_queued']} ; idées du registre essayées "
              f"{mechanism['registry_ideas_attempted']}/{mechanism['registry_ideas_queued']}, dont neutres ou "
              f"délétères {mechanism['registry_ideas_retested']} ; greffes gardées {mechanism['grafts_kept']} ; "
              f"greffes remesurées {mechanism.get('grafts_remeasured', 0)}, dont gains des échantillons de "
              f"recherche rejetés par la remesure {mechanism.get('screen_gains_rejected_by_remeasure', 0)}."]
    if loss["status"] == "available":
        lines += ["", f"Facteur perdu à l'assemblage : ×{loss['lost_factor']:.3f}, sur le meilleur programme "
                  "de chaque arbre avant l'assemblage "
                  f"(meilleur K ×{loss['best_kernel_gain']['value']:.3f} de `{loss['best_kernel_gain']['id']}`, "
                  f"meilleur √P ×{loss['best_thread_factor']['value']:.3f} de `{loss['best_thread_factor']['id']}`, "
                  f"gain retenu ×{loss['retained_gain']:.3f} de `{loss['retained_id']}`). "
                  "Chiffre descriptif, jamais un score."]
    else:
        unavailable = {"no_confirmed_program": "aucun programme confirmé dans cette époque",
                       "no_finalist": "aucun programme correct mesuré avant l'assemblage",
                       "timing_logs_unavailable": "journaux d'échantillons absents ou illisibles pour "
                                                  + ", ".join(f"`{i}`" for i in loss.get("program_ids", [])),
                       "no_thread_configurations": "le protocole n'enregistre pas de configurations "
                                                   "appariées à 1 et à p threads"}
        lines += ["", f"Facteur perdu à l'assemblage : indisponible ({unavailable[loss['reason']]})."]
    return lines + [""]


def report(root: Path, output: Path | None = None) -> Path:
    root = root.resolve()
    output = output or root / "report"
    output.mkdir(parents=True, exist_ok=True)
    db = Registry(root / "registry.sqlite3", readonly=True)
    try:
        rows = []
        for row in db.rows("SELECT * FROM trials ORDER BY created,id"):
            mission = json.loads(row["mission"])
            outcome = json.loads(row["result"]) if row["result"] else {}
            selected = trial_generator(db.get("config"), mission)
            rows.append(
                {
                    "id": row["id"],
                    "epoch": row["epoch"],
                    "role": row["role"],
                    "generator_model": selected.get("model"),
                    "generator_effort": selected.get("reasoning_effort"),
                    "search_action": mission.get("search_action", row["role"]),
                    "selection": mission.get("selection", {}),
                    "research_assignment": assignment(db, row["role"], row["epoch"]),
                    **mission_provenance(mission),
                    "budget_phase": mission.get("budget_phase", "search"),
                    "tree_id": row["tree_id"],
                    "trial_id": row["trial_id"],
                    "search_parent": mission["parent_id"],
                    "delegation_parent": mission["delegation_parent"],
                    "base_commit": mission["base_commit"],
                    "sources": mission["sources"],
                    "source_commits": mission["source_commits"],
                    "transformations": mission["transformations"],
                    "hypothesis": mission["hypothesis"],
                    "worktree": mission["worktree"],
                    "state": outcome.get("status", row["state"]),
                    "commit": outcome.get("commit"),
                    "correct": outcome.get("correct"),
                    "mean_seconds": outcome.get("mean_seconds"),
                    "score": outcome.get("score"),
                    "reason": outcome.get("reason", ""),
                    "times": outcome.get("times", []),
                    "logs": outcome.get("logs", []),
                }
            )
        config = db.get("config")
        started, deadline = db.get("started"), db.get("deadline")
        search_end = db.get(f"search_closed:{db.get('current_epoch')}")
        decision = db.get(f"adaptive_budget:{db.get('current_epoch')}")
        admission_end = decision["search_admission_deadline"] if decision else admission_deadline(db)
        postprocess = db.get(f"postprocess:{db.get('current_epoch')}")
        payload = {
            "config": db.get("config"),
            "identity": db.get("identity"),
            "protocol_id": db.get("protocol_id"),
            "costs": db.costs(),
            "phase_costs": {phase: db.costs(phase) for phase in ("search", "postprocess", "confirmation")},
            "postprocess": postprocess,
            "final_g_confirmation": db.get(f"final_g_confirmation:{db.get('current_epoch')}"),
            "forest_plan": forest_plan(db),
            "investigation": db.get(f"investigation:{db.get('current_epoch')}"),
            "diagnostic_collections": [json.loads(p.read_text(encoding="utf8"))
                for p in sorted((root / "diagnostics/collections").glob("*/summary.json"))],
            "mother_plan_review": db.get(f"mother_plan_review:{db.get('current_epoch')}"),
            "mother_conversation": db.get(f"mother_conversation:{db.get('current_epoch')}"),
            "model_skills": campaign_traces(db),
            "memory": memory_summary(db),
            "research_roles": research_roles(db),
            "research_scheduler": db.get(f"research_scheduler:{db.get('current_epoch')}"),
            "research_forests": [json.loads(row["value"]) for row in db.rows(
                "SELECT value FROM metadata WHERE key LIKE 'forest_plan:%' ORDER BY key")],
            "timing": {
                "started_at": started, "search_admission_deadline": admission_end,
                "search_finished_at": search_end,
                "search_elapsed_seconds": search_end - started if search_end is not None and started is not None else None,
                "drain_seconds": max(0, search_end - admission_end) if search_end is not None and admission_end is not None else None,
                "postprocess_elapsed_seconds": postprocess.get("elapsed_seconds") if postprocess else None,
                "confirmation_deadline": db.get(f"confirmation_deadline:{db.get('current_epoch')}"),
                "target_deadline": deadline,
                "target_seconds": config["budget"]["wall_seconds"],
                "adaptive_reserve": decision,
                "samples": db.get("timing_samples", {}),
                "confirmation_finished_at": db.get(f"confirmation_finished:{db.get('current_epoch')}"),
                "pipeline_finished_at": db.get(f"pipeline_finished:{db.get('current_epoch')}"),
                "overrun_seconds": max(0, (db.get(f"pipeline_finished:{db.get('current_epoch')}")
                                          or time.time()) - deadline) if deadline is not None else None,
            },
            "status": db.get("status"),
            "best_confirmed": db.get("best_confirmed"),
            "experiments": rows,
            "evaluations": db.evaluations("search") + db.evaluations("postprocess") + db.evaluations("confirmation"),
            "events": db.rows("SELECT * FROM events ORDER BY id"),
            "epochs": db.rows("SELECT * FROM epochs ORDER BY id"),
            "search_topology": recorded_topology(db) if RETIRED_SETTINGS.intersection(config) else Search(db).snapshot(),
            "search_diagnostics": diagnostics(config, db.rows("SELECT * FROM trials ORDER BY created,id")),
        }
        payload["active_architecture"] = export_active(db, output)
        if best_graft_mother(config):
            payload["forest_integration"] = {
                "policy": BEST_GRAFT, "control_contract": db.get("control_contracts", {}).get("integration"),
                "initial_base_id": (postprocess or {}).get("initial_base_id"),
                "final_base_id": (postprocess or {}).get("base_id"),
                "steps": len((postprocess or {}).get("steps", [])),
                "mechanism": graft_mechanism(postprocess or {}),
                "assembly_loss": assembly_loss(root, db, db.get("current_epoch", 1))}
        historical = historical_advisor(config, db.get("advisor_totals", {}))
        if historical is not None:
            payload["advisor"] = historical
        payload["diversity_archive"] = diversity_view(db, db.get("current_epoch", 1))
        if payload["diversity_archive"] is not None:
            atomic_json(output / "diversity-archive.json", payload["diversity_archive"])
        atomic_json(output / "experiments.json", payload)
        atomic_json(output / "search-diagnostics.json", payload["search_diagnostics"])
        model_rows = payload["search_diagnostics"]["models"]
        if model_rows:
            with (output / "search-generators.csv").open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(model_rows[0]))
                writer.writeheader()
                writer.writerows(inert_row(row) for row in model_rows)
        fields = [
            "id",
            "epoch",
            "role",
            "budget_phase",
            "tree_id",
            "trial_id",
            "search_parent",
            "delegation_parent",
            "base_commit",
            "commit",
            "sources",
            "state",
            "correct",
            "mean_seconds",
            "score",
            "reason",
            "kind", "base_source_id", "control_decision_id", "advice_ids", "authorized_import_ids",
            "generator_model", "generator_effort", "search_action", "selection",
        ]
        with (output / "experiments.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                # Reasons can quote compiler or model output.
                writer.writerow(inert_row({**row, **{k: json.dumps(row[k]) for k in
                    ("sources", "advice_ids", "authorized_import_ids", "selection")}}))
        best = db.get("best_confirmed")
        lines = [
            "# Rapport de campagne HPC Forest",
            "",
            f"État : `{payload['status']}`.",
            "",
            f"Méthode : `{payload['config']['method']}` ; génération : `{payload['config']['backend']}`.",
            f"Protocole : `{payload['protocol_id']}`.",
            f"Recherche : `{search_label(config)}`. Générateurs autorisés : `{json.dumps(config.get('codex', {}).get('generator_pool', []))}` "
            "(liste vide : modèle principal uniquement).",
            "Les fichiers search-diagnostics.json et search-generators.csv décrivent les essais ; "
            "ils ne constituent pas un classement contrôlé des modèles.",
            "",
            "Ces mesures concernent uniquement cette machine et ce protocole. "
            "Une démonstration avec recettes C ne mesure pas la qualité d'un LLM ni la supériorité de H sur U.",
            "",
            f"Coûts enregistrés : `{json.dumps(payload['costs'])}`.",
            f"Coûts par phase : `{json.dumps(payload['phase_costs'])}`.",
            f"Confirmation obligatoire de G final : `{json.dumps(payload['final_g_confirmation'], ensure_ascii=False)}`.",
            "",
        ]
        if best:
            # Protocol 2 decides on medians and records a confidence bound of the gain.
            timing = (f"Temps médian confirmé : {best['median_seconds']:.6f} s ; "
                      f"référence médiane : {best['reference_median_seconds']:.6f} s."
                      if best.get("statistic") == "median" else
                      f"Temps confirmé : {best['mean_seconds']:.6f} s ; "
                      f"référence confirmée : {best['reference_seconds']:.6f} s.")
            bound = best.get("improvement_lower_bound")
            lines += [
                f"Commit retenu après confirmation : `{best['commit']}`.",
                timing,
                f"Réduction mesurée : {best['improvement_fraction']:.1%}"
                + (f" (borne basse à 95 % : {bound:.1%})" if bound is not None else "") + ". "
                f"Référence conservée : {'oui' if best['is_baseline'] else 'non'}.",
                "",
            ]
        else:
            lines += ["Aucune version confirmée : aucun gain final n'est déclaré.", ""]
        if payload["forest_plan"]:
            selected = payload["forest_plan"]
            lines += [f"Mother a choisi **{len(selected['children'])} arbres AB-MCTS**, "
                      "exécutés tous en parallèle à chaque passe.", "",
                      "| Arbre | Sujet | Objectif Mother |", "|---|---|---|"]
            for child in selected["children"]:
                subject, objective = (child[key].replace("|", "\\|").replace("\n", " ") for key in ("subject", "objective"))
                lines += [f"| {child['role']} | {subject} | {objective} |"]
            lines += [""]
        if "forest_integration" in payload:
            lines += _graft_lines(postprocess or {}, payload["forest_integration"]["assembly_loss"])
        if payload["search_topology"]["policy"] == "binary-greedy":
            lines += ["Recherche : `binary-greedy` ; au plus deux enfants par nœud. "
                      "La branche écartée reste archivée et n'est plus développée.", ""]
        lines += [
            "| Expérience | Rôle | Phase | État | Temps mesuré (s) | Commit |",
            "|---|---|---|---|---:|---|",
        ]
        for row in rows:
            seconds = "—" if row["mean_seconds"] is None else f"{row['mean_seconds']:.6f}"
            lines.append(
                f"| {row['id']} | {row['role']} | {row['budget_phase']} | {row['state']} | {seconds} | {(row['commit'] or '')[:12]} |"
            )
        confirmation_description = (
            "Les confirmations réexécutent la commande de test fournie, avec FOREST_PHASE=confirmation. "
            "L'application ne crée pas de cas de correction supplémentaires. Les tours de mesure sont "
            "entrelacés ; le temps porte sur la commande complète, lancement du programme compris. "
            if config.get("app_protocol") else
            "Les confirmations utilisent d'autres cas de correction et des tours de mesure entrelacés. "
        )
        lines += [
            "",
            confirmation_description +
            "Les doublons n'ajoutent aucune observation à TreeQuest. Les erreurs d'infrastructure "
            "gardent un score absent. Voir experiments.json pour les temps bruts, les sources et les journaux.",
            "",
        ]
        (output / "rapport.md").write_text("\n".join(lines), encoding="utf-8")
        return output / "rapport.md"
    finally:
        db.close()


def package(root: Path, destination: Path) -> Path:
    root, destination = root.resolve(), destination.resolve()
    with FileLock(root / "campaign.lock"):
        db = Registry(root / "registry.sqlite3")
        try:
            best = db.get("best_confirmed")
            if not best:
                raise ForestError("Packaging requires an independently confirmed commit")
            verify_protected(root / "trusted", db.get("manifest"))
            outcome = db.evaluation_payload(best["experiment_id"], "confirmation")
            if outcome is None or digest(outcome) != best["evaluation_digest"]:
                raise ForestError("Confirmed evaluation receipt does not match the selected commit")
            if outcome["correct"] is not True or outcome["commit"] != best["commit"]:
                raise ForestError("No valid exact-commit confirmation")
            final = db.get(f"final_g_confirmation:{db.get('current_epoch')}")
            if mandatory_final_g(db.get("config")) and (
                    not final or final.get("status") not in {"confirmed", "rejected"}):
                raise ForestError("Packaging requires the mandatory final G confirmation")
            if mandatory_final_g(db.get("config")):
                final_evaluation = db.evaluation_payload(final["experiment_id"], "confirmation")
                post = db.get(f"postprocess:{db.get('current_epoch')}", {})
                if (final_evaluation is None or final_evaluation != final["outcome"]
                        or final["experiment_id"] != post.get("mission_id")
                        or final["outcome"].get("commit") != post.get("outcome", {}).get("commit")):
                    raise ForestError("Mandatory final G confirmation receipt does not match its committed program")
            raw = git(root / "repo", "archive", "--format=zip", best["commit"], binary=True)
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                delivery = delivery_manifest(archive, db.get("config"))
            manifest = {
                "format": "hpc-forest-submission-v1",
                "created_unix": time.time(),
                **best,
                "target": db.get("identity"),
                "protocol": db.get("config")["protocol"],
                "search_policy": search_label(db.get("config")),
                "generator_pool": db.get("config").get("codex", {}).get("generator_pool", []),
                "confirmation": outcome,
                "delivery": delivery,
                "final_g_confirmation": final,
                "forest_plan": forest_plan(db),
                "mother_conversation": db.get(f"mother_conversation:{db.get('current_epoch')}"),
            }
            destination.parent.mkdir(parents=True, exist_ok=True)
            tmp = destination.with_suffix(destination.suffix + ".tmp")
            tmp.write_bytes(raw)
            with zipfile.ZipFile(tmp, "a", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr(
                    "HPC_FOREST_MANIFEST.json", json.dumps(manifest, indent=2, ensure_ascii=False)
                )
            with zipfile.ZipFile(tmp) as archive:
                if archive.testzip() is not None:
                    raise ForestError("Submission archive integrity failed")
                if delivery_manifest(archive, db.get("config")) != delivery:
                    raise ForestError("Submission delivery differs from the confirmed source archive")
            tmp.replace(destination)
            sha = file_digest(destination)
            destination.with_suffix(destination.suffix + ".sha256").write_text(
                f"{sha}  {destination.name}\n", encoding="ascii"
            )
            db.event(
                "packaged", {"commit": best["commit"], "path": str(destination), "sha256": sha}
            )
            return destination
        finally:
            db.close()
