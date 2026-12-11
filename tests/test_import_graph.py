"""Import graph guards: no cycle, ordered layers and only listed function-level imports.

Also light entry points, the web-layer boundary and call-time lookup of replaced names.
docs/ARCHITECTURE.md describes these rules in its section 'Dépendances internes'.

Single-definition tests: a module split out of a larger one keeps its few dependencies and
the old import paths of its names; every consumer of a consolidated helper or constant holds
the one definition; and test_consolidated_rules_keep_one_spelling finds no re-typed copy of
a consolidated rule.
"""
import ast
import importlib
import inspect
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import hpc_forest

PACKAGE = Path(hpc_forest.__file__).parent


def module_files(root: Path) -> dict[str, Path]:
    """Every module of the package at root by dotted name; assets/ holds scripts, not modules."""
    names = {}
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if relative.parts[0] == "assets":
            continue
        parts = (root.name, *relative.with_suffix("").parts)
        names[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return names


def _type_checking(test) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING"
            or isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _scan(nodes, scope, function):
    """Yield (import node, enclosing function or None); class bodies run at import time."""
    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node, function
        elif isinstance(node, ast.If) and _type_checking(node.test):
            yield from _scan(node.orelse, scope, function)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inner = f"{scope}.{node.name}" if scope else node.name
            yield from _scan(node.body, inner, function if isinstance(node, ast.ClassDef) else inner)
        else:
            yield from _scan(ast.iter_child_nodes(node), scope, function)


def _from_module(current: str, path: Path, node: ast.ImportFrom) -> str:
    """The absolute module that `from ... import` in module current names, at any level."""
    stem = node.module or ""
    if node.level:
        base = current.split(".")[:None if path.name == "__init__.py" else -1]
        stem = ".".join(base[:len(base) - node.level + 1] + ([stem] if stem else []))
    return stem


def _targets(names: dict, current: str, node) -> list[str]:
    if isinstance(node, ast.Import):
        wanted = [alias.name for alias in node.names]
    else:
        stem = _from_module(current, names[current], node)
        wanted = [f"{stem}.{alias.name}" if f"{stem}.{alias.name}" in names else stem
                  for alias in node.names]
    found = []
    for name in wanted:
        while name and name not in names:
            name = name.rpartition(".")[0]
        if name and name != current:
            found.append(name)
    return found


def imports(root: Path = PACKAGE) -> list[tuple[str, str, str | None]]:
    """(importer, imported module, enclosing function or None) for every internal import."""
    names = module_files(root)
    rows = []
    for current, path in names.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node, function in _scan(tree.body, "", None):
            rows += [(current, target, function) for target in _targets(names, current, node)]
    return rows


def graph(root: Path = PACKAGE) -> dict[str, set[str]]:
    """Import edges plus the parent packages whose __init__ runs first, outside the importer."""
    edges = {name: set() for name in module_files(root)}
    for importer, target, _ in imports(root):
        edges[importer].add(target)
        parent = target.rpartition(".")[0]
        while parent:
            if parent in edges and importer != parent and not importer.startswith(parent + "."):
                edges[importer].add(parent)
            parent = parent.rpartition(".")[0]
    return edges


def components(root: Path = PACKAGE) -> list[set[str]]:
    """Every strongly connected component of two or more modules (Tarjan)."""
    edges, index, low, stack, found = graph(root), {}, {}, [], []

    def connect(node):
        index[node] = low[node] = len(index)
        stack.append(node)
        for other in sorted(edges[node]):
            if other not in index:
                connect(other)
                low[node] = min(low[node], low[other])
            elif other in stack:
                low[node] = min(low[node], index[other])
        if low[node] == index[node]:
            start = stack.index(node)
            group = set(stack[start:])
            del stack[start:]
            if len(group) > 1:
                found.append(group)

    for node in sorted(edges):
        if node not in index:
            connect(node)
    return found


def cycle_changes(actual: list[set[str]], expected: list[set[str]]) -> list[str]:
    changes = []
    for group in actual:
        known = max(expected, key=lambda item: len(item & group), default=set())
        if not known & group:
            changes.append("new cycle: " + ", ".join(sorted(group)))
            continue
        label = f"the {len(known)}-module cycle with {min(known)}"
        if group - known:
            changes.append(f"joined {label}: " + ", ".join(sorted(group - known)))
        if known - group:
            changes.append(f"left {label}: " + ", ".join(sorted(known - group)))
    changes += ["cycle gone: " + ", ".join(sorted(known)) for known in expected
                if not any(known & group for group in actual)]
    return changes


def loaded(module: str) -> set[str]:
    """Modules that a fresh interpreter loads for `import module`, from this package's tree."""
    root = PACKAGE.parent
    code = ("import importlib, json, sys; importlib.import_module(sys.argv[1]); import hpc_forest; "
            "print(json.dumps([hpc_forest.__file__, sorted(sys.modules)]))")
    run = subprocess.run([sys.executable, "-c", code, module], capture_output=True, text=True,
                         timeout=300, cwd=root, env={**os.environ, "PYTHONPATH": str(root)})
    assert run.returncode == 0, run.stderr
    origin, names = json.loads(run.stdout)
    assert Path(origin).resolve() == (PACKAGE / "__init__.py").resolve()
    return set(names)


def under(names, *packages) -> set[str]:
    return {name for name in names for package in packages
            if name == package or name.startswith(package + ".")}


def external(module: str) -> set[str]:
    """Top-level packages outside hpc_forest that a module imports."""
    tree = ast.parse(module_files(PACKAGE)[module].read_text(encoding="utf-8"))
    found = set()
    for node, _ in _scan(tree.body, "", None):
        if isinstance(node, ast.Import):
            found |= {alias.name.partition(".")[0] for alias in node.names}
        elif not node.level:
            found.add(node.module.partition(".")[0])
    return found - {"hpc_forest"}


SYNTHETIC = {
    "__init__.py": '"""Synthetic package."""\nVALUE = 1\n',
    "a.py": (
        "import json\nimport typing\nimport pkg.d\nimport pkg.e as e\nfrom typing import TYPE_CHECKING\n"
        "from numpy import array\nfrom . import f\nfrom .b import name\nfrom pkg import VALUE, g\n"
        "from pkg.c import other\nfrom pkg.sub.h import deep\nfrom .sub import NAME\n"
        "if TYPE_CHECKING:\n    from .p import hidden\n"
        "if typing.TYPE_CHECKING:\n    from .p import hidden\nelse:\n    from .m import shown\n"
        "if VALUE:\n    from .l import maybe\n"
        "try:\n    from .n import first\nexcept ImportError:\n    from .o import second\n"
        "class K:\n    from .k import attribute\n\n    def method(self):\n        from .j import late\n"
        "def function():\n    from .i import late\n    if TYPE_CHECKING:\n        from .p import hidden\n"
    ),
    "sub/__init__.py": "from pkg.q import late\nfrom .r import x\nNAME = 1\n",
    "sub/deep.py": "from ..b import name\nfrom pkg.sub.h import deep\nfrom . import h\n",
    "q.py": "def late():\n    from pkg.sub.r import x\n",
    "s.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .t import x\n",
    "t.py": "from .s import y\n",
    "assets/script.py": "from pkg import a\nfrom pkg.a import K\n",
    **{f"{name}.py": "" for name in "bcdefgijklmnop"},
    "sub/h.py": "",
    "sub/r.py": "",
}


def synthetic(tmp_path) -> Path:
    root = tmp_path / "pkg"
    for name, text in SYNTHETIC.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def test_builder_resolves_every_import_form(tmp_path):
    root = synthetic(tmp_path)
    assert "pkg.assets.script" not in module_files(root)
    edges = graph(root)
    assert edges["pkg.a"] == {"pkg." + name for name in "bcdefgijklmno"} | {
        "pkg", "pkg.sub", "pkg.sub.h"}
    assert edges["pkg.sub.deep"] == {"pkg.b", "pkg.sub.h"}
    assert edges["pkg.sub"] == {"pkg.q", "pkg.sub.r"}
    assert edges["pkg.q"] == {"pkg.sub", "pkg.sub.r"}
    assert edges["pkg.s"] == set() and edges["pkg.t"] == {"pkg.s"}
    lazy = {(importer, target, function) for importer, target, function in imports(root) if function}
    assert lazy == {("pkg.a", "pkg.j", "K.method"), ("pkg.a", "pkg.i", "function"),
                    ("pkg.q", "pkg.sub.r", "late")}


def test_builder_finds_cycles_closed_by_parent_packages(tmp_path):
    assert components(synthetic(tmp_path)) == [{"pkg.q", "pkg.sub"}]
    assert cycle_changes([{"a", "b", "c"}, {"x", "y"}], [{"a", "b", "d"}, {"m", "n"}]) == [
        "joined the 3-module cycle with a: c", "left the 3-module cycle with a: d",
        "new cycle: x, y", "cycle gone: m, n"]


def test_import_graph_is_acyclic():
    # Module-level and function-level imports count alike: a lazy import does not break a cycle.
    # Each former cycle was closed by a small pure piece living in a higher-level module; break a
    # new one the same way, by moving that piece one layer down or passing it as a parameter.
    found = components()
    assert found == [], "\n".join(cycle_changes(
        [{name.removeprefix("hpc_forest.") for name in group} for group in found], []))


def test_cli_startup_keeps_mode_stacks_lazy():
    lazy = ("mother", "codex_mailbox", "codex_process", "active_control", "active_scheduler",
            "integration_policy", "tree_observer", "documentation_fetch")
    found = under(loaded("hpc_forest.cli"), *("hpc_forest." + name for name in lazy))
    assert not found, sorted(found)


def test_config_import_stays_light():
    found = under(loaded("hpc_forest.config"), "hpc_forest.search", "numpy", "treequest")
    assert not found, sorted(found)[:10]


def test_maintenance_import_stays_light():
    # The hpc-forest-maintenance command loads config, never the search stack.
    found = under(loaded("hpc_forest.maintenance"), "hpc_forest.search", "numpy", "treequest")
    assert not found, sorted(found)[:10]


def test_tree_observer_isolation():
    found = under(loaded("hpc_forest.tree_observer"), "hpc_forest.controller", "hpc_forest.search")
    assert not found, sorted(found)


def test_mailbox_wire_is_a_standard_library_leaf_kept_by_codex_mailbox():
    from hpc_forest import codex_mailbox, mailbox_wire

    assert graph()["hpc_forest.mailbox_wire"] == set()
    assert external("hpc_forest.mailbox_wire") <= sys.stdlib_module_names
    for name in ("PROTOCOL", "json_bytes", "sha256"):
        assert getattr(codex_mailbox, name) is getattr(mailbox_wire, name)
    assert mailbox_wire.PROTOCOL == "hpc-forest-codex-mailbox-v1"


def test_project_evaluator_belongs_to_the_core_and_keeps_its_web_path():
    from hpc_forest import evaluator
    from hpc_forest.webapp import runner_support

    assert runner_support.ProjectEvaluator is evaluator.ProjectEvaluator
    assert evaluator.ProjectEvaluator.__bases__ == (evaluator.Evaluator,)


def test_app_authorization_needs_only_the_core_and_model_policy():
    from hpc_forest import app_authorization, codex_process
    from hpc_forest.webapp import runner_support

    assert graph()["hpc_forest.app_authorization"] <= {"hpc_forest.core", "hpc_forest.model_policy"}
    assert external("hpc_forest.app_authorization") <= sys.stdlib_module_names
    assert runner_support.validate_authorization is app_authorization.validate_authorization
    assert codex_process.validate_authorization is app_authorization.validate_authorization


def test_forest_owns_role_purpose_and_mother_plans_without_the_controller():
    from hpc_forest import backends, forest

    edges = graph()
    assert backends.ROLE_PURPOSE is forest.ROLE_PURPOSE
    assert "hpc_forest.backends" not in edges["hpc_forest.forest"]
    assert "hpc_forest.controller" not in edges["hpc_forest.mother"]


def test_mother_contract_keeps_mother_paths_and_validator_defaults():
    from hpc_forest import mother, mother_contract, mother_plan_repair, mother_review

    edges = graph()
    assert edges["hpc_forest.mother_contract"] <= {"hpc_forest.core", "hpc_forest.model_skills"}
    assert external("hpc_forest.mother_contract") <= sys.stdlib_module_names
    for module in ("mother_review", "mother_plan_repair"):
        assert "hpc_forest.mother" not in edges["hpc_forest." + module]
    for name in ("INVESTIGATION_SCHEMA", "PLAN_SCHEMA", "DECOMPOSITION_SCHEMA", "plan_schema",
                 "render_plan", "validated_plan", "MOTHER_TEXT_MAX_CHARACTERS"):
        assert getattr(mother, name) is getattr(mother_contract, name)
    assert mother_review.MOTHER_TEXT_MAX_CHARACTERS is mother_contract.MOTHER_TEXT_MAX_CHARACTERS
    assert mother.repair_plan is mother_plan_repair.repair_plan
    assert mother.review_plan is mother_review.review_plan
    # Direct calls keep the original validator; mother passes its current global.
    for function in (mother_review.revise, mother_review.review_plan,
                     mother_plan_repair.repair_plan):
        *_, last = inspect.signature(function).parameters.values()
        assert last.name == "validate" and last.default is mother_contract.validated_plan


def test_integration_contract_is_pure_and_keeps_the_policy_paths():
    from hpc_forest import (
        codex_mailbox,
        independent_budget,
        integration_contract,
        integration_policy,
        registry,
    )

    edges = graph()
    assert edges["hpc_forest.integration_contract"] <= {
        "hpc_forest.core", "hpc_forest.model_skills", "hpc_forest.memory", "hpc_forest.memory.contract",
        "hpc_forest.support", "hpc_forest.support.validation"}
    assert external("hpc_forest.integration_contract") <= sys.stdlib_module_names
    for module in ("registry", "independent_budget", "codex_mailbox"):
        assert "hpc_forest.integration_policy" not in edges["hpc_forest." + module]
    for name in ("limits", "selection_messages", "validate_decision"):
        assert getattr(integration_policy, name) is getattr(integration_contract, name)
    assert registry.limits is independent_budget.limits is integration_contract.limits
    assert codex_mailbox.selection_messages is integration_contract.selection_messages


def test_both_transports_apply_proposals_through_source_request():
    from hpc_forest import codex_mailbox, ollama_backend, proposal_contract, source_request

    edges = graph()
    # A foundation: support.sources owns the one-MiB bound that validate_files shares with
    # source snapshots. Applying a proposal reads memory and documentation actions (layer 1),
    # so it lives with the neutral messages that both transports already import.
    assert edges["hpc_forest.proposal_contract"] <= {
        "hpc_forest.core", "hpc_forest.support", "hpc_forest.support.sources"}
    assert external("hpc_forest.proposal_contract") <= sys.stdlib_module_names
    assert edges["hpc_forest.source_request"] <= {
        "hpc_forest.core", "hpc_forest.forest", "hpc_forest.harness_research", "hpc_forest.memory",
        "hpc_forest.memory.context", "hpc_forest.memory.contract", "hpc_forest.model_skills",
        "hpc_forest.proposal_contract"}
    assert "hpc_forest.ollama_backend" not in edges["hpc_forest.codex_mailbox"]
    for name in ("SOURCE_SCHEMA", "validate_files"):
        assert getattr(ollama_backend, name) is getattr(proposal_contract, name)
    for module in (codex_mailbox, ollama_backend):
        assert module.apply_proposal is source_request.apply_proposal


def test_mailbox_identity_unstarted_results_and_evidence_ids_have_one_definition():
    from hpc_forest import (
        active_contract,
        backends,
        codex_mailbox,
        codex_worker,
        controller,
        integration_contract,
        node_harness,
        observer_contract,
        ollama_backend,
    )
    from hpc_forest.memory import contract
    from hpc_forest.support import validation

    assert codex_worker.owner_identity is codex_mailbox.owner_identity
    for module in (codex_mailbox, ollama_backend, node_harness):
        assert module.NO_INTEGRATION_SOURCES is backends.NO_INTEGRATION_SOURCES
    for module in (codex_mailbox, ollama_backend):
        assert module.deadline_not_started is backends.deadline_not_started
    assert controller.DEADLINE_NOT_STARTED is backends.DEADLINE_NOT_STARTED
    for module in (contract, integration_contract, active_contract):
        assert module.unique_ids is validation.unique_ids
    assert integration_contract.id_list is contract.id_list
    assert integration_contract.ID_LENGTH is contract.ID_LENGTH
    assert active_contract.require_conclusion is observer_contract.require_conclusion


def test_hashes_predicates_and_trial_projections_have_one_definition():
    from hpc_forest import (
        cli,
        controller,
        core,
        dsh_romeo,
        evaluator,
        harness_research,
        node_harness,
        observations,
        proposal_contract,
        reliability,
        reporting,
    )
    from hpc_forest.memory import retrieval, store
    from hpc_forest.search import diagnostics
    from hpc_forest.support import budgets, redirects, sources, validation
    from hpc_forest.webapp import campaigns, remote_runner

    assert graph()["hpc_forest.support.redirects"] == set()
    assert external("hpc_forest.support.redirects") <= sys.stdlib_module_names
    assert harness_research.NoRedirect is dsh_romeo.NoRedirect is redirects.NoRedirect
    assert retrieval.text_digest is core.text_digest  # kept import path of memory.context
    assert reliability.positive is validation.positive_number
    assert proposal_contract.MAX_SOURCE_BYTES is sources.MAX_SOURCE_BYTES
    for module in (reporting, store):
        assert module.mission_provenance is core.mission_provenance
    for module in (reporting, campaigns):
        assert module.trial_generator is diagnostics.trial_generator
    for module in (controller, evaluator, node_harness, observations):
        assert module.evaluation_cache_key is core.evaluation_cache_key
    for module in (cli, campaigns, remote_runner):
        assert module.pipeline_complete is budgets.pipeline_complete


def test_baseline_ids_and_native_log_events_have_one_definition():
    from hpc_forest import (
        active_analysis,
        active_closure_evidence,
        active_lifecycle,
        active_scheduler,
        active_snapshot,
        codex_conversation,
        codex_process,
        completion,
        controller,
        core,
        evaluator,
        integration_policy,
        mother,
        observations,
        observer_snapshot,
        reliability,
    )

    for module in (active_lifecycle, active_scheduler, active_snapshot, completion, controller,
                   evaluator, integration_policy, mother, observations, observer_snapshot,
                   reliability):
        assert module.baseline_experiment is core.baseline_experiment
    for module in (active_analysis, active_closure_evidence):
        assert module.mission_parent is core.mission_parent
    assert codex_process.read_events is codex_conversation.read_events


def test_consolidated_rules_keep_one_spelling():
    """Each rule consolidated against duplication is written once; the listed sites differ.

    A re-typed copy fails here even where the identity checks above still pass.
    """
    files = module_files(PACKAGE)
    texts = {name: path.read_text(encoding="utf-8") for name, path in files.items()}

    def found(test):
        return [(name, line.strip()) for name, text in texts.items()
                for line in text.splitlines() if test(line)]

    def constants(nodes) -> set:
        return {node.value if isinstance(node, ast.Constant) else None for node in nodes}

    # One persisted experiment-ID format; worktree directory names are a separate layout.
    assert [name for name, line in found(lambda line: "baseline-e" in line)
            if '"worktrees"' not in line] == ["hpc_forest.core"]
    assert {name for name, _ in found(lambda line: "is_junction" in line)} == {
        "hpc_forest.storage.files"}
    assert {name for name, _ in found(lambda line: "extract_memory(" in line)} == {
        "hpc_forest.memory.contract", "hpc_forest.source_request"}
    # The evidence-ID bound, then two unrelated bounds: a diagnostic argument and a label.
    bounds = found(lambda line: re.search(r"\b160\b", line))
    assert {name for name, _ in bounds} == {"hpc_forest.memory.contract",
                                            "hpc_forest.diagnostic_collectors",
                                            "hpc_forest.performance_evidence"}
    assert [line for name, line in bounds if name == "hpc_forest.memory.contract"] == [
        "ID_LENGTH = 160"]
    # The fields of the persisted evaluation cache key; the verdicts of the final G confirmation.
    cache_fields, verdict_names = {"tree", "protocol", "epoch"}, {"confirmed", "rejected"}
    literals, text_hashes, cache_keys, verdicts = [], [], [], []
    for name, text in texts.items():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and node.value in {"finish-started", "observe-only"}:
                literals.append(name)
            elif (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Call)
                  and "sha256" in {getattr(node.func, "attr", None), getattr(node.func, "id", None)}
                  and getattr(node.args[0].func, "attr", None) == "encode"):
                text_hashes.append(name)
            elif isinstance(node, ast.Dict) and constants(node.keys) == cache_fields:
                cache_keys.append(name)
            elif isinstance(node, ast.Set) and constants(node.elts) == verdict_names:
                verdicts.append(name)
    # Policy names outside error messages.
    assert set(literals) == {"hpc_forest.support.budgets"}
    assert cache_keys == ["hpc_forest.core"]
    # pipeline_complete, then two checks that keep their own form: observer_snapshot negates the
    # rule without `or {}` (a stored null raises AttributeError) and reporting checks the final G
    # alone.
    assert sorted(verdicts) == ["hpc_forest.observer_snapshot", "hpc_forest.reporting",
                                "hpc_forest.support.budgets"]
    # core.digest, core.text_digest and the catalogue binding (JSON with its own separators);
    # the standalone contract tool cannot import core.
    assert sorted(name for name in text_hashes if name != "hpc_forest.contracts") == [
        "hpc_forest.core", "hpc_forest.core", "hpc_forest.documentation_fetch"]
    edges = graph()
    for script in ("hpc_forest.contracts", "hpc_forest.webapp.project_protocol"):
        assert edges[script] == set() and external(script) <= sys.stdlib_module_names


def test_completion_owns_the_memory_assembly_loop():
    from hpc_forest import completion, integration_contract

    assert "hpc_forest.completion" not in graph()["hpc_forest.integration_policy"]
    # The memory-guided policy loads Mother and the Codex stack, which the CLI must not load.
    assert [function for importer, target, function in imports()
            if (importer, target) == ("hpc_forest.completion", "hpc_forest.integration_policy")
            ] == ["integrate_memory"]
    assert completion.limits is integration_contract.limits


def test_core_does_not_import_web_layer():
    # project_protocol is a standard-library script copied next to frozen projects; its path stays.
    edges, script = graph(), "hpc_forest.webapp.project_protocol"
    crossing = sorted(f"{importer} -> {target}" for importer, targets in edges.items()
                      if not under({importer}, "hpc_forest.webapp")
                      for target in under(targets, "hpc_forest.webapp") - {"hpc_forest.webapp", script})
    assert not crossing, crossing
    assert edges["hpc_forest.webapp"] == edges[script] == set()
    assert external(script) <= sys.stdlib_module_names


# Tests and the experiments' hooks replace these attributes of their owning module at runtime
# (frozen_planning replaces mother.render_plan and validated_plan), and every caller must see the
# replacement. Callers in other modules look them up at call time: `from . import m`, then
# m.name(...), or an import inside the calling function; never a module-level `from m import name`.
CALL_TIME = {
    "hpc_forest.active_control": {"admit_call", "create", "exchange", "finish_call", "recover",
                                  "save", "stop_unadmitted"},
    "hpc_forest.active_lifecycle": {"admitted", "idle_review", "initialize", "observe",
                                    "resume_after_idle_review"},
    "hpc_forest.codex_mailbox": {"publish_request", "wait_response"},
    "hpc_forest.codex_process": {"run_observer"},
    "hpc_forest.completion": {"_integrate"},
    "hpc_forest.diagnostics_contract": {"authorize"},
    "hpc_forest.independent_budget": {"assembly_admission", "required_assembly_rounds"},
    "hpc_forest.integration_policy": {"_select"},
    "hpc_forest.memory.context": {"attach_memory"},
    "hpc_forest.mother": {"mother_context", "plan_for", "publish_forest", "render_plan",
                          "repair_plan", "research_roles", "review_plan", "validated_plan"},
    "hpc_forest.observer_snapshot": {"prepare"},
    "hpc_forest.pilot": {"prepare_suite"},
    "hpc_forest.reliability": {"compare"},
    "hpc_forest.tree_observer": {"run"},
}


def test_runtime_replaced_names_are_not_bound_at_import():
    bound = []
    for current, path in module_files(PACKAGE).items():
        for node, function in _scan(ast.parse(path.read_text(encoding="utf-8")).body, "", None):
            if function or not isinstance(node, ast.ImportFrom):
                continue
            stem = _from_module(current, path, node)
            bound += [f"{current}: from {stem} import {alias.name}" for alias in node.names
                      if alias.name in CALL_TIME.get(stem, ()) and stem != current]
    assert not bound, bound
    stale = sorted(f"{module}.{name}" for module, names in CALL_TIME.items() for name in names
                   if not hasattr(importlib.import_module(module), name))
    assert not stale, "CALL_TIME names attributes that no longer exist: " + ", ".join(stale)


def short(name: str) -> str:
    return name.removeprefix("hpc_forest.")


# Every function-level internal import, keyed by (importing module, enclosing function, imported
# module), never by line, with a one-line reason: an entry point, process role or subcommand; a
# Mother, Codex, live-control or memory-guided stack kept off `import hpc_forest.cli`; or modules
# kept off `import hpc_forest.config`, measured in a fresh interpreter. Hoist any other one, and
# any whose module the importer already loads, unless it looks up a CALL_TIME name.
NATIVE = "native launchers import the matrix validators without the Codex worker stack"
ROLES = "process roles: this module's worker role never loads the controller or reporting"
ALLOWED_LAZY = {
    ("cli", "_observe", "observer_snapshot"):
        "observe subcommands; `import hpc_forest.cli` loads neither stage (test_cli)",
    ("cli", "_observe", "tree_observer"):
        "observe subcommands; tree_observer brings the Codex process stack",
    ("cli", "_reliability", "reliability"):
        "reliability subcommand; `import hpc_forest.cli` does not load it (test_cli)",
    ("cli", "_reliability_plan", "pilot"):
        "subcommand; looks up pilot.prepare_suite at call time, as test_cli replaces it",
    ("completion", "integrate_memory", "integration_policy"):
        "memory-guided campaigns only; its selection turns load Mother and the Codex mailbox",
    ("config", "_ollama", "ollama_backend"):
        "keeps `import hpc_forest.config` free of the registry, memory, sqlite3 and HTTP/TLS",
    ("config", "validate", "active_contract"):
        "keeps `import hpc_forest.config` free of the active, analyst and observer contracts",
    ("config", "validate", "diagnostics_contract"):
        "keeps `import hpc_forest.config` free of the registry, sqlite3 and platform",
    ("config", "validate", "evolution_archive"):
        "keeps `import hpc_forest.config` free of the archive, its source contexts and gitops",
    ("config", "validate", "execution_validation"):
        "keeps `import hpc_forest.config` free of the allocation probes and platform",
    ("config", "validate", "search.policy"):
        "keeps `import hpc_forest.config` free of hpc_forest.search, numpy and treequest",
    ("controller", "Controller.__init__", "codex_mailbox"):
        "Mother-selected campaigns only; keeps the Codex mailbox stack off the CLI",
    ("controller", "Controller._context", "mother"):
        "Mother-selected campaigns only; keeps the Mother stack off the CLI",
    ("controller", "Controller.run", "active_scheduler"):
        "active mode only; keeps live control and its scheduler off the CLI",
    ("controller", "Controller.run", "mother"):
        "Mother-selected campaigns only; keeps the Mother stack off the CLI",
    ("matrix_worker", "main", "codex_worker"):
        "process entry point: runs the worker once the receipt's identity is installed",
    ("native_matrix", "install_identity", "codex_mailbox"): NATIVE,
    ("native_matrix", "install_identity", "codex_process"): NATIVE,
    ("native_matrix", "install_identity", "codex_worker"): NATIVE,
    ("webapp.__main__", "main", "webapp.api"):
        "FastAPI and uvicorn are the optional web extra; a missing one gets an install hint",
    ("webapp.remote_runner", "control", "controller"): ROLES,
    ("webapp.remote_runner", "control", "reporting"): ROLES,
    ("webapp.remote_runner", "supervise", "controller"): ROLES,
}


def test_function_level_imports_are_allowlisted():
    found = {(short(importer), function, short(target))
             for importer, target, function in imports() if function}
    problems = [f"unlisted: {m}.{f} imports {t}; hoist it, or add it to ALLOWED_LAZY with a reason"
                for m, f, t in sorted(found - ALLOWED_LAZY.keys())]
    problems += [f"stale: no function-level import of {t} in {m}.{f}; delete its ALLOWED_LAZY entry"
                 for m, f, t in sorted(ALLOWED_LAZY.keys() - found)]
    problems += [f"no one-line reason for {m}.{f} importing {t}" for (m, f, t), reason
                 in sorted(ALLOWED_LAZY.items()) if len(reason.strip().splitlines()) != 1]
    assert not problems, "\n".join(problems)


# Layers, lowest first. A module imports only its own layer (the graph stays acyclic) or lower
# ones; module-level, function-level and parent-package edges count alike. Importing any
# hpc_forest.search module runs search/__init__ (Registry, numpy, treequest), so layers 0-4 never
# import search. A new module goes at or above the highest layer it imports, and at or below
# every module importing it.
LEVELS = (
    # Core, storage and support, model identity and runtime, wire formats, documentation and
    # diagnostic collectors. The webapp package is a docstring and project_protocol a
    # standard-library script copied next to frozen projects: the only webapp modules that code
    # outside hpc_forest.webapp may import.
    ("foundations", """
        hpc_forest app_authorization codex_conversation compatibility contracts core
        diagnostic_collectors diagnostic_compiler diagnostic_cuda diagnostic_evidence
        documentation_fetch documentation_mcp documentation_store dsh_romeo execution_validation
        final_report gitops harness_research launch_floor mailbox_wire memory memory.overview
        model_mcp model_policy model_runtime model_skills native_usage observer_io operator_control
        performance_evidence proposal_contract request_pool source_diversity source_guard storage
        storage.backups storage.files storage.sqlite submission support support.budgets
        support.gains support.protocol support.redirects support.sources support.spreadsheet
        support.validation toolchain web_research web_research_mcp webapp webapp.project_protocol"""),
    # Active-mode settings, the per-epoch active-forest record, forest and memory settings.
    ("settings and forest records", "active_forest active_settings forest memory.contract"),
    # Schemas, prompts and validators, with no registry and no backend.
    ("contracts", """
        active_analysis active_closure_evidence active_contract evolution_archive
        exploration_context integration_contract mother_contract observer_contract
        observer_snapshot"""),
    # They receive the registry as db and never import Registry.
    ("budgets and the active-forest state machine", """
        active_lifecycle active_reporting active_snapshot active_state adaptive_budget
        independent_budget"""),
    ("registry", "registry"),
    ("registry services", """
        control_versions diagnostics diagnostics_contract diagnostics_mcp knowledge
        memory.consultations memory.context memory.retrieval memory.store observations search
        search.baselines search.binary search.diagnostics search.policy"""),
    ("evaluation and generation", """
        backends codex_mailbox codex_process codex_worker evaluator matrix_worker native_matrix
        node_harness ollama_backend remeasure source_request tree_observer"""),
    ("configuration", "config config_schema"),
    ("orchestration", """
        active_control active_scheduler completion forest_scheduler integration_policy mother
        mother_plan_repair mother_review research_nodes"""),
    ("composition root", "controller"),
    ("interfaces", """
        __main__ cli maintenance pilot reliability reporting webapp.__main__ webapp.ablation webapp.api
        webapp.campaigns webapp.connection_setup webapp.execution webapp.libraries webapp.paths
        webapp.projects
        webapp.remote_runner
        webapp.routes webapp.routes.campaigns webapp.routes.history webapp.routes.info
        webapp.routes.missions webapp.routes.projects webapp.runner_support webapp.store"""),
)
LAYERS = {name: level for level, (_, names) in enumerate(LEVELS) for name in names.split()}


def layer(name: str) -> str:
    return f"{name} (L{LAYERS[name]} {LEVELS[LAYERS[name]][0]})"


def test_layers():
    edges = {short(name): {short(target) for target in targets}
             for name, targets in graph().items()}
    listed = [name for _, names in LEVELS for name in names.split()]
    twice = sorted({name for name in listed if listed.count(name) > 1})
    assert not twice, "listed more than once in LEVELS: " + ", ".join(twice)
    missing = {name: max((LAYERS.get(target, 0) for target in edges[name]), default=0)
               for name in sorted(edges.keys() - LAYERS.keys())}
    assert not missing, "modules without a layer; add them to LEVELS: " + ", ".join(
        f"{name} (imports up to L{level})" for name, level in missing.items())
    gone = sorted(LAYERS.keys() - edges.keys())
    assert not gone, "LEVELS lists modules that do not exist: " + ", ".join(gone)
    # Code outside hpc_forest.webapp may import only these two webapp modules, both foundations.
    assert LAYERS["webapp"] == LAYERS["webapp.project_protocol"] == 0, (
        "keep both at layer 0: code outside hpc_forest.webapp imports them")
    upward = sorted(f"{layer(name)} imports {layer(target)}" for name, targets in edges.items()
                    for target in targets if LAYERS[target] > LAYERS[name])
    assert not upward, "imports from a lower layer into a higher one:\n" + "\n".join(upward)
