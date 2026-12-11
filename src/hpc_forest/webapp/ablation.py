"""Ablation of the search policy inside Forest's trees, through ordinary application missions.

Each run is the production pipeline: Mother plans N subjects, N trees search, the best
programs are assembled and the winner is confirmed. Only `search` (the policy that grows
each tree), the arm's models and the TreeQuest seed differ between runs; the seed is shared
by every arm of one block, so a block compares the arms under the same conditions. An arm
may set `model` and `reasoning_effort` (Mother, her critique, the analysts, the assembly)
and `generator_pool` (the models of the research trees); otherwise it uses the study's model.

    python -m hpc_forest.webapp.ablation freeze SPEC --work DIR --connection romeo-public.json
    python -m hpc_forest.webapp.ablation remote-pipeline SPEC --connection romeo-public.json \
        --commit SHA --output pipeline.json
    python -m hpc_forest.webapp.ablation collect DIR/upload/plan.json --output RESULTS
    python -m hpc_forest.webapp.ablation report RESULTS/runs.json --output RESULTS

freeze builds the missions exactly as the application does (Projects, prepare,
freeze_bundle, job_arguments) and writes the SLURM pipeline and the transfer list. It never
creates a mission record, so no running application submits them, and it submits nothing.
remote-pipeline writes a pipeline whose first stage downloads the pinned commit on ROMEO and
freezes the missions there (freeze --in-place): no bundle travels through the PC.
collect reads each campaign registry with reliability.read_campaign. report computes the
preregistered comparisons: ratios of geometric means with bootstrap intervals and an exact
paired sign-flip test.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import random
import re
import shlex
import shutil
import sqlite3
import statistics
import subprocess
import sys
import uuid
from pathlib import Path

from hpc_forest.search.policy import settings as search_settings

from ..core import ForestError, InfrastructureError, atomic_json, digest, file_digest
from ..model_policy import generator_pool
from ..reliability import read_campaign
from .execution import freeze_bundle, job_arguments
from .projects import Projects
from .store import Store

SPEC = "hpc-forest-ablation-spec-v1"
PLAN = "hpc-forest-ablation-plan-v1"
RUNS = "hpc-forest-ablation-runs-v1"
ANALYSIS = "hpc-forest-ablation-analysis-v1"
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
CASE_KEYS = {"name", "folder", "build_command", "test_command", "benchmark_command",
             "editable_paths", "expected_result_file", "statement"}
# The launch fields that may differ between two runs of one case: identities, policy, models, seed.
VARYING = {"id", "session_id", "search", "seed", "input_sha256", "model", "effort", "generator_pool",
           "web_research"}
ARM_KEYS = {"name", "search", "model", "reasoning_effort", "generator_pool", "web_research"}
EXACT_LIMIT = 20  # Pairs up to which the sign-flip test enumerates every assignment.


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ForestError(message)


def load_spec(path: Path) -> dict:
    spec = json.loads(Path(path).read_text(encoding="utf8"))
    _require(isinstance(spec, dict) and spec.get("schema") == SPEC, "Unknown ablation specification")
    _require(isinstance(spec.get("name"), str) and bool(NAME.fullmatch(spec["name"])),
             "The study needs a short safe name")
    seeds = spec.get("seeds")
    _require(isinstance(seeds, list) and len(seeds) >= 2 and len(set(seeds)) == len(seeds)
             and all(type(s) is int and 0 <= s <= 1_000_000_000 for s in seeds),
             "An ablation needs at least two distinct seeds, one per replicate")
    arms = spec.get("arms")
    _require(isinstance(arms, list) and len(arms) >= 2, "An ablation compares at least two arms")
    names = [arm.get("name") if isinstance(arm, dict) else None for arm in arms]
    _require(all(isinstance(n, str) and NAME.fullmatch(n) for n in names)
             and len(set(names)) == len(names), "Each arm needs a unique safe name")
    _require(all(isinstance(spec.get(key), str) and spec[key] for key in ("model", "reasoning_effort")),
             "The study needs a default model and its effort")
    for arm in arms:
        _require({"name", "search"} <= set(arm) <= ARM_KEYS,
                 "An arm is a name, a search policy and optionally its models: " + ", ".join(sorted(ARM_KEYS)))
        # The policy validator owns the allowed values; the arm keeps its normalized form.
        arm["search"] = search_settings({"search": arm["search"]})
        _require(type(web_research_of(arm)) is bool,
                 "Arm " + arm["name"] + ": web_research must be true or false")
        models = arm_models(spec, arm)
        try:
            pool = generator_pool(models)
        except InfrastructureError as exc:
            raise ForestError("Arm " + arm["name"] + ": " + str(exc)) from None
        if "generator_pool" in arm:
            arm["generator_pool"] = pool if arm["generator_pool"] else []
    _require(len({json.dumps(_arm_identity(spec, arm), sort_keys=True) for arm in arms}) == len(arms),
             "Two arms use the same search policy, models and web research setting")
    _require(spec.get("reference_arm") in names, "The reference arm must be one of the arms")
    cases = spec.get("cases")
    _require(isinstance(cases, list) and len(cases) >= 1, "An ablation needs cases")
    for case in cases:
        _require(isinstance(case, dict) and set(case) == CASE_KEYS
                 and isinstance(case["name"], str) and bool(NAME.fullmatch(case["name"])),
                 "Each case needs exactly: " + ", ".join(sorted(CASE_KEYS)))
    _require(len({c["name"] for c in cases}) == len(cases), "Case names must be unique")
    _require(type(spec.get("blocks_per_wave")) is int and spec["blocks_per_wave"] >= 1,
             "blocks_per_wave must be a positive integer")
    _require(type(spec.get("duration_minutes")) is int and 1 <= spec["duration_minutes"] <= 1440,
             "duration_minutes must be between 1 and 1440")
    analysis = spec.get("analysis")
    _require(isinstance(analysis, dict) and set(analysis) == {
        "minimum_gain", "confidence", "bootstrap_resamples", "bootstrap_seed"}
        and 0 <= analysis["minimum_gain"] < 1 and 0.5 < analysis["confidence"] < 1
        and type(analysis["bootstrap_resamples"]) is int and analysis["bootstrap_resamples"] >= 1000
        and type(analysis["bootstrap_seed"]) is int,
        "analysis needs minimum_gain, confidence, bootstrap_resamples >= 1000 and bootstrap_seed")
    return spec


def arm_models(spec: dict, arm: dict) -> dict:
    """The control model of an arm (Mother, critique, analysts, assembly) and its tree pool.

    An arm that names no model uses the study's model with no pool: the search-policy
    ablations keep their meaning. An empty pool means the control model grows the trees.
    """
    return {"model": arm.get("model", spec["model"]),
            "reasoning_effort": arm.get("reasoning_effort", spec["reasoning_effort"]),
            "generator_pool": arm.get("generator_pool", [])}


def _arm_identity(spec: dict, arm: dict) -> dict:
    return {"search": arm["search"], **arm_models(spec, arm), "web_research": web_research_of(arm)}


def web_research_of(arm: dict) -> bool:
    """Whether the arm's Mother and generators get the hpc_web tool; on unless the arm says false."""
    return arm.get("web_research", True)


def design(spec: dict) -> list[dict]:
    """Blocks (case, replicate) holding every arm, in launch order.

    The case order rotates with the replicate, so no case always runs first, and the arm
    order rotates with the block. All arms of a block share its seed and follow each other
    in the launch order. wave groups blocks_per_wave blocks: the missions that may run at once.
    """
    cases = [case["name"] for case in spec["cases"]]
    arms = [arm["name"] for arm in spec["arms"]]
    blocks = []
    for replicate, seed in enumerate(spec["seeds"], start=1):
        shift = (replicate - 1) % len(cases)
        blocks.extend((case, replicate, seed) for case in cases[shift:] + cases[:shift])
    runs = []
    for block, (case, replicate, seed) in enumerate(blocks):
        shift = block % len(arms)
        for arm in arms[shift:] + arms[:shift]:
            runs.append({"index": len(runs), "stage": f"{case}-{arm}-r{replicate}", "case": case,
                         "arm": arm, "replicate": replicate, "seed": seed, "block": block,
                         "wave": block // spec["blocks_per_wave"]})
    return runs


def _uploads(folder: Path) -> list[tuple[str, bytes]]:
    return [(path.relative_to(folder).as_posix(), path.read_bytes())
            for path in sorted(folder.rglob("*"))
            if path.is_file() and "__pycache__" not in path.relative_to(folder).parts]


def _engine_commit() -> dict:
    """The Git commit of the engine sources when they come from a clean checkout."""
    package = Path(__file__).resolve().parents[1]
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=package, capture_output=True,
                              text=True, timeout=30, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", str(package)], cwd=package,
                               capture_output=True, text=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "clean": None}
    return {"commit": head, "clean": not dirty.strip()}


def _analysis_command(plan: dict, python: str) -> str:
    quote = shlex.quote
    roots = " ".join(quote(run["root"]) for run in plan["runs"])
    return "\n".join([
        "set -eu", "umask 077", f"cd {quote(plan['remote_dir'])}", 'ENGINE=""',
        f"for root in {roots}; do",
        '  if [ -d "$root/engine/hpc_forest" ]; then ENGINE="$root/engine"; break; fi',
        "done",
        'test -n "$ENGINE"',
        'export PYTHONPATH="$ENGINE" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1',
        f"{python} -u -m hpc_forest.webapp.ablation collect plan.json --output results",
        f"{python} -u -m hpc_forest.webapp.ablation report results/runs.json --output results",
    ])


def _missions(runs: list[dict], study: str, concurrency: int, resources: dict) -> dict:
    """One SLURM array over the design order: task i runs runs/<stage of run i>.sh.

    At most concurrency missions run at once. The arms of a block are consecutive tasks,
    so they start together and share the gateway load of their moment.
    """
    quote = shlex.quote
    names = " ".join(quote(run["stage"]) for run in runs)
    command = "\n".join([
        "set -eu", f"stages=({names})", 'stage="${stages[$SLURM_ARRAY_TASK_ID]}"',
        f'bash {quote(study + "/runs")}/"$stage".sh',
    ])
    return {"name": "missions", "command": command,
            "array": f"0-{len(runs) - 1}%{min(concurrency, len(runs))}", **resources}


def _concurrency(spec: dict) -> int:
    return spec["blocks_per_wave"] * len(spec["arms"])


def pipeline(plan: dict, connection: dict) -> dict:
    """Every mission in one array, then the analysis once every task has ended."""
    profile = connection["profiles"]["cpu"]
    resources = {key: plan["runs"][0]["arguments"][key] for key in ("cpus_per_task", "mem_gb", "time_limit")}
    _require(all({key: run["arguments"][key] for key in resources} == resources for run in plan["runs"]),
             "Every mission of one array needs the same resources")
    stages = [_missions(plan["runs"], plan["remote_dir"], _concurrency(plan["spec"]), resources),
              {"name": "analyse", "command": _analysis_command(plan, shlex.quote(profile["python"])),
               "cpus_per_task": 1, "mem_gb": 4, "time_limit": "00:20:00",
               "depends_on": ["missions"], "condition": "afterany"}]
    return {"name": plan["spec"]["name"], "arch": "x64cpu",
            "spack_packages": profile.get("spack_packages", []), "stages": stages}


def _remote_dir(spec: dict, connection: dict) -> str:
    _require({"base_dir", "codex_home", "profiles"} <= set(connection) and "cpu" in connection["profiles"],
             "The connection needs base_dir, codex_home and a cpu profile")
    return connection["base_dir"].rstrip("/") + "/" + spec["name"]


def _time_limit(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:00"


def freeze(spec_path: Path, work: Path, connection: dict, *, in_place: bool = False,
           engine_commit: str | None = None) -> Path:
    """Freeze every mission of the design. Nothing is submitted, uploaded or recorded as a launch.

    in_place: work is the study directory on ROMEO itself; bundles land at their final paths
    and each run gets runs/<stage>.sh, the exact command the application would submit.
    """
    spec_path = Path(spec_path).resolve(strict=True)
    spec = load_spec(spec_path)
    remote_dir = _remote_dir(spec, connection)
    if in_place:
        # Compared as written, never resolved: on ROMEO /scratch_p is a link, and the jobs use
        # this spelling. Path equality still accepts either separator on Windows.
        _require(Path(work) == Path(remote_dir), "An in-place freeze writes to the study directory itself")
        work = Path(remote_dir)
    else:
        work = Path(work).resolve()
    _require(not work.exists(), "The ablation work directory already exists")
    # The study directory replaces the application directory: every root and bundle lands in it.
    settings = {**connection, "base_dir": remote_dir}
    work.mkdir(parents=True)
    upload = work if in_place else work / "upload"
    upload.mkdir(exist_ok=True)
    store = Store(work / "application")
    projects = Projects(store)
    searches = {arm["name"]: arm["search"] for arm in spec["arms"]}
    models = {arm["name"]: arm_models(spec, arm) for arm in spec["arms"]}
    webs = {arm["name"]: web_research_of(arm) for arm in spec["arms"]}
    project_ids = {}
    for case in spec["cases"]:
        folder = (spec_path.parent / case["folder"]).resolve(strict=True)
        expected = (folder / case["expected_result_file"]).read_text(encoding="utf8").strip()
        uploads = _uploads(folder)
        for arm in searches:
            imported = projects.import_files(f"Ablation {spec['name']} {case['name']} {arm}", uploads)
            project_ids[case["name"], arm] = (imported["id"], {
                **imported["contract"], "build_command": case["build_command"],
                "test_command": case["test_command"], "benchmark_command": case["benchmark_command"],
                "editable_paths": case["editable_paths"], "expected_result": expected,
                "statement": case["statement"], "target": "cpu",
                "duration_minutes": spec["duration_minutes"], **models[arm], "search": searches[arm],
                "web_research": webs[arm]})
    runs = []
    for run in design(spec):
        identifier, contract = project_ids[run["case"], run["arm"]]
        projects.update(identifier, {**contract, "seed": run["seed"]})
        prepared = projects.prepare(identifier)
        mission = {"id": uuid.uuid4().hex, "session_id": uuid.uuid4().hex, "prepared_id": prepared["id"]}
        bundle, launch = freeze_bundle(store, mission, settings)
        sha = file_digest(bundle)
        _require(launch["search"] == searches[run["arm"]] and launch.get("seed") == run["seed"],
                 "The frozen launch lost the arm's policy or seed")
        wanted = models[run["arm"]]
        _require(launch["model"] == wanted["model"] and launch["effort"] == wanted["reasoning_effort"]
                 and launch["generator_pool"] == (generator_pool(wanted) if wanted["generator_pool"] else []),
                 "The frozen launch lost the arm's models")
        _require(launch.get("web_research") is webs[run["arm"]],
                 "The frozen launch lost the arm's web research setting")
        local = upload / ("forest-app-" + mission["id"] + ".zip")
        shutil.copyfile(bundle, local)
        arguments = job_arguments(mission, settings, launch, sha)
        (upload / "runs").mkdir(exist_ok=True)
        (upload / "runs" / (run["stage"] + ".sh")).write_text(arguments["command"] + "\n", encoding="utf8")
        runs.append({**run, "mission_id": mission["id"], "session_id": mission["session_id"],
                     "root": remote_dir + "/forest-app-" + mission["id"],
                     "bundle": local.relative_to(work).as_posix(), "bundle_sha256": sha,
                     "remote_bundle": remote_dir + "/forest-app-" + mission["id"] + ".zip",
                     "arguments": arguments, "launch": launch})
    engines = {digest(run["launch"]["engine_files"]) for run in runs}
    _require(len(engines) == 1, "The engine changed while the missions were frozen")
    for case in spec["cases"]:
        same = {digest({k: v for k, v in run["launch"].items() if k not in VARYING | {"engine_files"}})
                for run in runs if run["case"] == case["name"]}
        _require(len(same) == 1, "Runs of one case differ beyond policy, models and seed: " + case["name"])
    plan = {"schema": PLAN, "spec": spec, "spec_sha256": file_digest(spec_path),
            "remote_dir": remote_dir, "engine_digest": engines.pop(),
            "engine": {"commit": engine_commit, "clean": True, "source": "pinned archive"}
            if engine_commit else _engine_commit(),
            "runs": [{k: v for k, v in run.items() if k != "launch"}
                     | {"search": run["launch"]["search"], "model": run["launch"]["model"],
                        "reasoning_effort": run["launch"]["effort"],
                        "generator_pool": run["launch"]["generator_pool"],
                        "web_research": run["launch"]["web_research"],
                        "duration_minutes": run["launch"]["duration_minutes"],
                        "allocation_seconds": run["launch"]["allocation_seconds"]} for run in runs],
            "preregistration": PREREGISTRATION}
    atomic_json(upload / "plan.json", plan)
    if in_place:
        return upload / "plan.json"
    atomic_json(work / "pipeline.json", pipeline(plan, connection))
    atomic_json(work / "transfers.json", [
        {"local_path": run["bundle"], "remote_path": run["remote_bundle"], "sha256": run["bundle_sha256"]}
        for run in plan["runs"]] + [
        {"local_path": "upload/runs/" + run["stage"] + ".sh",
         "remote_path": remote_dir + "/runs/" + run["stage"] + ".sh",
         "sha256": file_digest(upload / "runs" / (run["stage"] + ".sh"))} for run in plan["runs"]] + [
        {"local_path": "upload/plan.json", "remote_path": remote_dir + "/plan.json",
         "sha256": file_digest(upload / "plan.json")}])
    return upload / "plan.json"


REPOSITORY = "Gotman08/hpc-forest-r1"
FETCH = """import io, sys, tarfile, urllib.request
from pathlib import Path
destination, repository, commit = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
url = "https://codeload.github.com/" + repository + "/tar.gz/" + commit
data = urllib.request.urlopen(url, timeout=300).read()
folder = repository.split("/")[1] + "-" + commit
staging = destination.with_name(destination.name + ".fetch")
with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
    tops = {member.name.split("/", 1)[0] for member in archive.getmembers()}
    if tops != {folder}:
        raise SystemExit("unexpected archive content: " + repr(sorted(tops)))
    archive.extractall(staging, filter="data")
(staging / folder).rename(destination)
print("fetched", commit, len(data), "bytes")"""


def remote_pipeline(spec_path: Path, connection: dict, commit: str, *,
                    repository: str = REPOSITORY, spec_in_source: str | None = None) -> dict:
    """The whole study as three stages: download and freeze on ROMEO, missions, analysis.

    The first stage fetches the pinned commit from GitHub, then freezes every mission in
    place. The missions run as one array, only if that freeze succeeded; the analysis runs
    once every task has ended, whatever its outcome.
    """
    _require(bool(re.fullmatch(r"[0-9a-f]{40}", commit)), "Pin the engine with a full commit SHA")
    spec_path = Path(spec_path).resolve(strict=True)
    spec = load_spec(spec_path)
    study = _remote_dir(spec, connection)
    source = study + "-source"
    profile = connection["profiles"]["cpu"]
    quote = shlex.quote
    python = quote(profile["python"])
    relative = spec_in_source or spec_path.relative_to(Path(__file__).resolve().parents[3]).as_posix()
    connection_file = study + "-connection.json"
    freeze_command = "\n".join([
        "set -eu", "umask 077", f"test ! -e {quote(study)}", f"test ! -e {quote(source)}",
        f"mkdir -p {quote(connection['base_dir'])}",
        f"{python} - {quote(source)} {quote(repository)} {quote(commit)} <<'FETCH'", FETCH, "FETCH",
        f"cat > {quote(connection_file)} <<'CONNECTION'", json.dumps(connection, indent=2), "CONNECTION",
        f"export PYTHONPATH={quote(source + '/src')} PYTHONDONTWRITEBYTECODE=1",
        f"cd {quote(source)}",
        f"{python} -u -m hpc_forest.webapp.ablation freeze {quote(relative)} --work {quote(study)} "
        f"--connection {quote(connection_file)} --in-place --engine-commit {quote(commit)}",
    ])
    seconds = spec["duration_minutes"] * 60 + 1800  # As freeze_bundle's allocation_seconds.
    missions = _missions(design(spec), study, _concurrency(spec),
                         {"cpus_per_task": 2, "mem_gb": 8, "time_limit": _time_limit(seconds)})
    analysis = "\n".join([
        "set -eu", "umask 077", f"cd {quote(study)}",
        f"export PYTHONPATH={quote(source + '/src')} PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1",
        f"{python} -u -m hpc_forest.webapp.ablation collect plan.json --output results",
        f"{python} -u -m hpc_forest.webapp.ablation report results/runs.json --output results",
    ])
    # The missions start only if the freeze succeeded; the analysis waits for every task.
    stages = [{"name": "freeze", "command": freeze_command, "cpus_per_task": 1, "mem_gb": 4,
               "time_limit": "00:20:00"},
              {**missions, "depends_on": ["freeze"], "condition": "afterok"},
              {"name": "analyse", "command": analysis, "cpus_per_task": 1, "mem_gb": 4,
               "time_limit": "00:20:00", "depends_on": ["missions"], "condition": "afterany"}]
    return {"name": spec["name"], "arch": "x64cpu",
            "spack_packages": profile.get("spack_packages", []), "stages": stages}


PREREGISTRATION = {
    "unit": "one complete application mission: Mother plan, N trees, assembly, final confirmation",
    "outcome": "confirmed speedup = reference mean seconds / selected mean seconds, from the "
               "verified confirmation receipt (reliability.read_campaign)",
    "primary_contrast": "reference arm against each other arm: ratio of geometric means of the "
                        "confirmed speedups over paired blocks (same case, same seed, launched together)",
    "pooling": "mean over cases of the per-case mean log ratio; every case weighs the same",
    "interval": "percentile bootstrap, pairs resampled within each case",
    "test": "two-sided paired sign-flip test on log ratios, exact up to 20 pairs",
    "verdict": "reference better if the interval lies above 1, control better if below 1, "
               "otherwise not decided; a decided difference below minimum_gain is reported as such",
    "amendment": "2026-12-07, after the cancelled pilot v2 and before any v3 result: a verdict also "
                 "needs the paired test below 1 - confidence; with no case holding two pairs there "
                 "is no interval. The pilot had one pair per case: the bootstrap collapsed to the "
                 "point estimate and decided with p = 1.",
    "missing": "an infrastructure failure keeps an absent score (AGENTS.md); primary analysis on "
               "complete pairs; sensitivity analysis scores an absent run as 1.0 (no delivered gain)",
}


def _verify_registry_identity(run: dict, campaign: dict) -> list[str]:
    problems = []
    if campaign.get("seed") != run["seed"]:
        problems.append(f"seed {campaign.get('seed')} != planned {run['seed']}")
    algorithm = run["search"]["algorithm"]
    if not str(campaign.get("search_policy", "")).startswith(algorithm):
        problems.append(f"policy {campaign.get('search_policy')} != planned {algorithm}")
    # Plans frozen before arms could set their models carry no model: nothing to compare.
    if "model" in run and campaign.get("model") != run["model"]:
        problems.append(f"model {campaign.get('model')} != planned {run['model']}")
    if "generator_pool" in run and (campaign.get("generator_pool") or []) != run["generator_pool"]:
        problems.append(f"generator pool {campaign.get('generator_pool')} != planned {run['generator_pool']}")
    return problems


def _tree_shape(registry: Path, epoch: int) -> dict:
    """Trials and depth of each research tree. The three policies first generate a child of
    the root: they can only differ from a tree's second trial, a policy decision.

    Research trees only: G, G-merge and Gm (the Mother's assembly and intermediate
    integrations) are left out. A tree that the Mother branches from a measured program
    starts below the root, so its depth counts from its own first trial.

    Also the time before the first tree trial (Mother) and the budget that the first decision
    on a second trial needed: elapsed time + reserve + estimated trial, from the adaptive
    admission rule. Below that budget, every tree keeps a single trial."""
    connection = sqlite3.connect(Path(registry).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = connection.execute("SELECT role, mission, created FROM trials WHERE epoch=? "
                                  "AND role NOT LIKE 'G%'", (epoch,)).fetchall()
        meta = dict(connection.execute("SELECT key, value FROM metadata WHERE key IN ('started','deadline')"))
        settled = connection.execute("SELECT min(created) FROM events WHERE kind='research_node_settled'").fetchone()[0]
        admissions = connection.execute("SELECT created, payload FROM events WHERE kind='adaptive_admission' "
                                        "ORDER BY created").fetchall()
    finally:
        connection.close()
    trials, depths = {}, {}
    for role, mission, _ in rows:
        trials[role] = trials.get(role, 0) + 1
        depths.setdefault(role, []).append(int(json.loads(mission).get("depth") or 0))
    shape = {"trees": len(trials), "trials_per_tree": sorted(trials.values()),
             "max_depth": max((max(d) - min(d) + 1 for d in depths.values()), default=0),
             "policy_decisions": sum(count - 1 for count in trials.values()),
             "mother_seconds": None, "second_trial_budget_seconds": None}
    started = json.loads(meta["started"]) if "started" in meta else None
    if not rows or type(started) not in (int, float):
        return shape
    shape["mother_seconds"] = min(created for _, _, created in rows) - started
    for created, payload in admissions:
        value = json.loads(payload)
        roles = value.get("pending_roles") or []
        if (settled is not None and created >= settled and len(roles) == 1 and roles[0] in trials
                and type(value.get("reserve_seconds")) in (int, float)
                and type(value.get("next_work_seconds")) in (int, float)):
            shape["second_trial_budget_seconds"] = (created - started + value["reserve_seconds"]
                                                    + value["next_work_seconds"])
            break
    return shape


def _costs(registry: Path, control_model: str | None) -> dict:
    """Tokens of a campaign, by model and by part: research trees or everything else.

    A slot charged to a research trial (role not G*) belongs to the trial's generator, or to
    the control model when the trial names none. Every other slot (Mother, her critique, the
    analysts, the assembly, confirmation) belongs to the control model."""
    connection = sqlite3.connect(Path(registry).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        slots = connection.execute("SELECT id, tokens_used, usage_known FROM slots").fetchall()
        trials = dict(connection.execute("SELECT slot_id, mission FROM trials WHERE role NOT LIKE 'G%'"))
    finally:
        connection.close()
    costs = {"tokens_used": 0, "tree_tokens": 0, "control_tokens": 0, "unknown_usage_calls": 0, "by_model": {}}
    for slot, used, known in slots:
        mission = json.loads(trials[slot]) if slot in trials else None
        model = ((mission or {}).get("generator") or {}).get("model") or control_model or "unknown"
        costs["tokens_used"] += used
        costs["tree_tokens" if mission is not None else "control_tokens"] += used
        costs["unknown_usage_calls"] += known == 0
        costs["by_model"][model] = costs["by_model"].get(model, 0) + used
    return costs


URL = re.compile(r"https?://[^\s\"'<>)\]\\]+")


def _web_usage(root: Path) -> dict:
    """What the hpc_web tool did in one mission, read from the worker's own records.

    bound: the worker bound the tool (worker/web-research-mcp.json). accesses: the store's audit
    rows by action and outcome. requests: model requests that used it. codex_calls: hpc_web
    calls in Codex's events; forbidden: tool events the guard refused, every server alike.
    cited_read: URLs that a model answer cites and that a web read or find returned, a lower
    bound on the ideas that came from the web."""
    worker = root / "worker"
    usage = {"bound": (worker / "web-research-mcp.json").is_file(), "accesses": {}, "errors": 0,
             "requests": 0, "codex_calls": 0, "forbidden": 0, "cited_read": 0, "queries": []}
    read = set()
    store = worker / "web" / "web.sqlite3"
    if store.is_file():
        connection = sqlite3.connect(store.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            rows = connection.execute("SELECT request_id, action, payload FROM accesses ORDER BY time").fetchall()
        finally:
            connection.close()
        requests = set()
        for request, action, payload in rows:
            value = json.loads(payload)
            result = value.get("result") or {}
            usage["accesses"][action] = usage["accesses"].get(action, 0) + 1
            usage["errors"] += result.get("ok") is not True
            requests.add(request)
            if action == "search" and len(usage["queries"]) < 40:
                usage["queries"].append(str((value.get("arguments") or {}).get("query"))[:200])
            if action in ("read", "find") and result.get("ok") is True and result.get("url"):
                read.add(str(result["url"]).rstrip("/"))
        usage["requests"] = len(requests)
    cited = set()
    for response in sorted(worker.glob("*/response.json")):
        value = json.loads(response.read_text(encoding="utf8"))
        calls = (value.get("usage") or {}).get("mcp_tool_calls") or []
        usage["codex_calls"] += sum(call.get("server") == "hpc_web" for call in calls)
        usage["forbidden"] += len((value.get("usage") or {}).get("forbidden_tool_events") or [])
        answer = response.parent / "agent-result.json"
        if answer.is_file():
            cited |= {url.rstrip(".,;/") for url in URL.findall(answer.read_text(encoding="utf8", errors="replace"))}
    usage["cited_read"] = len(cited & {url.rstrip(".,;/") for url in read})
    return usage


def collect(plan_path: Path, output: Path, runs_root: Path | None = None) -> Path:
    plan_path = Path(plan_path).resolve(strict=True)
    plan = json.loads(plan_path.read_text(encoding="utf8"))
    _require(plan.get("schema") == PLAN, "Unknown ablation plan")
    rows = []
    for run in plan["runs"]:
        root = Path(runs_root) / Path(run["root"]).name if runs_root else Path(run["root"])
        row = {key: run[key] for key in ("index", "stage", "case", "arm", "replicate", "seed",
                                          "block", "wave", "mission_id")}
        progress = root / "progress.json"
        if progress.is_file():
            try:
                value = json.loads(progress.read_text(encoding="utf8"))
                row.update(progress_state=value.get("state"), job_id=value.get("job_id"),
                           host=value.get("host"), error=value.get("error"))
            except (OSError, ValueError):
                row["progress_state"] = "unreadable"
        registry = root / "campaign" / "registry.sqlite3"
        if not registry.is_file():
            row.update(status="missing", speedup=None)
            rows.append(row)
            continue
        try:
            campaign = read_campaign(registry)
        except ForestError as exc:
            row.update(status="unreadable", speedup=None, error=str(exc)[:600])
            rows.append(row)
            continue
        problems = _verify_registry_identity(run, campaign)
        try:
            row["web"] = _web_usage(root)
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            row["web"] = {"unreadable": str(exc)[:300]}
        # The manipulation check: an arm without the tool never bound it, an arm with it did.
        if "web_research" in run and row["web"].get("bound", run["web_research"]) != run["web_research"]:
            problems.append(f"web research bound {row['web'].get('bound')} != planned {run['web_research']}")
        if "web_research" in run and not run["web_research"] and (row["web"].get("accesses")
                                                                  or row["web"].get("codex_calls")):
            problems.append("web research used in an arm without it")
        row.update(status="measured" if campaign["confirmed"] and not problems else
                   "protocol_mismatch" if problems else "unconfirmed",
                   speedup=campaign["speedup"] if campaign["confirmed"] and not problems else None,
                   improved=campaign["improved"], research=campaign["research"],
                   elapsed_seconds=campaign["elapsed_seconds"],
                   budget_used_fraction=campaign["budget_used_fraction"],
                   baseline_seconds=campaign["baseline_seconds"],
                   selected_seconds=campaign["selected_seconds"],
                   search_policy=campaign["search_policy"], identity_problems=problems)
        try:
            row["shape"] = _tree_shape(registry, campaign["epoch"])
        except (sqlite3.Error, ValueError, TypeError):
            row["shape"] = None
        try:
            row["costs"] = _costs(registry, campaign.get("model"))
        except (sqlite3.Error, ValueError, TypeError):
            row["costs"] = None
        rows.append(row)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    atomic_json(output / "runs.json", {"schema": RUNS, "plan_sha256": file_digest(plan_path),
                                      "engine": plan.get("engine"), "engine_digest": plan.get("engine_digest"),
                                      "spec": plan["spec"], "runs": rows})
    return output / "runs.json"


# Statistics. Logs of speedups: a ratio of geometric means is exp(mean log difference).

def _geomean(values: list[float]) -> float | None:
    return math.exp(statistics.fmean(math.log(v) for v in values)) if values else None


def _percentile(sorted_values: list[float], q: float) -> float:
    position = q * (len(sorted_values) - 1)
    low, high = math.floor(position), math.ceil(position)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (position - low)


def _bootstrap(groups: list[list[float]], statistic, settings: dict, salt: str):
    """Percentile interval; every group is resampled with replacement within itself.

    A group of one pair resamples to itself: without a group of two pairs the interval
    would collapse to the point estimate, so there is none."""
    if any(not g for g in groups) or max((len(g) for g in groups), default=0) < 2:
        return None
    rng = random.Random(f"{settings['bootstrap_seed']}:{salt}")
    draws = sorted(statistic([[rng.choice(g) for _ in g] for g in groups])
                   for _ in range(settings["bootstrap_resamples"]))
    alpha = (1 - settings["confidence"]) / 2
    return [_percentile(draws, alpha), _percentile(draws, 1 - alpha)]


def _pooled(groups: list[list[float]]) -> float:
    return statistics.fmean(statistics.fmean(g) for g in groups)


def _sign_flip(groups: list[list[float]], settings: dict, salt: str) -> dict:
    """Two-sided paired randomization test of the pooled mean log ratio against zero."""
    observed = abs(_pooled(groups))
    flat = [(index, value) for index, group in enumerate(groups) for value in group]
    tolerance = 1e-12

    def flipped(signs):
        out = [[] for _ in groups]
        for (index, value), sign in zip(flat, signs, strict=True):
            out[index].append(sign * value)
        return abs(_pooled(out)) >= observed - tolerance

    if len(flat) <= EXACT_LIMIT:
        total = 2 ** len(flat)
        extreme = sum(flipped(signs) for signs in itertools.product((1, -1), repeat=len(flat)))
        return {"p_value": extreme / total, "method": "exact", "assignments": total}
    rng = random.Random(f"{settings['bootstrap_seed']}:{salt}:flip")
    draws = settings["bootstrap_resamples"]
    extreme = sum(flipped([rng.choice((1, -1)) for _ in flat]) for _ in range(draws))
    return {"p_value": (extreme + 1) / (draws + 1), "method": "monte-carlo", "assignments": draws}


def _verdict(interval, test, settings: dict) -> str:
    """Decided only when the interval excludes 1 and the paired test rejects at the same level."""
    if interval is None or test is None or test["p_value"] >= 1 - settings["confidence"]:
        return "not_decided"
    minimum_gain = settings["minimum_gain"]
    low, high = interval
    if low > 1:
        return "reference_better" if low >= 1 + minimum_gain else "reference_better_below_minimum_gain"
    if high < 1:
        return "control_better" if high <= 1 / (1 + minimum_gain) else "control_better_below_minimum_gain"
    return "not_decided"


def _value(run: dict, intention_to_treat: bool) -> float | None:
    if run["status"] == "measured":
        return run["speedup"]
    return 1.0 if intention_to_treat else None


def _contrast(runs, spec, cases, reference, control, intention_to_treat) -> dict:
    settings = spec["analysis"]
    by_key = {(r["case"], r["arm"], r["replicate"]): _value(r, intention_to_treat) for r in runs}
    per_case, groups = [], []
    for case in cases:
        logs = []
        for replicate in range(1, len(spec["seeds"]) + 1):
            a, b = by_key.get((case, reference, replicate)), by_key.get((case, control, replicate))
            if a is not None and b is not None:
                logs.append(math.log(a) - math.log(b))
        interval = _bootstrap([logs], _pooled, settings, f"{case}:{reference}:{control}:{intention_to_treat}")
        per_case.append({"case": case, "pairs": len(logs),
                         "ratio": math.exp(statistics.fmean(logs)) if logs else None,
                         "interval": [math.exp(v) for v in interval] if interval else None,
                         "reference_wins": sum(v > 0 for v in logs), "control_wins": sum(v < 0 for v in logs)})
        if logs:
            groups.append(logs)
    pooled = {"pairs": sum(len(g) for g in groups), "cases": len(groups), "ratio": None,
              "interval": None, "test": None}
    if groups:
        interval = _bootstrap(groups, _pooled, settings, f"pooled:{reference}:{control}:{intention_to_treat}")
        pooled.update(ratio=math.exp(_pooled(groups)),
                      interval=[math.exp(v) for v in interval] if interval else None,
                      test=_sign_flip(groups, settings, f"{reference}:{control}:{intention_to_treat}"))
    pooled["verdict"] = _verdict(pooled["interval"], pooled["test"], settings)
    return {"reference": reference, "control": control, "per_case": per_case, "pooled": pooled}


def _wilson(successes: int, total: int, confidence: float):
    if not total:
        return None
    z = statistics.NormalDist().inv_cdf(1 - (1 - confidence) / 2)
    p = successes / total
    centre = (p + z * z / (2 * total)) / (1 + z * z / total)
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return [max(0.0, centre - half), min(1.0, centre + half)]


def analyse(document: dict) -> dict:
    _require(document.get("schema") == RUNS, "Unknown ablation runs file")
    spec, runs = document["spec"], document["runs"]
    settings = spec["analysis"]
    cases = [case["name"] for case in spec["cases"]]
    arms = [arm["name"] for arm in spec["arms"]]
    reference = spec["reference_arm"]
    cells = []
    for case in cases:
        for arm in arms:
            group = [r for r in runs if r["case"] == case and r["arm"] == arm]
            values = [r["speedup"] for r in group if r["status"] == "measured"]
            logs = [math.log(v) for v in values]
            interval = _bootstrap([logs], _pooled, settings, f"cell:{case}:{arm}") if len(logs) >= 2 else None
            improved = sum(v >= 1 + settings["minimum_gain"] for v in values)
            trials = [r["research"]["trials"] for r in group if r.get("research")]
            shapes = [r["shape"] for r in group if (r.get("shape") or {}).get("trees")]
            elapsed = [r["elapsed_seconds"] for r in group if r.get("elapsed_seconds") is not None]
            costs = [r["costs"] for r in group if r.get("costs")]
            webs = [r["web"] for r in group if "bound" in (r.get("web") or {})]
            cells.append({"case": case, "arm": arm, "planned": len(group), "measured": len(values),
                          "geometric_mean": _geomean(values),
                          "interval": [math.exp(v) for v in interval] if interval else None,
                          "median": statistics.median(values) if values else None,
                          "minimum": min(values) if values else None, "maximum": max(values) if values else None,
                          "improved": improved,
                          "improved_interval": _wilson(improved, len(group), settings["confidence"]),
                          "median_trials": statistics.median(trials) if trials else None,
                          "median_elapsed_seconds": statistics.median(elapsed) if elapsed else None,
                          "searched": len(shapes),
                          "median_trees": statistics.median(x["trees"] for x in shapes) if shapes else None,
                          "median_trials_per_tree": statistics.median(
                              sum(x["trials_per_tree"]) / x["trees"] for x in shapes) if shapes else None,
                          "median_max_depth": statistics.median(x["max_depth"] for x in shapes) if shapes else None,
                          "policy_decisions": sum(x["policy_decisions"] for x in shapes),
                          "median_tokens": statistics.median(c["tokens_used"] for c in costs) if costs else None,
                          "median_control_tokens": statistics.median(
                              c["control_tokens"] for c in costs) if costs else None,
                          "median_tree_tokens": statistics.median(c["tree_tokens"] for c in costs) if costs else None,
                          "web_read": len(webs),
                          "web_used": sum(bool(w["accesses"]) for w in webs),
                          "median_web_accesses": statistics.median(
                              sum(w["accesses"].values()) for w in webs) if webs else None,
                          "web_searches": sum(w["accesses"].get("search", 0) for w in webs),
                          "web_reads": sum(w["accesses"].get("read", 0) + w["accesses"].get("find", 0) for w in webs),
                          "web_errors": sum(w["errors"] for w in webs),
                          "web_cited_read": sum(w["cited_read"] for w in webs),
                          "forbidden_tool_events": sum(w["forbidden"] for w in webs),
                          "median_mother_seconds": statistics.median(
                              x["mother_seconds"] for x in shapes if type(x.get("mother_seconds")) in (int, float))
                          if any(type(x.get("mother_seconds")) in (int, float) for x in shapes) else None})
    shapes = [r["shape"] for r in runs if (r.get("shape") or {}).get("trees")]
    timing = {}
    for key in ("mother_seconds", "second_trial_budget_seconds"):
        values = sorted(x[key] for x in shapes if type(x.get(key)) in (int, float))
        timing[key] = [values[0], statistics.median(values), values[-1], len(values)] if values else None
    contrasts = {mode: [_contrast(runs, spec, cases, reference, control, mode == "absent_as_no_gain")
                        for control in arms if control != reference]
                 for mode in ("complete_pairs", "absent_as_no_gain")}
    statuses = {}
    for run in runs:
        statuses[run["status"]] = statuses.get(run["status"], 0) + 1
    models = {arm["name"]: arm_models(spec, arm) for arm in spec["arms"]} if "model" in spec else {}
    return {"schema": ANALYSIS, "study": spec["name"], "engine": document.get("engine"),
            "arm_models": models, "arm_web": {arm["name"]: web_research_of(arm) for arm in spec["arms"]},
            "confidence": settings["confidence"], "minimum_gain": settings["minimum_gain"],
            "engine_digest": document.get("engine_digest"), "planned_runs": len(runs),
            "statuses": statuses, "cells": cells, "contrasts": contrasts,
            "searched_runs": sum(c["searched"] for c in cells),
            "budget_seconds": spec["duration_minutes"] * 60 if "duration_minutes" in spec else None,
            "timing": timing,
            "policy_decisions": sum(c["policy_decisions"] for c in cells),
            "failures": [{k: r.get(k) for k in ("stage", "status", "progress_state", "error", "identity_problems")}
                         for r in runs if r["status"] != "measured"],
            "preregistration": PREREGISTRATION}


# French report.

def _x(value, digits=2):
    return "—" if value is None else f"{value:.{digits}f}".replace(".", ",") + "×"


def _minutes(seconds):
    return _number(round(seconds / 60, 1)) + " min"


def _millions(value):
    return "—" if value is None else f"{value / 1e6:.2f}".replace(".", ",") + " M"


def _number(value):
    return "—" if value is None else f"{value:g}".replace(".", ",")


def _ci(interval):
    return "—" if not interval else f"[{_x(interval[0])} ; {_x(interval[1])}]"


def _pct(interval):
    return "—" if not interval else f"[{round(100 * interval[0])} ; {round(100 * interval[1])} %]"


VERDICTS = {
    "reference_better": "la référence fait mieux",
    "reference_better_below_minimum_gain": "la référence fait mieux, d'un écart inférieur au gain minimal",
    "control_better": "le témoin fait mieux",
    "control_better_below_minimum_gain": "le témoin fait mieux, d'un écart inférieur au gain minimal",
    "not_decided": "non tranché",
}
STATUS = {"measured": "mesurée", "unconfirmed": "sans reçu de confirmation", "missing": "registre absent",
          "unreadable": "registre illisible", "protocol_mismatch": "graine ou politique différente du plan"}


def render(analysis: dict) -> str:
    level = round(100 * analysis["confidence"])
    mixes = len({json.dumps(m, sort_keys=True) for m in (analysis.get("arm_models") or {}).values()}) > 1
    web = len(set((analysis.get("arm_web") or {}).values())) > 1
    lines = [f"# Étude {analysis['study']} : recherche web des modèles" if web
             else f"# Étude {analysis['study']} : modèles de Mother et des arbres" if mixes
             else f"# Ablation {analysis['study']} : AB-MCTS face aux témoins", ""]
    engine = analysis.get("engine") or {}
    lines += [f"Moteur : commit `{engine.get('commit') or 'inconnu'}`"
              + ("" if engine.get("clean") else " (copie non propre ou inconnue)")
              + f", empreinte `{(analysis.get('engine_digest') or '')[:16]}`.",
              f"Recherches prévues : {analysis['planned_runs']}. "
              + ", ".join(f"{STATUS.get(k, k)} : {v}" for k, v in sorted(analysis["statuses"].items())) + ".",
              ""]
    models = analysis.get("arm_models") or {}
    if len({json.dumps(m, sort_keys=True) for m in models.values()}) > 1:
        lines += ["## Modèles des bras", "", "| Bras | Mother, critique, analystes, assemblage | Arbres |",
                  "|---|---|---|"]
        for name, value in models.items():
            trees = ", ".join(f"{p['model']} ({p['reasoning_effort']})" for p in value["generator_pool"]) or (
                f"{value['model']} ({value['reasoning_effort']})")
            lines.append(f"| {name} | {value['model']} ({value['reasoning_effort']}) | {trees} |")
        lines.append("")
    lines += ["## Verdict", ""]
    if analysis.get("searched_runs") and not analysis.get("policy_decisions"):
        lines += ["- Attention : aucun arbre n'a reçu de deuxième essai. Les trois politiques ont fait "
                  "la même chose. Cette comparaison mesure seulement le bruit.", ""]
    for contrast in analysis["contrasts"]["complete_pairs"]:
        pooled = contrast["pooled"]
        test = pooled["test"] or {}
        lines.append(f"- {contrast['reference']} contre {contrast['control']} : rapport des moyennes "
                     f"géométriques {_x(pooled['ratio'])}, IC {level} % {_ci(pooled['interval'])}, "
                     f"{pooled['pairs']} paires sur {pooled['cases']} tâches, p = "
                     + ("—" if not test else f"{test['p_value']:.3f}".replace(".", ","))
                     + f". Verdict : {VERDICTS[pooled['verdict']]}.")
    lines += ["", "Un rapport supérieur à 1 signifie que la référence livre un programme plus rapide "
              "que le témoin, à budget égal.", ""]
    lines += ["## Accélérations confirmées par tâche et par politique", "",
              f"| Tâche | Politique | Mesurées / prévues | Moyenne géométrique | IC {level} % | Min | Max "
              "| Gains au seuil | Essais (médiane) |", "|---|---|---:|---:|---|---:|---:|---:|---:|"]
    for cell in analysis["cells"]:
        lines.append(f"| {cell['case']} | {cell['arm']} | {cell['measured']} / {cell['planned']} "
                     f"| {_x(cell['geometric_mean'])} | {_ci(cell['interval'])} | {_x(cell['minimum'])} "
                     f"| {_x(cell['maximum'])} | {cell['improved']} / {cell['planned']} {_pct(cell['improved_interval'])} "
                     f"| {_number(cell['median_trials'])} |")
    if analysis.get("searched_runs"):
        lines += ["", "## Les politiques ont-elles agi ?", "",
                  "| Tâche | Politique | Recherches lues | Arbres (médiane) | Essais par arbre (médiane) "
                  "| Profondeur max (médiane) | Décisions de politique |", "|---|---|---:|---:|---:|---:|---:|"]
        for cell in analysis["cells"]:
            lines.append(f"| {cell['case']} | {cell['arm']} | {cell['searched']} | {_number(cell['median_trees'])} "
                         f"| {_number(None if cell['median_trials_per_tree'] is None else round(cell['median_trials_per_tree'], 1))} "
                         f"| {_number(cell['median_max_depth'])} | {cell['policy_decisions']} |")
        lines += ["", "Une décision de politique est un essai après le premier d'un arbre. Avant, les trois "
                  "politiques génèrent un enfant de la racine. L'échantillonnage répété reste à la profondeur 1."]
        timing, budget = analysis.get("timing") or {}, analysis.get("budget_seconds")
        mother, second = timing.get("mother_seconds"), timing.get("second_trial_budget_seconds")
        if mother:
            lines += ["", f"Avant le premier essai d'arbre, la Mère a pris {_minutes(mother[1])} en médiane "
                      f"(de {_minutes(mother[0])} à {_minutes(mother[2])}, {mother[3]} missions)"
                      + (f", pour un budget de {_minutes(budget)}" if budget else "") + "."]
        if second:
            lines += ["", f"Budget minimal pour un deuxième essai dans un arbre, selon la règle d'admission "
                      f"(temps écoulé, réserve d'assemblage et de confirmation, essai estimé) : "
                      f"{_minutes(second[1])} en médiane (de {_minutes(second[0])} à {_minutes(second[2])}, "
                      f"{second[3]} missions). En dessous, chaque idée reçoit un seul essai et les politiques "
                      "ne décident rien."]
    if any(analysis.get("arm_web", {}).values()) and any(cell.get("web_read") for cell in analysis["cells"]):
        lines += ["", "## Usage de la recherche web", "",
                  "| Tâche | Bras | Outil lié | Missions qui l'utilisent | Accès (médiane) | Recherches "
                  "| Lectures | Erreurs | URL lues puis citées | Événements d'outil refusés |",
                  "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
        for cell in analysis["cells"]:
            lines.append(f"| {cell['case']} | {cell['arm']} | {'oui' if analysis['arm_web'].get(cell['arm']) else 'non'} "
                         f"| {cell['web_used']} / {cell['web_read']} | {_number(cell['median_web_accesses'])} "
                         f"| {cell['web_searches']} | {cell['web_reads']} | {cell['web_errors']} "
                         f"| {cell['web_cited_read']} | {cell['forbidden_tool_events']} |")
        lines += ["", "Lu dans le journal d'accès hpc_web de chaque mission et dans les réponses des modèles. "
                  "Une URL lue puis citée est une borne basse des idées venues du web."]
    if any(cell.get("median_tokens") is not None for cell in analysis["cells"]):
        lines += ["", "## Coût en tokens et temps de la Mère", "",
                  "| Tâche | Bras | Tokens (médiane) | Mother et contrôle | Arbres | Mère avant le 1er essai |",
                  "|---|---|---:|---:|---:|---:|"]
        for cell in analysis["cells"]:
            lines.append(f"| {cell['case']} | {cell['arm']} | {_millions(cell.get('median_tokens'))} "
                         f"| {_millions(cell.get('median_control_tokens'))} | {_millions(cell.get('median_tree_tokens'))} "
                         f"| {'—' if cell.get('median_mother_seconds') is None else _minutes(cell['median_mother_seconds'])} |")
        lines += ["", "Tokens comptés par le registre de chaque mission : les essais d'arbre au modèle qui "
                  "les a générés, tout le reste au modèle principal. En millions."]
    for mode, title in (("complete_pairs", "Comparaisons appariées, paires complètes"),
                        ("absent_as_no_gain", "Sensibilité : recherche absente comptée sans gain (1,00×)")):
        lines += ["", f"## {title}", "",
                  f"| Comparaison | Tâche | Paires | Rapport | IC {level} % | Victoires référence / témoin |",
                  "|---|---|---:|---:|---|---|"]
        for contrast in analysis["contrasts"][mode]:
            name = f"{contrast['reference']} / {contrast['control']}"
            for row in contrast["per_case"]:
                lines.append(f"| {name} | {row['case']} | {row['pairs']} | {_x(row['ratio'])} "
                             f"| {_ci(row['interval'])} | {row['reference_wins']} / {row['control_wins']} |")
            pooled = contrast["pooled"]
            lines.append(f"| {name} | **toutes** | {pooled['pairs']} | {_x(pooled['ratio'])} "
                         f"| {_ci(pooled['interval'])} | {VERDICTS[pooled['verdict']]} |")
    if analysis["failures"]:
        lines += ["", "## Recherches sans mesure confirmée", ""]
        for failure in analysis["failures"]:
            detail = failure.get("error") or ", ".join(failure.get("identity_problems") or []) or ""
            lines.append(f"- {failure['stage']} : {STATUS.get(failure['status'], failure['status'])}"
                         + (f", état {failure['progress_state']}" if failure.get("progress_state") else "")
                         + (f". {detail[:300]}" if detail else "") + ".")
    lines += ["", "## Lecture", "",
              "- Chaque recherche est une mission ordinaire de l'application : plan Mother, N arbres, "
              "assemblage et confirmation finale. "
              + ("Seul l'outil de recherche web de Mother et des générateurs change." if web else
                 "Seule la politique qui fait pousser chaque arbre change."),
              "- Les bras d'un bloc partagent la tâche, la graine TreeQuest et la vague de "
              "lancement. La variation entre répétitions vient surtout du modèle.",
              "- Les intervalles bootstrap à percentiles sont étroits à tort avec cinq paires par tâche. "
              "Le test de signes apparié exact ne suppose aucune loi. Un verdict exige les deux : "
              f"l'intervalle exclut 1 et p < {_number(round(1 - analysis['confidence'], 6))}. "
              "Une tâche à une seule paire n'apporte aucune variation au bootstrap.",
              "- Une panne d'infrastructure garde un score absent. Le tableau de sensibilité la compte "
              "comme une recherche sans gain.",
              "- Le résultat vaut pour ces tâches, ce modèle, cet effort et cette durée. Il ne dit rien "
              "d'un budget plus long ni d'un mélange de modèles.", ""]
    if web:
        lines.insert(-1, "- Le web répond différemment d'un jour à l'autre : les deux bras d'un bloc tournent "
                         "ensemble, donc sous le même état du web et de la passerelle.")
    return "\n".join(lines)


def report(runs_path: Path, output: Path) -> Path:
    document = json.loads(Path(runs_path).read_text(encoding="utf8"))
    analysis = analyse(document)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    atomic_json(output / "analysis.json", analysis)
    (output / "RESULTATS.md").write_text(render(analysis), encoding="utf8")
    return output / "RESULTATS.md"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m hpc_forest.webapp.ablation",
                                     description="Ablation of the in-tree search policy")
    sub = parser.add_subparsers(dest="command", required=True)
    frozen = sub.add_parser("freeze", help="Freeze every mission and write the pipeline; submits nothing")
    frozen.add_argument("spec", type=Path)
    frozen.add_argument("--work", type=Path, required=True)
    frozen.add_argument("--connection", type=Path, required=True,
                        help="JSON with base_dir, codex_home and profiles.cpu (paths only, no secret)")
    frozen.add_argument("--in-place", action="store_true",
                        help="On ROMEO: --work is the study directory; write runs/<stage>.sh")
    frozen.add_argument("--engine-commit", help="Commit of the downloaded engine sources")
    remote = sub.add_parser("remote-pipeline", help="One pipeline: fetch the commit, freeze on ROMEO, run, analyse")
    remote.add_argument("spec", type=Path)
    remote.add_argument("--connection", type=Path, required=True)
    remote.add_argument("--commit", required=True)
    remote.add_argument("--output", type=Path, required=True)
    gathered = sub.add_parser("collect", help="Read every campaign registry of a plan")
    gathered.add_argument("plan", type=Path)
    gathered.add_argument("--output", type=Path, required=True)
    gathered.add_argument("--runs-root", type=Path, help="Local folder holding forest-app-<id> copies")
    summary = sub.add_parser("report", help="Comparisons with intervals, in French")
    summary.add_argument("runs", type=Path)
    summary.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            connection = json.loads(args.connection.read_text(encoding="utf8"))
            result = freeze(args.spec, args.work, connection, in_place=args.in_place,
                            engine_commit=args.engine_commit)
        elif args.command == "remote-pipeline":
            connection = json.loads(args.connection.read_text(encoding="utf8"))
            atomic_json(args.output, remote_pipeline(args.spec, connection, args.commit))
            result = args.output
        elif args.command == "collect":
            result = collect(args.plan, args.output, args.runs_root)
        else:
            result = report(args.runs, args.output)
    except (ForestError, OSError, ValueError) as exc:
        print(f"ablation: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"output": str(result)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
