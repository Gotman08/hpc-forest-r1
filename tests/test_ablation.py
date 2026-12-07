"""Policy ablation: balanced design, frozen missions, registry reading and paired statistics."""
import copy
import json
import math
import os
import shlex
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import pytest
from test_mother_forest import AMPLE_SECONDS

from hpc_forest.controller import Controller, create_workspace
from hpc_forest.core import ForestError
from hpc_forest.webapp import ablation
from hpc_forest.webapp.store import Store

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "ablation" / "spec.json"
CONNECTION = {"base_dir": "/scratch/test", "codex_home": "/home/test/.codex",
              "profiles": {"cpu": {"python": "/runtime/python", "codex": "/runtime/codex",
                                   "architecture": "x86_64", "spack_packages": ["/gcc-hash"]}}}


def small_spec(tmp_path, seeds=(23, 1009), cases=("matmul",)):
    """The shipped study, reduced to fit a unit test; its case folders stay the shipped ones."""
    spec = json.loads(EXAMPLE.read_text(encoding="utf8"))
    spec.update(name="ablation-test", seeds=list(seeds),
                cases=[{**c, "folder": str(EXAMPLE.parent / c["folder"])} for c in spec["cases"]
                       if c["name"] in cases])
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    return path


def test_shipped_specification_is_a_complete_balanced_design():
    spec = ablation.load_spec(EXAMPLE)
    runs = ablation.design(spec)
    assert len(runs) == len(spec["cases"]) * len(spec["arms"]) * len(spec["seeds"]) == 45
    assert len({run["stage"] for run in runs}) == len(runs)
    blocks = defaultdict(list)
    for run in runs:
        blocks[run["block"]].append(run)
    for block in blocks.values():
        # One block: every arm, one case, one replicate, one seed, one wave.
        assert sorted(r["arm"] for r in block) == sorted(a["name"] for a in spec["arms"])
        assert len({(r["case"], r["replicate"], r["seed"], r["wave"]) for r in block}) == 1
    assert {run["seed"] for run in runs} == set(spec["seeds"])
    first = [blocks[b][0]["case"] for b in sorted(blocks) if blocks[b][0]["replicate"] == 1]
    second = [blocks[b][0]["case"] for b in sorted(blocks) if blocks[b][0]["replicate"] == 2]
    assert first[1:] + first[:1] == second  # The case order rotates between replicates.
    waves = defaultdict(set)
    for run in runs:
        waves[run["wave"]].add(run["block"])
    assert all(len(b) <= spec["blocks_per_wave"] for b in waves.values())


@pytest.mark.parametrize("change,message", [
    ({"seeds": [23]}, "two distinct seeds"),
    ({"seeds": [23, 23]}, "two distinct seeds"),
    ({"reference_arm": "standard-mcts"}, "reference arm"),
    ({"arms": [{"name": "a", "search": {"algorithm": "repeated-sampling"}},
               {"name": "b", "search": {"algorithm": "repeated-sampling"}}]}, "same search policy"),
    ({"blocks_per_wave": 0}, "blocks_per_wave"),
])
def test_specification_errors_are_refused(tmp_path, change, message):
    spec = {**json.loads(EXAMPLE.read_text(encoding="utf8")), **change}
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ForestError, match=message):
        ablation.load_spec(path)


def test_unknown_policy_is_refused_by_the_policy_validator(tmp_path):
    spec = json.loads(EXAMPLE.read_text(encoding="utf8"))
    spec["arms"][1]["search"] = {"algorithm": "uct-renamed"}
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ForestError, match="search.algorithm"):
        ablation.load_spec(path)


def test_freeze_differs_only_by_policy_and_seed_and_submits_nothing(tmp_path):
    work = tmp_path / "work"
    plan_path = ablation.freeze(small_spec(tmp_path), work, copy.deepcopy(CONNECTION))
    plan = json.loads(plan_path.read_text(encoding="utf8"))
    runs = plan["runs"]
    assert len(runs) == 3 * 2
    # No mission record exists, so a running application would submit none of them.
    assert Store(work / "application").list("mission") == []
    assert plan["remote_dir"] == "/scratch/test/ablation-test"
    for run in runs:
        assert run["root"] == plan["remote_dir"] + "/forest-app-" + run["mission_id"]
        assert (work / run["bundle"]).is_file()
        assert run["bundle_sha256"] in run["arguments"]["command"]
        assert run["remote_bundle"] in run["arguments"]["command"]
        assert run["search"]["algorithm"] == {"ab-mcts-a": "ab-mcts-a", "repeated-sampling": "repeated-sampling",
                                              "sequential-refinement": "sequential-refinement"}[run["arm"]]
        assert run["arguments"]["time_limit"] == "01:00:00" and run["allocation_seconds"] == 3600
    pipeline = json.loads((work / "pipeline.json").read_text(encoding="utf8"))
    missions, analyse = pipeline["stages"]
    # One array task per run, in design order; the analysis waits for every task.
    assert missions["name"] == "missions" and missions["array"] == f"0-{len(runs) - 1}%{len(runs)}"
    assert "depends_on" not in missions and missions["time_limit"] == "01:00:00"
    for run in runs:
        assert (work / "upload" / "runs" / (run["stage"] + ".sh")).read_text(
            encoding="utf8") == run["arguments"]["command"] + "\n"
    assert (analyse["depends_on"], analyse["condition"]) == (["missions"], "afterany")
    assert "hpc_forest.webapp.ablation collect plan.json" in analyse["command"]
    assert pipeline["spack_packages"] == ["/gcc-hash"]
    transfers = json.loads((work / "transfers.json").read_text(encoding="utf8"))
    assert {t["remote_path"] for t in transfers} == {r["remote_bundle"] for r in runs} | {
        plan["remote_dir"] + "/runs/" + r["stage"] + ".sh" for r in runs} | {plan["remote_dir"] + "/plan.json"}


def run_doc(values, spec=None):
    """values: {(case, arm, replicate): speedup or None (absent)}."""
    spec = spec or {"name": "synthetic", "seeds": [1, 2, 3, 4], "reference_arm": "ref",
                    "arms": [{"name": "ref"}, {"name": "ctl"}],
                    "cases": [{"name": "a"}, {"name": "b"}],
                    "analysis": {"minimum_gain": 0.03, "confidence": 0.95,
                                 "bootstrap_resamples": 2000, "bootstrap_seed": 7}}
    runs = [{"stage": f"{c}-{a}-r{r}", "case": c, "arm": a, "replicate": r,
             "status": "measured" if v is not None else "missing", "speedup": v,
             "research": {"trials": 10}, "elapsed_seconds": 600.0}
            for (c, a, r), v in values.items()]
    return {"schema": ablation.RUNS, "spec": spec, "runs": runs}


def test_paired_ratio_interval_and_exact_sign_flip():
    values = {}
    for case in ("a", "b"):
        for replicate in range(1, 5):
            control = 1.5 + 0.1 * replicate
            values[case, "ctl", replicate] = control
            values[case, "ref", replicate] = 2 * control
    analysis = ablation.analyse(run_doc(values))
    pooled = analysis["contrasts"]["complete_pairs"][0]["pooled"]
    assert math.isclose(pooled["ratio"], 2.0)
    assert all(math.isclose(v, 2.0) for v in pooled["interval"])
    # Eight identical positive log ratios: only all-plus and all-minus are as extreme.
    assert pooled["test"]["method"] == "exact" and math.isclose(pooled["test"]["p_value"], 2 / 2 ** 8)
    assert pooled["verdict"] == "reference_better"
    cell = next(c for c in analysis["cells"] if c["case"] == "a" and c["arm"] == "ref")
    assert math.isclose(cell["geometric_mean"], math.exp(sum(math.log(2 * (1.5 + 0.1 * r))
                                                             for r in range(1, 5)) / 4))
    assert cell["improved"] == 4 and cell["measured"] == cell["planned"] == 4


def test_absent_runs_leave_pairs_out_then_count_as_no_gain():
    values = {(c, a, r): 1.2 for c in ("a", "b") for a in ("ref", "ctl") for r in range(1, 5)}
    values["a", "ctl", 1] = None  # An infrastructure failure: the score stays absent.
    values["a", "ref", 1] = 3.0
    analysis = ablation.analyse(run_doc(values))
    complete = analysis["contrasts"]["complete_pairs"][0]
    sensitivity = analysis["contrasts"]["absent_as_no_gain"][0]
    assert complete["pooled"]["pairs"] == 7 and sensitivity["pooled"]["pairs"] == 8
    assert math.isclose(complete["per_case"][0]["ratio"], 1.0)
    assert math.isclose(sensitivity["per_case"][0]["ratio"], math.exp(math.log(3.0) / 4))
    assert analysis["statuses"] == {"measured": 15, "missing": 1}
    assert [f["stage"] for f in analysis["failures"]] == ["a-ctl-r1"]
    assert complete["pooled"]["verdict"] == "not_decided"


def test_no_difference_is_not_decided_and_report_is_french():
    values = {}
    for case in ("a", "b"):
        for replicate in range(1, 5):
            values[case, "ref", replicate] = 2.0 + (0.3 if replicate % 2 else -0.3)
            values[case, "ctl", replicate] = 2.0 + (-0.3 if replicate % 2 else 0.3)
    analysis = ablation.analyse(run_doc(values))
    pooled = analysis["contrasts"]["complete_pairs"][0]["pooled"]
    assert pooled["verdict"] == "not_decided" and pooled["test"]["p_value"] > 0.5
    text = ablation.render(analysis)
    assert "## Verdict" in text and "non tranché" in text and "IC 95 %" in text
    assert "| a | ref | 4 / 4 |" in text


def test_one_pair_per_case_gives_no_interval_and_no_verdict():
    """Pilot v2 (2026-12-07): one pair per case collapsed the bootstrap, which decided with p = 1."""
    values = {("a", "ref", 1): 3.88, ("a", "ctl", 1): 3.66, ("b", "ref", 1): 150.0, ("b", "ctl", 1): 283.7}
    analysis = ablation.analyse(run_doc(values))
    pooled = analysis["contrasts"]["complete_pairs"][0]["pooled"]
    assert pooled["pairs"] == 2 and pooled["interval"] is None
    assert pooled["test"]["p_value"] == 1.0 and pooled["verdict"] == "not_decided"
    text = ablation.render(analysis)
    assert "p < 0,05" in text and "| a | ref | 1 / 1 |" in text and text.count("| 10 |") == 4


def test_report_says_when_no_tree_got_a_second_trial():
    values = {(c, a, r): 2.0 for c in ("a", "b") for a in ("ref", "ctl") for r in range(1, 5)}
    document = run_doc(values)
    for index, run in enumerate(document["runs"]):
        run["shape"] = {"trees": 3, "trials_per_tree": [1, 1, 1], "max_depth": 1, "policy_decisions": 0,
                        "mother_seconds": 900.0 + 10 * index, "second_trial_budget_seconds": 2100.0}
    document["spec"]["duration_minutes"] = 20
    text = ablation.render(ablation.analyse(document))
    assert "aucun arbre n'a reçu de deuxième essai" in text
    assert "| a | ref | 4 | 3 | 1 | 1 | 0 |" in text
    # 16 runs: Mother from 900 s to 1,050 s, median 975 s.
    assert "la Mère a pris 16,2 min en médiane (de 15 min à 17,5 min, 16 missions), pour un budget de 20 min" in text
    assert "deuxième essai dans un arbre" in text and "35 min en médiane (de 35 min à 35 min, 16 missions)" in text
    for run in document["runs"]:
        if run["arm"] == "ref":
            run["shape"] = {"trees": 2, "trials_per_tree": [2, 5], "max_depth": 4, "policy_decisions": 5}
    analysis = ablation.analyse(document)
    text = ablation.render(analysis)
    assert analysis["policy_decisions"] == 40 and "aucun arbre" not in text
    assert "| a | ref | 4 | 2 | 3,5 | 4 | 20 |" in text


def test_an_interval_above_one_needs_a_significant_test():
    values = {}
    for replicate, (ref, ctl) in enumerate(((2.0, 1.0), (2.4, 1.1), (3.0, 1.2)), start=1):
        values["a", "ref", replicate], values["a", "ctl", replicate] = ref, ctl
    pooled = ablation.analyse(run_doc(values))["contrasts"]["complete_pairs"][0]["pooled"]
    # Three positive log ratios: the interval lies above 1, but the exact test gives 2 / 8.
    assert pooled["interval"][0] > 1 and math.isclose(pooled["test"]["p_value"], 0.25)
    assert pooled["verdict"] == "not_decided"


def test_collect_reads_a_confirmed_campaign_and_checks_its_identity(config, tmp_path, need_compiler):
    # A real recipe campaign: build, tests, search and confirmation, no model call.
    config["target_id"] = str(tmp_path)
    config["budget"]["wall_seconds"] = AMPLE_SECONDS
    config["search"] = {"algorithm": "repeated-sampling"}
    config["seed"] = 1009
    root = tmp_path / "runs" / "forest-app-m1"
    root.mkdir(parents=True)
    with Controller(create_workspace(root / "campaign", config)) as controller:
        controller.run()
        assert controller.confirm()
    (root / "progress.json").write_text(json.dumps({"state": "completed", "job_id": "1"}), encoding="utf8")
    run = {"index": 0, "stage": "matmul-rs-r1", "case": "matmul", "arm": "rs", "replicate": 1,
           "seed": 1009, "block": 0, "wave": 0, "mission_id": "m1", "root": "/remote/forest-app-m1",
           "search": {"algorithm": "repeated-sampling"}}
    wrong = {**run, "index": 1, "stage": "matmul-ab-r1", "arm": "ab", "seed": 23,
             "search": {"algorithm": "ab-mcts-a"}}
    missing = {**run, "index": 2, "stage": "matmul-rs-r2", "replicate": 2, "mission_id": "m2",
               "root": "/remote/forest-app-m2"}
    spec = {"name": "t", "seeds": [1009, 7], "reference_arm": "ab", "arms": [{"name": "ab"}, {"name": "rs"}],
            "cases": [{"name": "matmul"}], "analysis": {"minimum_gain": 0.03, "confidence": 0.95,
                                                        "bootstrap_resamples": 1000, "bootstrap_seed": 1}}
    plan = tmp_path / "plan.json"
    other_model = {**run, "index": 3, "stage": "matmul-rs-r3", "replicate": 3,
                   "model": "dsh-ergo-1m", "generator_pool": []}
    plan.write_text(json.dumps({"schema": ablation.PLAN, "spec": spec,
                                "runs": [run, wrong, missing, other_model]}))
    rows = json.loads(ablation.collect(plan, tmp_path / "out", tmp_path / "runs").read_text())["runs"]
    assert rows[0]["status"] == "measured" and rows[0]["speedup"] > 0
    assert rows[0]["progress_state"] == "completed" and rows[0]["research"]["trials"] >= 1
    # Repeated sampling always expands the root: every trial of every tree stays at depth 1.
    shape = rows[0]["shape"]
    assert shape["trees"] >= 1 and shape["max_depth"] == 1
    assert sum(shape["trials_per_tree"]) == rows[0]["research"]["trials"]
    assert shape["policy_decisions"] == rows[0]["research"]["trials"] - shape["trees"]
    assert shape["mother_seconds"] >= 0
    costs = rows[0]["costs"]
    assert costs["tokens_used"] == costs["tree_tokens"] + costs["control_tokens"] >= 0
    # The same registry read as another arm's run: refused, never scored for that arm.
    assert rows[1]["status"] == "protocol_mismatch" and rows[1]["speedup"] is None
    assert len(rows[1]["identity_problems"]) == 2
    assert rows[2]["status"] == "missing"
    # A registry whose control model is not the arm's: refused too.
    assert rows[3]["status"] == "protocol_mismatch"
    assert rows[3]["identity_problems"] == ["model recipe != planned dsh-ergo-1m"]
    result = ablation.report(tmp_path / "out" / "runs.json", tmp_path / "out")
    assert "Recherches sans mesure confirmée" in result.read_text(encoding="utf8")
    assert json.loads((tmp_path / "out" / "analysis.json").read_text())["statuses"] == {
        "measured": 1, "protocol_mismatch": 2, "missing": 1}


def test_tree_shape_skips_integrations_and_counts_depth_from_each_tree(tmp_path):
    """Live v4 registries: Gm integration trees, and a branch tree T2 seeded at depth 1."""
    registry = tmp_path / "registry.sqlite3"
    connection = sqlite3.connect(registry)
    connection.executescript(
        "CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "CREATE TABLE trials(role TEXT, mission TEXT, created REAL, epoch INTEGER);"
        "CREATE TABLE events(kind TEXT, payload TEXT, created REAL);")
    connection.executemany("INSERT INTO metadata VALUES(?, ?)", [("started", "100.0"), ("deadline", "3700.0")])
    rows = [("T1", 1, 1100.0), ("T1", 2, 1500.0), ("T1", 3, 1900.0), ("T2", 2, 1600.0), ("T2", 2, 2000.0),
            ("Gm1", 1, 2100.0), ("G", 1, 3000.0)]
    connection.executemany("INSERT INTO trials VALUES(?, ?, ?, 1)",
                           [(role, json.dumps({"depth": depth}), created) for role, depth, created in rows])
    connection.executemany("INSERT INTO events VALUES(?, ?, ?)", [
        ("research_node_settled", "{}", 1400.0),
        ("adaptive_admission", json.dumps({"pending_roles": ["T1", "T2"], "reserve_seconds": 1,
                                           "next_work_seconds": 1}), 1100.0),
        ("adaptive_admission", json.dumps({"pending_roles": ["@analyst:T1"], "reserve_seconds": 150,
                                           "next_work_seconds": 150}), 1400.0),
        ("adaptive_admission", json.dumps({"pending_roles": ["T1"], "reserve_seconds": 450,
                                           "next_work_seconds": 300}), 1400.0)])
    connection.commit()
    connection.close()
    shape = ablation._tree_shape(registry, 1)
    assert shape["trees"] == 2 and shape["trials_per_tree"] == [2, 3] and shape["policy_decisions"] == 3
    # T1 reaches depth 3 from the root; T2, branched at depth 2, stays one level deep.
    assert shape["max_depth"] == 3
    assert shape["mother_seconds"] == 1000.0 and shape["second_trial_budget_seconds"] == 1300 + 450 + 300


DEEPSEEK = EXAMPLE.with_name("spec-deepseek.json")


def deepseek_pipeline(commit: str) -> dict:
    connection = {**copy.deepcopy(CONNECTION),
                  "dsh_romeo": {"base_url": "http://gateway.example:11317/v1",
                                "api_key_file": "/home/test/.config/forest/romeo-llm.key"}}
    return ablation.remote_pipeline(DEEPSEEK, connection, commit)


def test_remote_pipeline_freezes_a_pinned_commit_before_the_missions():
    commit = "a" * 40
    pipeline = deepseek_pipeline(commit)
    spec = ablation.load_spec(DEEPSEEK)
    runs = ablation.design(spec)
    freeze, missions, analyse = pipeline["stages"]
    assert [freeze["name"], missions["name"], analyse["name"]] == ["freeze", "missions", "analyse"]
    assert "codeload.github.com/" in freeze["command"] and commit in freeze["command"]
    assert "--in-place --engine-commit " + commit in freeze["command"]
    assert "examples/ablation/spec-deepseek.json" in freeze["command"]
    assert '"base_url": "http://gateway.example:11317/v1"' in freeze["command"]  # Inline connection.
    # One array task per run, in design order, 5 blocks of 3 arms at once.
    assert missions["array"] == "0-44%15"
    assert (missions["depends_on"], missions["condition"]) == (["freeze"], "afterok")
    assert missions["time_limit"] == "01:30:00" and missions["cpus_per_task"] == 2
    assert (analyse["depends_on"], analyse["condition"]) == (["missions"], "afterany")
    lines = missions["command"].splitlines()
    assert lines[1].startswith("stages=(") and lines[1].endswith(")")
    assert shlex.split(lines[1][len("stages=("):-1]) == [run["stage"] for run in runs]
    assert lines[-1] == f'bash /scratch/test/{spec["name"]}/runs/"$stage".sh'
    with pytest.raises(ForestError, match="full commit"):
        deepseek_pipeline("main")


@pytest.mark.skipif(os.name != "posix", reason="The array script runs in bash on a SLURM node")
def test_each_array_task_runs_the_mission_of_its_index():
    missions = deepseek_pipeline("a" * 40)["stages"][1]
    spec = ablation.load_spec(DEEPSEEK)
    runs = ablation.design(spec)
    for run in (runs[0], runs[17], runs[-1]):
        selected = subprocess.run(
            ["bash", "-c", missions["command"].replace("bash /scratch", "echo /scratch")],
            env={**os.environ, "SLURM_ARRAY_TASK_ID": str(run["index"])},
            capture_output=True, text=True, check=True).stdout.strip()
        assert selected == f"/scratch/test/{spec['name']}/runs/{run['stage']}.sh"


V5 = EXAMPLE.with_name("spec-v5-deepseek.json")


def test_v5_changes_only_the_tasks_and_the_budget():
    v4, v5 = ablation.load_spec(DEEPSEEK), ablation.load_spec(V5)
    assert v5["name"] != v4["name"] and v5["duration_minutes"] == 90
    same = ("model", "reasoning_effort", "seeds", "arms", "reference_arm", "blocks_per_wave", "analysis")
    assert {key: v5[key] for key in same} == {key: v4[key] for key in same}
    assert [case["name"] for case in v5["cases"]] == [case["name"] for case in v4["cases"]]
    for case in v5["cases"]:
        folder = V5.parent / case["folder"]
        assert case["folder"] == "cases-v5/" + case["name"]
        assert (folder / case["expected_result_file"]).is_file()
        assert all((folder / path).is_file() for path in case["editable_paths"])
    connection = {**copy.deepcopy(CONNECTION),
                  "dsh_romeo": {"base_url": "http://gateway.example:11317/v1",
                                "api_key_file": "/home/test/.config/forest/romeo-llm.key"}}
    missions = ablation.remote_pipeline(V5, connection, "b" * 40)["stages"][1]
    # 90 min of search plus the half hour that freeze_bundle allocates on top.
    assert missions["time_limit"] == "02:00:00" and missions["array"] == "0-44%15"


def test_v5_inputs_come_from_their_generator(tmp_path):
    tool = V5.parent / "tools" / "make_inputs_v5.py"
    subprocess.run([sys.executable, "-I", str(tool), str(tmp_path)], check=True, capture_output=True)
    for case in ("byte_distance", "graph_distances"):
        relative = Path(case, "data", "benchmark.bin")
        assert (tmp_path / relative).read_bytes() == (V5.parent / "cases-v5" / relative).read_bytes()


@pytest.mark.skipif(os.name != "posix", reason="The checker runs ./solution as built by gcc")
def test_v5_matmul_reference_passes_its_checker(tmp_path, need_compiler):
    folder = V5.parent / "cases-v5" / "matmul"
    binary = tmp_path / "solution"
    subprocess.run(["gcc", "-O2", "-std=c11", str(folder / "main.c"), "-o", str(binary)], check=True)
    report = subprocess.run([sys.executable, "-I", str(folder / "tests" / "check.py"), str(binary)],
                            capture_output=True, text=True, check=True).stdout
    assert json.loads(report) == {"correct": True, "cases": 18, "failures": []}


def test_in_place_freeze_writes_each_submitted_command(tmp_path):
    connection = {**copy.deepcopy(CONNECTION), "base_dir": str(tmp_path / "romeo")}
    study = tmp_path / "romeo" / "ablation-test"
    with pytest.raises(ForestError, match="study directory itself"):
        ablation.freeze(small_spec(tmp_path), tmp_path / "elsewhere", connection, in_place=True)
    plan_path = ablation.freeze(small_spec(tmp_path), study, connection, in_place=True,
                                engine_commit="b" * 40)
    plan = json.loads(plan_path.read_text(encoding="utf8"))
    assert plan_path == study / "plan.json" and plan["engine"]["commit"] == "b" * 40
    for run in plan["runs"]:
        assert Path(run["remote_bundle"]).is_file()
        assert (study / "runs" / (run["stage"] + ".sh")).read_text(encoding="utf8") == run["arguments"]["command"] + "\n"
    assert not (study / "pipeline.json").exists() and not (study / "upload").exists()


MIXES = Path(__file__).resolve().parents[1] / "examples" / "ablation" / "spec-melanges-ergo-deepseek.json"
DSH = {"base_url": "http://romeo1.example:11354/v1", "api_key_file": "/home/test/.config/forest/key"}


def test_model_mix_study_is_a_two_by_two_of_mother_and_tree_models():
    spec = ablation.load_spec(MIXES)
    v5 = ablation.load_spec(V5)
    assert spec["cases"] == v5["cases"] and spec["analysis"] == v5["analysis"]
    assert {json.dumps(a["search"], sort_keys=True) for a in spec["arms"]} == {
        json.dumps(v5["arms"][0]["search"], sort_keys=True)}
    models = {arm["name"]: ablation.arm_models(spec, arm) for arm in spec["arms"]}
    deepseek, ergo = "dsh-deepseek-v4.1-flash-1017-1m", "dsh-ergo-1m"
    mother = {name: value["model"] for name, value in models.items()}
    trees = {name: [p["model"] for p in value["generator_pool"]] or [value["model"]]
             for name, value in models.items()}
    assert mother == {"mere-ds-arbres-ds": deepseek, "mere-ergo-arbres-ds": ergo,
                      "mere-ergo-arbres-ergo": ergo, "mere-ds-arbres-ergo": deepseek}
    assert trees == {"mere-ds-arbres-ds": [deepseek], "mere-ergo-arbres-ds": [deepseek],
                     "mere-ergo-arbres-ergo": [ergo], "mere-ds-arbres-ergo": [ergo]}
    runs = ablation.design(spec)
    assert len(runs) == 24 and max(r["wave"] for r in runs) == 1


@pytest.mark.parametrize("arm,message", [
    ({"name": "x", "search": {"algorithm": "ab-mcts-a"}, "skills": True}, "optionally its models"),
    ({"name": "x", "search": {"algorithm": "ab-mcts-a"},
      "generator_pool": [{"model": "dsh-deepseek-v4.1-flash-1017-1m", "reasoning_effort": "max"}]},
     "control model alone"),
    ({"name": "x", "search": {"algorithm": "ab-mcts-a"}, "model": "dsh-ergo-1m", "reasoning_effort": "none"},
     "Arm x"),
])
def test_arm_models_are_validated_like_a_mission(tmp_path, arm, message):
    spec = json.loads(MIXES.read_text(encoding="utf8"))
    spec["arms"][1] = arm
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ForestError, match=message):
        ablation.load_spec(path)


def test_freeze_gives_each_arm_its_mother_and_tree_models(tmp_path):
    spec = json.loads(MIXES.read_text(encoding="utf8"))
    spec.update(name="melanges-test", seeds=[23, 1009],
                cases=[{**c, "folder": str(MIXES.parent / c["folder"])} for c in spec["cases"]
                       if c["name"] == "matmul"])
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    connection = {**copy.deepcopy(CONNECTION), "dsh_romeo": DSH}
    plan = json.loads(ablation.freeze(path, tmp_path / "work", connection).read_text(encoding="utf8"))
    assert len(plan["runs"]) == 4 * 2
    loaded = ablation.load_spec(path)
    for run in plan["runs"]:
        arm = next(a for a in loaded["arms"] if a["name"] == run["arm"])
        wanted = ablation.arm_models(loaded, arm)
        assert (run["model"], run["reasoning_effort"], run["generator_pool"]) == (
            wanted["model"], wanted["reasoning_effort"], wanted["generator_pool"])
        launch = json.loads((tmp_path / "work" / "application" / "missions" / run["mission_id"]
                             / "launch.json").read_text(encoding="utf8"))
        assert launch["dsh_romeo"]["base_url"] == DSH["base_url"]
    report = ablation.render({**ablation.analyse({"schema": ablation.RUNS, "spec": loaded, "runs": [
        {**r, "status": "absent", "speedup": None} for r in plan["runs"]]})})
    assert "## Modèles des bras" in report and "| mere-ergo-arbres-ds | dsh-ergo-1m (max) | " \
        "dsh-deepseek-v4.1-flash-1017-1m (max) |" in report


def test_costs_charge_tree_trials_to_their_generator_and_the_rest_to_mother(tmp_path):
    registry = tmp_path / "registry.sqlite3"
    connection = sqlite3.connect(registry)
    connection.executescript(
        "CREATE TABLE slots(id TEXT, tokens_used INTEGER, usage_known INTEGER);"
        "CREATE TABLE trials(slot_id TEXT, role TEXT, mission TEXT);")
    deepseek = {"model": "dsh-deepseek-v4.1-flash-1017-1m", "reasoning_effort": "max"}
    connection.executemany("INSERT INTO slots VALUES (?,?,?)", [
        ("mother", 1000, 1), ("t1", 200, 1), ("t2", 300, 0), ("t3", 50, 1), ("g", 400, 1)])
    connection.executemany("INSERT INTO trials VALUES (?,?,?)", [
        ("t1", "A", json.dumps({"generator": deepseek})), ("t2", "B", json.dumps({"generator": deepseek})),
        ("t3", "C", json.dumps({"generator": {}})), ("g", "G", json.dumps({"generator": {}}))])
    connection.commit()
    connection.close()
    costs = ablation._costs(registry, "dsh-ergo-1m")
    assert costs == {"tokens_used": 1950, "tree_tokens": 550, "control_tokens": 1400, "unknown_usage_calls": 1,
                     "by_model": {"dsh-ergo-1m": 1450, deepseek["model"]: 500}}
