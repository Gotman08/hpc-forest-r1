"""Every subcommand's output, exit code and collaborator calls, with fakes instead of campaigns."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_forest import cli
from hpc_forest.config import load_config
from hpc_forest.core import ForestError, InfrastructureError
from hpc_forest.registry import Registry

INTERRUPTED = ("Interrupted. Reserved slots and pending trials remain in the registry "
               "for bounded recovery.\n")
SOURCE = Path(cli.__file__).resolve().parents[1]


def documents(text):
    decoder, values, text = json.JSONDecoder(), [], text.strip()
    while text:
        value, end = decoder.raw_decode(text)
        values.append(value)
        text = text[end:].strip()
    return values


def campaign(monkeypatch, *, adaptive=False, status="search_complete"):
    calls = []

    class Fake:
        def __init__(self, root):
            calls.append(("open", root))
            self.config = {"completion": {"reserve_policy": "adaptive" if adaptive else "fixed"}}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            calls.append(("close",))

        def run(self, *args):
            calls.append(("run", *args))
            return {"status": status}

        def confirm(self):
            calls.append(("confirm",))
            return {"best": "c1"}

        def status(self):
            return {"status": "ready"}

        def new_epoch(self):
            return {"epoch": 2}

    monkeypatch.setattr(cli, "Controller", Fake)
    return calls


def captured_init(monkeypatch, *argv):
    seen = []
    monkeypatch.setattr(cli, "create_workspace", lambda *args: seen.append(args) or args[0])
    return cli.main(["init", "ws", *argv]), seen


def receipt(monkeypatch, complete):
    finished = []
    monkeypatch.setattr(cli, "complete_local", lambda controller, root: finished.append(root)
                        or {"pipeline_complete": complete})
    return finished


def recorder(seen, name, result):
    return lambda *args, **kwargs: seen.append((name, *args, *kwargs.values())) or result


def python(*args):
    paths = [str(SOURCE), *filter(None, [os.environ.get("PYTHONPATH")])]
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, encoding="utf-8",
                          timeout=120, env={**os.environ, "PYTHONPATH": os.pathsep.join(paths)})


def test_every_command_has_one_handler():
    commands = next(action for action in cli.parser()._actions
                    if isinstance(action, argparse._SubParsersAction))
    assert list(commands.choices) == list(cli.COMMANDS)


@pytest.mark.parametrize("extra,run,confirmed", [([], None, False), (["--confirm"], None, True),
                                                 (["--max-batches", "3"], 3, False)])
def test_run_prints_the_state_and_confirms_only_on_request(monkeypatch, capsys, extra, run,
                                                           confirmed):
    calls = campaign(monkeypatch)
    assert cli.main(["run", "ws", *extra]) == 0
    assert documents(capsys.readouterr().out) == [{"status": "search_complete"},
                                                  *([{"best": "c1"}] if confirmed else [])]
    assert calls == [("open", Path("ws")), ("run", run), *([("confirm",)] if confirmed else []),
                     ("close",)]


def test_run_rejects_a_nonpositive_batch_count_inside_the_open_campaign(monkeypatch, capsys):
    calls = campaign(monkeypatch)
    assert cli.main(["run", "ws", "--max-batches", "0"]) == 2
    assert capsys.readouterr() == ("", "hpc-forest: --max-batches must be positive\n")
    assert calls == [("open", Path("ws")), ("close",)]


@pytest.mark.parametrize("complete,code", [(True, 0), (False, 1)])
def test_adaptive_run_publishes_the_completion_receipt(monkeypatch, capsys, complete, code):
    calls = campaign(monkeypatch, adaptive=True)
    finished = receipt(monkeypatch, complete)
    assert cli.main(["run", "ws"]) == code
    assert documents(capsys.readouterr().out) == [{"status": "search_complete"},
                                                  {"pipeline_complete": complete}]
    assert finished == [Path("ws")]
    assert calls == [("open", Path("ws")), ("run", None), ("close",)]


@pytest.mark.parametrize("extra", [[], ["--confirm"]])
def test_checkpointed_adaptive_run_completes_only_on_request(monkeypatch, capsys, extra):
    calls = campaign(monkeypatch, adaptive=True, status="checkpointed")
    finished = receipt(monkeypatch, True)
    assert cli.main(["run", "ws", *extra]) == 0
    assert finished == ([Path("ws")] if extra else [])
    assert documents(capsys.readouterr().out) == [{"status": "checkpointed"},
                                                  *([{"pipeline_complete": True}] if extra else [])]
    assert ("confirm",) not in calls


@pytest.mark.parametrize("command,output", [("status", {"status": "ready"}),
                                            ("confirm", {"best": "c1"}),
                                            ("new-epoch", {"epoch": 2})])
def test_campaign_commands_print_the_controller_result(monkeypatch, capsys, command, output):
    calls = campaign(monkeypatch)
    assert cli.main([command, "ws"]) == 0
    assert documents(capsys.readouterr().out) == [output]
    assert calls[0] == ("open", Path("ws")) and calls[-1] == ("close",)
    assert not any(call[0] == "run" for call in calls)


def test_init_forwards_sources_positionally_and_applies_simple_options(monkeypatch, capsys):
    code, seen = captured_init(monkeypatch, "--source", "src", "--validation", "val",
                               "--method", "U", "--backend", "ollama", "--no-binary-tree")
    [(workspace, config, source, validation)] = seen
    expected = load_config()
    expected.update(binary_tree={"enabled": False}, method="U", backend="ollama")
    assert code == 0 and (workspace, source, validation) == (Path("ws"), Path("src"), Path("val"))
    assert json.dumps(config) == json.dumps(expected)
    assert documents(capsys.readouterr().out) == [{"workspace": str(Path("ws"))}]
    assert captured_init(monkeypatch)[1][0][2:] == (None, None)


def test_active_mode_off_sets_only_the_forest_mode(monkeypatch):
    code, [(_, config, _, _)] = captured_init(monkeypatch, "--active-mode", "off")
    expected = load_config()
    expected["forest"]["active"] = {"mode": "off"}
    assert code == 0 and json.dumps(config) == json.dumps(expected)


def test_live_active_mode_enables_memory_harness_and_guided_integration(monkeypatch):
    code, [(_, config, _, _)] = captured_init(monkeypatch, "--active-mode", "local")
    expected = load_config()
    expected["forest"].update(active={"mode": "local"}, integration="memory-guided-v1")
    expected["harness"]["enabled"] = True
    expected["memory"] = {"mode": "active"}
    assert code == 0 and json.dumps(config) == json.dumps(expected)


def test_mother_trees_apply_before_review_calls_and_active_mode(monkeypatch):
    code, [(_, config, _, _)] = captured_init(monkeypatch, "--mother-trees", "--active-mode",
                                              "local", "--plan-review-calls", "0")
    assert code == 0 and json.dumps(config["forest"]) == json.dumps(
        {"policy": "mother", "conversation": "persistent", "integration": "memory-guided-v1",
         "plan_review_calls": 0, "active": {"mode": "local"}})


def test_init_applies_every_option_in_a_stable_order(monkeypatch, tmp_path):
    from hpc_forest.model_skills import policy

    statement = tmp_path / "statement.txt"
    statement.write_text("Problème complet", encoding="utf-8")
    code, [(_, config, _, _)] = captured_init(
        monkeypatch, "--binary-tree", "--method", "H", "--backend", "codex", "--duration", "2h",
        "--mother-trees", "--plan-review-calls", "1", "--active-mode", "full",
        "--statement", str(statement))
    expected = load_config()
    expected.update(binary_tree={"enabled": True}, method="H", backend="codex")
    expected["budget"].update(wall_seconds=7200.0, tokens=None, mission_tokens=None,
                              search_slots=None, max_depth=0)
    expected["completion"].update(policy="finish-started", reserve_policy="adaptive",
                                  confirm_final_g=True, postprocess_tokens=None)
    expected["harness"].update(call_token_ceiling=None, enabled=True)
    expected["schedule"].update(cycles=None, trials_per_role_per_cycle=1, integrations_per_cycle=0)
    forest = {"policy": "mother", "conversation": "persistent", "integration": "memory-guided-v1",
              "plan_review_calls": 1, "active": {"mode": "full"}, "statement": "Problème complet"}
    expected.update(forest=forest, skills=policy(), memory={"mode": "active"})
    assert code == 0 and json.dumps(config) == json.dumps(expected)


def test_missing_statement_fails_before_creating_the_campaign(monkeypatch, capsys, tmp_path):
    code, seen = captured_init(monkeypatch, "--statement", str(tmp_path / "missing.txt"))
    captured = capsys.readouterr()
    assert (code, seen, captured.out) == (2, [], "")
    assert captured.err.startswith("hpc-forest: ") and "missing.txt" in captured.err


@pytest.mark.parametrize("git,compiler,code", [("git", True, 0), (None, True, 1),
                                               ("git", False, 1)])
def test_doctor_requires_git_and_a_compiler(monkeypatch, capsys, git, compiler, code):
    def identity():
        if not compiler:
            raise InfrastructureError("No C compiler")
        return {"cc": "gcc"}

    monkeypatch.setattr(cli, "shutil", SimpleNamespace(which={"git": git}.get))
    monkeypatch.setattr(cli, "compiler_identity", identity)
    assert cli.main(["doctor"]) == code
    [info] = documents(capsys.readouterr().out)
    assert list(info)[:5] == ["python", "platform", "git", "codex", "treequest"]
    assert (info["git"], info["codex"]) == (git, None)
    assert (info.get("compiler"), info.get("compiler_error")) == (
        ({"cc": "gcc"}, None) if compiler else (None, "No C compiler"))


def test_report_and_package_print_their_paths(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli, "report", recorder(seen, "report", Path("ws/report")))
    monkeypatch.setattr(cli, "package", recorder(seen, "package", Path("out.zip")))
    assert cli.main(["report", "ws", "--output", "r"]) == 0
    assert cli.main(["report", "ws"]) == 0
    assert cli.main(["package", "ws", "out.zip"]) == 0
    assert documents(capsys.readouterr().out) == [{"report": str(Path("ws/report"))}] * 2 + [
        {"package": str(Path("out.zip"))}]
    assert seen == [("report", Path("ws"), Path("r")), ("report", Path("ws"), None),
                    ("package", Path("ws"), Path("out.zip"))]


def test_pilot_prepares_with_defaults_and_executes_only_on_request(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli, "load_config", lambda path: seen.append(("config", path))
                        or {"from": str(path)})
    monkeypatch.setattr(cli, "prepare", recorder(seen, "prepare", Path("p/plan.json")))
    monkeypatch.setattr(cli, "execute", recorder(seen, "execute", Path("p/results")))
    assert cli.main(["pilot", "dest"]) == 0
    assert cli.main(["pilot", "dest", "--config", "c.toml", "--seeds", "1",
                     "--methods", "H-enumeration", "--run"]) == 0
    assert cli.main(["pilot-run", "plan.json"]) == 0
    plan, results = {"plan": str(Path("p/plan.json"))}, {"results": str(Path("p/results"))}
    assert documents(capsys.readouterr().out) == [plan, plan, results, results]
    destination = Path("dest").resolve()
    assert seen == [
        ("config", None),
        ("prepare", destination, {"from": "None"}, [23, 29, 31, 37, 41], ["U", "H"]),
        ("config", Path("c.toml")),
        ("prepare", destination, {"from": str(Path("c.toml"))}, [1], ["H-enumeration"]),
        ("execute", Path("p/plan.json")), ("execute", Path("plan.json").resolve())]


def test_demo_forces_the_recipe_backend_then_reports_before_packaging(monkeypatch, capsys):
    calls = campaign(monkeypatch)
    created = []
    monkeypatch.setattr(cli, "load_config", lambda path: {"backend": "codex", "from": str(path)})
    monkeypatch.setattr(cli, "create_workspace", lambda *args: created.append(args) or args[0])
    monkeypatch.setattr(cli, "report", recorder(calls, "report", Path("ws/report")))
    monkeypatch.setattr(cli, "package", recorder(calls, "package", Path("ws/submission.zip")))
    assert cli.main(["demo", "ws", "--config", "c.toml"]) == 0
    assert created == [(Path("ws"), {"backend": "recipe", "from": str(Path("c.toml"))})]
    assert calls == [("open", Path("ws")), ("run",), ("confirm",), ("close",),
                     ("report", Path("ws")), ("package", Path("ws"), Path("ws/submission.zip"))]
    assert documents(capsys.readouterr().out) == [
        {"best": "c1"},
        {"report": str(Path("ws/report")), "package": str(Path("ws/submission.zip"))}]


@pytest.mark.parametrize("complete,code", [(True, 0), (False, 1)])
def test_observe_freezes_then_runs_analysts_only_on_request(monkeypatch, capsys, complete, code):
    seen = []
    result = {"complete": complete, "usage": {"calls": 2}, "trees": []}
    monkeypatch.setattr("hpc_forest.observer_snapshot.prepare",
                        recorder(seen, "prepare", Path("dest/manifest.json")))
    monkeypatch.setattr("hpc_forest.tree_observer.run", recorder(seen, "run", result))
    manifest = {"manifest": str(Path("dest/manifest.json"))}
    summary = {"complete": complete, "usage": {"calls": 2},
               "report": str(Path("dest").resolve() / "REPORT.md")}
    assert cli.main(["observe", "ws", "dest", "--max-calls", "3", "--run"]) == code
    assert documents(capsys.readouterr().out) == [manifest, summary]
    assert cli.main(["observe-run", "dest"]) == code
    assert documents(capsys.readouterr().out) == [summary]
    assert cli.main(["observe", "ws", "dest"]) == 0
    assert documents(capsys.readouterr().out) == [manifest]
    assert seen == [("prepare", Path("ws"), Path("dest"), 3), ("run", Path("dest")),
                    ("run", Path("dest")), ("prepare", Path("ws"), Path("dest"), 8)]


def test_reliability_plan_prints_the_prepared_suite(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr("hpc_forest.pilot.prepare_suite",
                        recorder(seen, "suite", Path("dest/plan.json")))
    assert cli.main(["reliability-plan", "spec.json", "dest"]) == 0
    assert documents(capsys.readouterr().out) == [{"plan": str(Path("dest/plan.json"))}]
    assert seen == [("suite", Path("spec.json"), Path("dest"))]


def test_reliability_writes_the_comparison_only_outside_its_inputs(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr("hpc_forest.reliability.compare",
                        lambda roots: {"roots": [str(root) for root in roots]})
    directory, registry = tmp_path / "a", tmp_path / "b" / "registry.sqlite3"
    directory.mkdir()
    registry.parent.mkdir()
    registry.write_text("", encoding="utf-8")
    inputs, value = [str(directory), str(registry)], {"roots": [str(directory), str(registry)]}
    assert cli.main(["reliability", *inputs]) == 0
    assert documents(capsys.readouterr().out) == [value]
    for inside in (directory / "c.json", registry.parent / "c.json"):
        assert cli.main(["reliability", *inputs, "--output", str(inside)]) == 2
        assert capsys.readouterr() == (
            "", "hpc-forest: Write the comparison outside the preserved input campaigns\n")
        assert not inside.exists()
    output = tmp_path / "c.json"
    assert cli.main(["reliability", *inputs, "--output", str(output)]) == 0
    assert documents(capsys.readouterr().out) == [value]
    assert json.loads(output.read_text(encoding="utf-8")) == value


def test_docs_and_mcp_require_an_initialized_campaign(monkeypatch, capsys, tmp_path):
    served = []
    monkeypatch.setattr(cli, "serve_mcp", served.append)
    for argv in (["docs", str(tmp_path), "query", "openmp"], ["mcp", str(tmp_path)]):
        assert cli.main(argv) == 2
        assert capsys.readouterr() == ("", "hpc-forest: Initialize the campaign first\n")
    assert not (tmp_path / "registry.sqlite3").exists() and served == []
    Registry(tmp_path / "registry.sqlite3").close()
    guide = tmp_path / "guide.md"
    guide.write_text("OpenMP schedule guidance", encoding="utf-8")
    assert cli.main(["docs", str(tmp_path), "add", str(guide), "--title", "Guide",
                     "--url", "https://example.org/guide", "--version", "1"]) == 0
    [added] = documents(capsys.readouterr().out)
    assert cli.main(["docs", str(tmp_path), "query", "openmp", "--max-chars", "500"]) == 0
    [[hit]] = documents(capsys.readouterr().out)
    assert (hit["id"], hit["title"]) == (added["document_id"], "Guide")
    assert (hit["url"], hit["version"]) == ("https://example.org/guide", "1")
    assert hit["preconditions"] == "Verify on the configured target"
    assert cli.main(["docs", str(tmp_path), "query", "openmp", "--max-chars", "0"]) == 0
    assert documents(capsys.readouterr().out) == [[]]
    assert cli.main(["mcp", str(tmp_path)]) == 0
    assert served == [tmp_path.resolve()]


@pytest.mark.parametrize("error", [OSError("disk full"), ValueError("bad value"),
                                   ForestError("refused")])
def test_expected_failures_exit_2_with_a_prefixed_message(monkeypatch, capsys, error):
    def fail(*_):
        raise error

    monkeypatch.setattr(cli, "report", fail)
    assert cli.main(["report", "ws"]) == 2
    assert capsys.readouterr() == ("", f"hpc-forest: {error}\n")


def test_interruption_exits_130_and_keeps_pending_work(monkeypatch, capsys):
    def interrupt(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "report", interrupt)
    assert cli.main(["report", "ws"]) == 130
    assert capsys.readouterr() == ("", INTERRUPTED)


def test_unexpected_errors_and_usage_errors_propagate(monkeypatch):
    def fail(*_):
        raise KeyError("missing")

    monkeypatch.setattr(cli, "report", fail)
    with pytest.raises(KeyError):
        cli.main(["report", "ws"])
    with pytest.raises(SystemExit) as stopped:
        cli.main(["init", "ws", "--duration", "soon"])
    assert stopped.value.code == 2


def test_console_reports_an_uninitialized_campaign(tmp_path):
    result = python("-m", "hpc_forest", "status", str(tmp_path / "missing"))
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr.startswith("hpc-forest: Not an initialized campaign")


def test_import_keeps_observer_and_reliability_modules_unloaded():
    result = python("-c", "import sys, hpc_forest.cli; print(*sys.modules)")
    loaded = set(result.stdout.split())
    assert result.returncode == 0 and "hpc_forest.cli" in loaded
    lazy = {"hpc_forest.observer_snapshot", "hpc_forest.tree_observer", "hpc_forest.reliability"}
    assert not loaded & lazy
