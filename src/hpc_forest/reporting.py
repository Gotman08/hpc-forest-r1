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
    digest,
    file_digest,
    mission_provenance,
    verify_protected,
)
from .evolution_archive import view as diversity_view
from .final_report import fill, markdown, research_trees
from .forest import assignment, forest_plan, research_roles
from .gitops import git
from .model_skills import campaign_traces
from .registry import Registry
from .submission import delivery_manifest
from .support.budgets import mandatory_final_g
from .support.spreadsheet import inert_row

# Files that report() writes next to rapport.md, as the report's last section lists them.
EXPORTS = {
    "experiments.json": "temps bruts, sources, journaux et décisions de la campagne",
    "experiments.csv": "un essai par ligne",
    "search-diagnostics.json": "forme de la recherche et résultats par générateur",
    "search-generators.csv": "essais par générateur",
    "active-architecture.json": "état du pilotage actif",
    "active-control.csv": "appels de pilotage",
    "active-decisions.csv": "décisions de pilotage et leurs essais",
    "diversity-archive.json": "archive de diversité",
}


def _facts(payload: dict, epoch, output: Path) -> dict:
    """The recorded facts that final_report.fill() copies into the end-of-campaign report.

    Like the application, the report covers the current epoch: an earlier epoch measured another
    target or protocol. experiments.json and experiments.csv keep every epoch.
    """
    config, timing = payload["config"], payload["timing"]
    trials = [{"id": row["id"], "role": row["role"], "phase": row["budget_phase"], "kind": row["kind"],
               "state": row["state"], "correct": row["correct"], "seconds": row["mean_seconds"],
               "commit": row["commit"], "hypothesis": row["hypothesis"],
               "transformations": row["transformations"], "sources": row["sources"],
               "search_remeasure": row.get("search_remeasure")}
              for row in payload["experiments"] if row["epoch"] == epoch]
    return {
        "name": config.get("problem"), "status": payload["status"], "epoch": epoch,
        "protocol_id": payload["protocol_id"], "config": config, "identity": payload["identity"],
        "search_policy": search_label(config), "best_confirmed": payload["best_confirmed"],
        "final_g": payload["final_g_confirmation"], "postprocess": payload["postprocess"],
        "remeasure": payload.get("confirmation_remeasure"),
        "trees": research_trees(payload["forest_plan"],
                                payload["active_architecture"].get("created_trees"), trials),
        "trials": trials, "trial_count": len(trials),
        "costs": {"total": payload["costs"], "phases": payload["phase_costs"]},
        "timing": {"started": timing["started_at"], "search_finished": timing["search_finished_at"],
                   "finished": timing["confirmation_finished_at"] or timing["pipeline_finished_at"],
                   "target_seconds": timing["target_seconds"]},
        "exports": [f"{name} : {text}" for name, text in EXPORTS.items() if (output / name).is_file()],
    }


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
                    "search_remeasure": outcome.get("search_remeasure"),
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
            "confirmation_remeasure": db.get(f"confirmation_remeasure:{db.get('current_epoch')}"),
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
        (output / "rapport.md").write_text(
            markdown(fill(_facts(payload, db.get("current_epoch"), output))), encoding="utf-8")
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
