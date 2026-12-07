from __future__ import annotations

import argparse
import importlib.metadata
import json
import platform
import shutil
import sys
import time
from pathlib import Path

from .adaptive_budget import parse_duration, record_timing
from .config import load_config
from .controller import Controller, create_workspace
from .core import ForestError, atomic_json
from .forest import model_selected
from .knowledge import Knowledge, serve_mcp
from .launch_floor import measure as measure_floor
from .launch_floor import render as render_floor
from .model_skills import policy as skills_policy
from .pilot import execute, prepare
from .registry import Registry
from .reporting import package, report
from .support.budgets import FINISH_STARTED, adaptive, pipeline_complete
from .toolchain import compiler_identity


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def complete_local(controller, root: Path) -> dict:
    """Publish a truthful completion receipt even when final delivery fails."""
    done = {"pipeline_complete": False, "target_deadline": controller.db.get("deadline")}
    try:
        done["best_confirmed"] = controller.confirm()
        started = time.time()
        done["report"] = str(report(root))
        done["package"] = str(package(root, root / "submission.zip"))
        record_timing(controller.db, "archive", time.time() - started)
        state = controller.status()
        done["final_g_confirmation"] = state.get("final_g_confirmation")
        done["pipeline_complete"] = pipeline_complete(state.get("postprocess"),
                                                      done["final_g_confirmation"])
        if model_selected(controller.config):
            done["forest_plan"] = state["forest_plan"]
            tried = {row["role"] for row in controller.db.rows("SELECT role FROM trials WHERE epoch=?",
                                                             (state["epoch"],))}
            done["pipeline_complete"] &= bool(state["forest_plan"]) and all(
                child["role"] in tried for child in state["forest_plan"]["children"])
            done["pipeline_complete"] &= not any(json.loads(row["result"] or "{}").get("status")
                in {None, "infrastructure_error", "cancelled_budget", "cancelled_interrupted", "generation_failed"}
                for row in controller.db.rows("SELECT result FROM trials WHERE epoch=?", (state["epoch"],)))
        return done
    except (ForestError, OSError, ValueError) as exc:
        done["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        key = f"pipeline_finished:{controller.db.get('current_epoch')}"
        done["finished_at"] = controller.db.get(key) or time.time()
        if done["pipeline_complete"]:
            controller.db.set(key, done["finished_at"])
        done["overrun_seconds"] = max(0, done["finished_at"] - done["target_deadline"])
        atomic_json(root / "DONE.json", done)
        if model_selected(getattr(controller, "config", {})):
            atomic_json(Path(controller.config["codex"]["mailbox_dir"]) / "DONE.json",
                        {**done, "session_id": controller.config["codex"]["session_id"]})


def parser():
    p = argparse.ArgumentParser(
        description="Persistent AB-MCTS HPC experiments, with exact-commit evidence"
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Inspect local prerequisites without contacting a service")
    init = sub.add_parser(
        "init", help="Create a new local campaign from an imported source snapshot"
    )
    init.add_argument("workspace", type=Path)
    init.add_argument("--config", type=Path)
    init.add_argument("--method", choices=["H", "U", "H-no-feedback", "H-enumeration"])
    init.add_argument("--backend", choices=["recipe", "codex", "ollama"])
    init.add_argument("--binary-tree", action=argparse.BooleanOptionalAction, default=None,
                      help="Enable/disable greedy binary trees in a new campaign")
    init.add_argument("--source", type=Path)
    init.add_argument("--validation", type=Path)
    init.add_argument("--duration", type=parse_duration,
                      help="Target duration: 30m, 2h, 5h, 24h; admitted work may finish later")
    init.add_argument("--mother-trees", action="store_true",
                      help="Mother chooses N subjects; all N AB-MCTS trees run concurrently")
    init.add_argument("--plan-review-calls", type=int,
                      help="Bounded pre-launch critique turns; new --mother-trees campaigns default to 2")
    init.add_argument("--active-mode", choices=["off", "local", "steering", "sharing", "full"],
                      help="Live per-tree analysts and Mother milestones; fresh campaigns only")
    init.add_argument("--statement", type=Path, help="Problem text supplied to Mother as data")
    run = sub.add_parser("run", help="Run or resume bounded search")
    run.add_argument("workspace", type=Path)
    run.add_argument("--max-batches", type=int)
    run.add_argument("--confirm", action="store_true")
    for name in ["status", "confirm", "new-epoch"]:
        child = sub.add_parser(name)
        child.add_argument("workspace", type=Path)
    rep = sub.add_parser("report")
    rep.add_argument("workspace", type=Path)
    rep.add_argument("--output", type=Path)
    observe = sub.add_parser("observe", help="Freeze one isolated analyst dossier per confirmed research tree")
    observe.add_argument("workspace", type=Path)
    observe.add_argument("destination", type=Path)
    observe.add_argument("--max-calls", type=int, default=8, help="Separate observation allowance per tree (1..16)")
    observe.add_argument("--run", action="store_true", help="Invoke authenticated native Codex analysts after freezing")
    observe_run = sub.add_parser("observe-run", help="Run a portable observation batch; never replay claimed calls")
    observe_run.add_argument("destination", type=Path)
    reliability = sub.add_parser("reliability", help="Compare confirmed independent campaigns without changing them")
    reliability.add_argument("workspaces", type=Path, nargs="+")
    reliability.add_argument("--output", type=Path)
    suite = sub.add_parser("reliability-plan", help="Prepare independent multi-program repeats; never run or allocate")
    suite.add_argument("specification", type=Path)
    suite.add_argument("destination", type=Path)
    pack = sub.add_parser("package")
    pack.add_argument("workspace", type=Path)
    pack.add_argument("output", type=Path)
    docs = sub.add_parser("docs")
    docs.add_argument("workspace", type=Path)
    docs_sub = docs.add_subparsers(dest="docs_command", required=True)
    query = docs_sub.add_parser("query")
    query.add_argument("query")
    query.add_argument("--max-chars", type=int, default=6000)
    add = docs_sub.add_parser("add")
    add.add_argument("file", type=Path)
    add.add_argument("--title", required=True)
    add.add_argument("--url", required=True)
    add.add_argument("--version", required=True)
    add.add_argument("--preconditions", default="Verify on the configured target")
    mcp = sub.add_parser(
        "mcp", help="Serve source-labelled documentation and status over MCP stdio"
    )
    mcp.add_argument("workspace", type=Path)
    demo = sub.add_parser(
        "demo", help="Real local C build/test/search/confirmation/package; no LLM calls"
    )
    demo.add_argument("workspace", type=Path)
    demo.add_argument("--config", type=Path)
    pilot = sub.add_parser("pilot", help="Prepare matched U/H campaigns; execute only with --run")
    pilot.add_argument("destination", type=Path)
    pilot.add_argument("--config", type=Path)
    pilot.add_argument("--seeds", type=int, nargs="+", default=[23, 29, 31, 37, 41])
    pilot.add_argument(
        "--methods",
        nargs="+",
        choices=["U", "H", "H-no-feedback", "H-enumeration"],
        default=["U", "H"],
    )
    pilot.add_argument("--run", action="store_true")
    pilot_run = sub.add_parser("pilot-run", help="Run/resume a previously saved pilot plan")
    pilot_run.add_argument("plan", type=Path)
    floor = sub.add_parser("plancher", help="Time the benchmark command with an empty program: the launch floor")
    floor.add_argument("project", type=Path, help="Project folder, as the build and benchmark commands see it")
    floor.add_argument("--build", required=True, help="Build command, run with bash in a copy of the project")
    floor.add_argument("--benchmark", required=True, help="Benchmark command, unchanged from the contract")
    floor.add_argument("--binary", help="Executable path in the project (default: read from --benchmark)")
    floor.add_argument("--candidate", action="append", default=[], metavar="NAME=FOLDER",
                       help="Another project folder to time against the floor, such as a delivered program")
    floor.add_argument("--rounds", type=int, default=21)
    floor.add_argument("--json", type=Path, help="Also write the full result as JSON")
    return p


def _doctor(args) -> int:
    info = {
        "python": sys.version,
        "platform": platform.platform(),
        "git": shutil.which("git"),
        "codex": shutil.which("codex"),
        "treequest": importlib.metadata.version("treequest"),
    }
    try:
        info["compiler"] = compiler_identity()
    except ForestError as exc:
        info["compiler_error"] = str(exc)
    emit(info)
    return 0 if info.get("git") and info.get("compiler") else 1


def _duration(config: dict, seconds: float) -> None:
    config["budget"].update(wall_seconds=seconds, tokens=None,
                            mission_tokens=None, search_slots=None, max_depth=0)
    config["schedule"]["cycles"] = None
    config["completion"].update(policy=FINISH_STARTED, reserve_policy="adaptive",
                                 confirm_final_g=True, postprocess_tokens=None)
    config["harness"]["call_token_ceiling"] = None


def _mother_trees(config: dict) -> None:
    config["forest"] = {"policy": "mother", "conversation": "persistent", "integration": "pairwise",
                        "plan_review_calls": 2}
    config["skills"] = skills_policy()
    config["schedule"].update(trials_per_role_per_cycle=1, integrations_per_cycle=0)


def _active_mode(config: dict, mode: str) -> None:
    config.setdefault("forest", {})["active"] = {"mode": mode}
    if mode != "off":
        config.setdefault("memory", {})["mode"] = "active"
        config["harness"]["enabled"] = True
        config["forest"]["integration"] = "memory-guided-v1"


def _init_config(args) -> dict:
    """Apply init options in order: --mother-trees replaces forest before later forest options."""
    config = load_config(args.config)
    if args.binary_tree is not None:
        config["binary_tree"] = {"enabled": args.binary_tree}
    if args.method:
        config["method"] = args.method
    if args.backend:
        config["backend"] = args.backend
    if args.duration is not None:
        _duration(config, args.duration)
    if args.mother_trees:
        _mother_trees(config)
    if args.plan_review_calls is not None:
        config["forest"]["plan_review_calls"] = args.plan_review_calls
    if args.active_mode is not None:
        _active_mode(config, args.active_mode)
    if args.statement:
        config.setdefault("forest", {})["statement"] = args.statement.read_text(encoding="utf-8")
    return config


def _init(args) -> int:
    config = _init_config(args)
    workspace = create_workspace(args.workspace, config, args.source, args.validation)
    emit({"workspace": str(workspace)})
    return 0


def _run(args) -> int:
    with Controller(args.workspace) as controller:
        if args.max_batches is not None and args.max_batches < 1:
            raise ForestError("--max-batches must be positive")
        state = controller.run(args.max_batches)
        emit(state)
        if args.confirm or (adaptive(controller.config) and state["status"] != "checkpointed"):
            if adaptive(controller.config):
                done = complete_local(controller, args.workspace)
                emit(done)
                return 0 if done["pipeline_complete"] else 1
            emit(controller.confirm())
    return 0


def _campaign(method: str):
    """status, confirm and new-epoch; the method is looked up by name on the opened campaign."""

    def handler(args) -> int:
        with Controller(args.workspace) as controller:
            emit(getattr(controller, method)())
        return 0

    return handler


def _report(args) -> int:
    emit({"report": str(report(args.workspace, args.output))})
    return 0


def _observe(args) -> int:
    """observe and observe-run. Both stages load before any work, never at CLI startup."""
    from .observer_snapshot import prepare as prepare_observers
    from .tree_observer import run as run_observers

    if args.command == "observe":
        emit({"manifest": str(prepare_observers(args.workspace, args.destination, max_calls=args.max_calls))})
    if args.command == "observe-run" or args.run:
        result = run_observers(args.destination)
        emit({"complete": result["complete"], "usage": result["usage"],
              "report": str(args.destination.resolve() / "REPORT.md")})
        return 0 if result["complete"] else 1
    return 0


def _reliability(args) -> int:
    from .reliability import compare

    value = compare(args.workspaces)
    if args.output:
        output = args.output.resolve()
        roots = [path.resolve() if path.is_dir() else path.resolve().parent for path in args.workspaces]
        if any(output.is_relative_to(root) for root in roots):
            raise ForestError("Write the comparison outside the preserved input campaigns")
        atomic_json(output, value)
    emit(value)
    return 0


def _reliability_plan(args) -> int:
    from .pilot import prepare_suite

    emit({"plan": str(prepare_suite(args.specification, args.destination))})
    return 0


def _package(args) -> int:
    emit({"package": str(package(args.workspace, args.output))})
    return 0


def _registry_path(workspace: Path) -> Path:
    path = workspace / "registry.sqlite3"
    if not path.is_file():
        raise ForestError("Initialize the campaign first")
    return path


def _docs(args) -> int:
    db = Registry(_registry_path(args.workspace))
    try:
        knowledge = Knowledge(db)
        if args.docs_command == "query":
            emit(knowledge.query(args.query, args.max_chars))
        else:
            emit(
                {
                    "document_id": knowledge.add(
                        args.title,
                        args.url,
                        args.version,
                        args.file.read_text(encoding="utf-8"),
                        args.preconditions,
                    )
                }
            )
    finally:
        db.close()
    return 0


def _mcp(args) -> int:
    _registry_path(args.workspace)
    serve_mcp(args.workspace.resolve())
    return 0


def _demo(args) -> int:
    config = load_config(args.config)
    config["backend"] = "recipe"
    create_workspace(args.workspace, config)
    with Controller(args.workspace) as controller:
        controller.run()
        emit(controller.confirm())
    emit(
        {
            "report": str(report(args.workspace)),
            "package": str(package(args.workspace, args.workspace / "submission.zip")),
        }
    )
    return 0


def _pilot(args) -> int:
    plan = prepare(
        args.destination.resolve(), load_config(args.config), args.seeds, args.methods
    )
    emit({"plan": str(plan)})
    if args.run:
        emit({"results": str(execute(plan))})
    return 0


def _pilot_run(args) -> int:
    emit({"results": str(execute(args.plan.resolve()))})
    return 0


def _floor(args) -> int:
    candidates = {}
    for item in args.candidate:
        name, sep, folder = item.partition("=")
        if not sep or not name or not folder or name in candidates or name in {"reference", "floor"}:
            raise ForestError("--candidate takes NAME=FOLDER with a new name other than reference and floor")
        candidates[name] = Path(folder)
    result = measure_floor(args.project, build_command=args.build, benchmark_command=args.benchmark,
                     binary=args.binary, candidates=candidates, rounds=args.rounds)
    if args.json:
        atomic_json(args.json, result)
    print(render_floor(result))
    return 0


# Parser order. Handlers resolve Controller, create_workspace and the other collaborators
# as module globals when they run, so replacing them on this module reaches every command.
COMMANDS = {"doctor": _doctor, "init": _init, "run": _run, "status": _campaign("status"),
            "confirm": _campaign("confirm"), "new-epoch": _campaign("new_epoch"),
            "report": _report, "observe": _observe, "observe-run": _observe,
            "reliability": _reliability, "reliability-plan": _reliability_plan,
            "package": _package, "docs": _docs, "mcp": _mcp, "demo": _demo,
            "pilot": _pilot, "pilot-run": _pilot_run, "plancher": _floor}


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except (ForestError, OSError, ValueError) as exc:
        print(f"hpc-forest: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(
            "Interrupted. Reserved slots and pending trials remain in the registry for bounded recovery.",
            file=sys.stderr,
        )
        return 130
