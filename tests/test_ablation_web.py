"""Study of the web research tool: arm key, frozen launches, usage read from each mission."""
import copy
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_forest.core import ForestError
from hpc_forest.webapp import ablation

ROOT = Path(__file__).resolve().parents[1] / "examples" / "ablation"
SPEC = ROOT / "spec-recherche-web-deepseek.json"
CONNECTION = {"base_dir": "/scratch/test", "codex_home": "/home/test/.codex",
              "profiles": {"cpu": {"python": "/runtime/python", "codex": "/runtime/codex",
                                   "architecture": "x86_64", "spack_packages": ["/gcc-hash"]}},
              "dsh_romeo": {"base_url": "http://romeo1.example:11354/v1",
                            "api_key_file": "/home/test/.config/forest/key"}}
# Nicolas's rule: every study takes new problems. These sets already ran or are planned elsewhere.
USED = {"byte_distance", "graph_distances", "matmul", "heat2d", "ising2d", "nbody"}


def test_web_study_changes_only_the_web_tool_on_new_tasks():
    spec = ablation.load_spec(SPEC)
    assert [arm["web_research"] for arm in spec["arms"]] == [True, False] and spec["reference_arm"] == "web"
    identities = [ablation._arm_identity(spec, arm) for arm in spec["arms"]]
    assert [{k: v for k, v in i.items() if k != "web_research"} for i in identities] == [
        {k: v for k, v in identities[0].items() if k != "web_research"}] * 2
    names = {case["name"] for case in spec["cases"]}
    assert names == {"crible", "kepler", "tanimoto"} and not names & USED
    assert len(spec["seeds"]) == 5 and spec["duration_minutes"] == 60
    for case in spec["cases"]:
        folder = SPEC.parent / case["folder"]
        assert case["folder"] == "cases-web/" + case["name"]
        assert (folder / case["expected_result_file"]).is_file()
        assert all((folder / path).is_file() for path in case["editable_paths"])
    runs = ablation.design(spec)
    assert len(runs) == 30 and max(r["wave"] for r in runs) == 1
    missions = ablation.remote_pipeline(SPEC, copy.deepcopy(CONNECTION), "c" * 40)["stages"][1]
    assert missions["time_limit"] == "01:30:00" and missions["array"] == "0-29%16"


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_web_research_must_be_a_boolean(tmp_path, value):
    spec = json.loads(SPEC.read_text(encoding="utf8"))
    spec["arms"][1]["web_research"] = value
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ForestError, match="web_research must be true or false"):
        ablation.load_spec(path)


def test_two_arms_differing_by_nothing_are_refused(tmp_path):
    spec = json.loads(SPEC.read_text(encoding="utf8"))
    del spec["arms"][0]["web_research"]  # The application default: on.
    spec["arms"][1]["web_research"] = True
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ForestError, match="web research setting"):
        ablation.load_spec(path)


def test_freeze_gives_each_arm_its_web_setting(tmp_path):
    spec = json.loads(SPEC.read_text(encoding="utf8"))
    spec.update(name="web-test", seeds=[23, 1009],
                cases=[{**c, "folder": str(SPEC.parent / c["folder"])} for c in spec["cases"]
                       if c["name"] == "kepler"])
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf8")
    plan = json.loads(ablation.freeze(path, tmp_path / "work", copy.deepcopy(CONNECTION)).read_text(encoding="utf8"))
    assert len(plan["runs"]) == 4
    for run in plan["runs"]:
        launch = json.loads((tmp_path / "work" / "application" / "missions" / run["mission_id"]
                             / "launch.json").read_text(encoding="utf8"))
        assert launch["web_research"] is run["web_research"] is (run["arm"] == "web")


def _mission(root: Path, *, bound: bool, accesses=(), answer: str = "", calls=()):
    worker = root / "worker"
    (worker / "r1").mkdir(parents=True)
    if bound:
        (worker / "web-research-mcp.json").write_text("{}", encoding="utf8")
    if accesses:
        (worker / "web").mkdir()
        db = sqlite3.connect(worker / "web" / "web.sqlite3")
        db.execute("CREATE TABLE accesses(id TEXT PRIMARY KEY, request_id TEXT, time REAL, action TEXT, payload TEXT)")
        for index, (request, action, arguments, result) in enumerate(accesses):
            db.execute("INSERT INTO accesses VALUES(?,?,?,?,?)", (str(index), request, float(index), action,
                       json.dumps({"arguments": arguments, "result": result})))
        db.commit()
        db.close()
    (worker / "r1" / "response.json").write_text(json.dumps({"usage": {
        "mcp_tool_calls": [{"server": server, "tool": tool} for server, tool in calls],
        "forbidden_tool_events": []}}), encoding="utf8")
    (worker / "r1" / "agent-result.json").write_text(answer, encoding="utf8")


def test_web_usage_counts_accesses_and_cited_reads(tmp_path):
    _mission(tmp_path / "m", bound=True, accesses=[
        ("r1", "search", {"query": "segmented sieve wheel"}, {"ok": True, "results": []}),
        ("r1", "read", {"url": "https://example.org/sieve"}, {"ok": True, "url": "https://example.org/sieve"}),
        ("r2", "find", {"url": "https://example.org/x"}, {"ok": False, "error": "not readable"})],
        answer='{"notes": "bucket sieve, see https://example.org/sieve."}',
        calls=[("hpc_web", "web_search"), ("hpc_web", "web_read"), ("hpc_docs", "docs_search")])
    usage = ablation._web_usage(tmp_path / "m")
    assert usage == {"bound": True, "accesses": {"search": 1, "read": 1, "find": 1}, "errors": 1,
                     "requests": 2, "codex_calls": 2, "forbidden": 0, "cited_read": 1,
                     "queries": ["segmented sieve wheel"]}
    assert ablation._web_usage(tmp_path / "absent")["bound"] is False


def test_collect_flags_web_use_in_the_arm_without_it(tmp_path, monkeypatch):
    plan = {"schema": ablation.PLAN, "spec": json.loads(SPEC.read_text(encoding="utf8")), "runs": []}
    for index, (arm, bound, used) in enumerate([("web", True, True), ("sans-web", False, False),
                                                ("sans-web", True, False), ("web", False, False)]):
        root = tmp_path / "runs" / f"forest-app-{index}"
        _mission(root, bound=bound, accesses=[("r", "search", {"query": "q"}, {"ok": True})] if used else ())
        (root / "campaign").mkdir()
        (root / "campaign" / "registry.sqlite3").write_bytes(b"")
        plan["runs"].append({"index": index, "stage": f"kepler-{arm}-r1", "case": "kepler", "arm": arm,
                             "replicate": 1, "seed": 23, "block": 0, "wave": 0, "mission_id": str(index),
                             "root": str(root), "search": {"algorithm": "ab-mcts-a"}, "web_research": arm == "web"})
    campaign = {"seed": 23, "search_policy": "ab-mcts-a/gaussian", "confirmed": True, "speedup": 10.0,
                "improved": True, "research": {"trials": 4}, "elapsed_seconds": 3500,
                "budget_used_fraction": 0.97, "baseline_seconds": 1.0, "selected_seconds": 0.1, "epoch": 1}
    monkeypatch.setattr(ablation, "read_campaign", lambda registry: campaign)
    monkeypatch.setattr(ablation, "_tree_shape", lambda registry, epoch: None)
    monkeypatch.setattr(ablation, "_costs", lambda registry, model: None)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf8")
    rows = json.loads(ablation.collect(path, tmp_path / "out").read_text(encoding="utf8"))["runs"]
    assert [row["status"] for row in rows] == ["measured", "measured", "protocol_mismatch", "protocol_mismatch"]
    assert rows[2]["identity_problems"] == ["web research bound True != planned False"]
    analysis = ablation.analyse({"schema": ablation.RUNS, "spec": ablation.load_spec(SPEC), "runs": rows})
    cell = next(c for c in analysis["cells"] if c["case"] == "kepler" and c["arm"] == "web")
    assert (cell["web_read"], cell["web_used"], cell["web_searches"]) == (2, 1, 1)
    report = ablation.render(analysis)
    assert report.startswith("# Étude recherche-web-deepseek-60min-20261211 : recherche web des modèles")
    assert "## Usage de la recherche web" in report and "Seul l'outil de recherche web" in report


def test_sieve_inputs_come_from_their_generator(tmp_path):
    tool = ROOT / "tools" / "make_inputs_web.py"
    target = tmp_path / "crible" / "tests"
    target.mkdir(parents=True)
    subprocess.run([sys.executable, "-I", str(tool), str(tmp_path)], check=True, capture_output=True)
    for relative in ("data/benchmark.bin", "tests/public.json"):
        assert (tmp_path / "crible" / relative).read_bytes() == (ROOT / "cases-web" / "crible" / relative).read_bytes()


@pytest.mark.skipif(os.name != "posix", reason="The checkers run binaries built by gcc")
@pytest.mark.parametrize("case", ["crible", "kepler", "tanimoto"])
def test_web_study_references_pass_their_checkers(tmp_path, need_compiler, case):
    spec = ablation.load_spec(SPEC)
    entry = next(c for c in spec["cases"] if c["name"] == case)
    folder = tmp_path / case
    subprocess.run(["cp", "-r", str(SPEC.parent / entry["folder"]), str(folder)], check=True)
    subprocess.run(entry["build_command"].split(), cwd=folder, check=True)
    command = entry["test_command"].split()
    report = subprocess.run([sys.executable, "-I", *command[1:]], cwd=folder, capture_output=True,
                            text=True, check=True).stdout
    assert json.loads(report)["correct"] is True
