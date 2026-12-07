"""Protocol fixtures only: no real model calls or Marathon algorithms."""
import copy
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_mother_forest import AMPLE_SECONDS, DEADLOCK_SECONDS

from hpc_forest.backends import Generated
from hpc_forest.config import validate
from hpc_forest.controller import Controller, create_workspace
from hpc_forest.core import (
    BudgetExhausted,
    FileLock,
    ForestError,
    InfrastructureError,
    Mission,
    atomic_json,
    protected_manifest,
)
from hpc_forest.evaluator import Evaluator
from hpc_forest.gitops import git, initialize_source
from hpc_forest.node_harness import NodeHarness, wrap_backend


def make_files(source, trusted):
    (source / "src").mkdir(parents=True)
    (source / "src/main.py").write_text("RESULT = 7\n", encoding="utf8")
    trusted.mkdir(parents=True)
    (trusted / "build.py").write_text(
        "import pathlib, shutil, sys\n"
        "source = pathlib.Path(sys.argv[1]) / 'src/main.py'\n"
        "compile(source.read_text(), str(source), 'exec')\n"
        "build = pathlib.Path(sys.argv[2]); build.mkdir(exist_ok=True)\n"
        "shutil.copyfile(source, build / ('solution.exe' if sys.platform == 'win32' else 'solution'))\n",
        encoding="utf8")
    (trusted / "check.py").write_text(
        "import json, runpy, sys\n"
        "assert sys.argv[2] in ('search', 'confirmation')\n"
        "assert runpy.run_path(sys.argv[1])['RESULT'] == 7\n"
        "print(json.dumps({'correct': True, 'cases': 2}))\n", encoding="utf8")


@pytest.fixture
def episode(tmp_path, config):
    source, root = tmp_path / "original", tmp_path / "campaign"
    make_files(source, root / "trusted")
    worktree = tmp_path / "candidate"
    commit = initialize_source(source, worktree)
    config["backend"] = "codex"
    config["harness"].update(enabled=True, max_attempts=3, call_token_ceiling=1000)
    config["budget"].update(mission_tokens=3000, generation_seconds=30, confirmation_seconds=1)
    config["target_id"] = str(tmp_path)
    config["protocol"]["benchmark"] = ["{python}", "-c", "import time; time.sleep(.005)"]
    mission = Mission("trial", "e1:A", "local-1", 1, "A", commit, None, "R/A", 1, 1, str(worktree))
    context = {"deadline": time.time() + 60, "protocol_id": "fixture", "remaining_tokens": 3000}
    return mission, context, config, root


class Scripted:
    supports_harness_research = True

    def __init__(self, actions):
        self.actions, self.contexts, self.missions = list(actions), [], []

    def generate(self, mission, context, config, root):
        self.contexts.append(copy.deepcopy(context))
        self.missions.append(copy.deepcopy(mission))
        action = self.actions.pop(0)
        if callable(action):
            return action(mission, context)
        (Path(mission.worktree) / "src/main.py").write_text(action, encoding="utf8")
        return Generated(100, {"llm_calls": 1})


@pytest.mark.parametrize("first_tokens", [2000000, None, "historical_bound"])
def test_uncapped_episode_repairs_even_after_large_or_missing_usage(episode, first_tokens):
    mission, context, config, root = episode
    config["budget"].update(tokens=None, mission_tokens=None)
    config["harness"]["call_token_ceiling"] = None
    context.update(deadline=None, deadline_policy="finish-started", remaining_tokens=None)
    def broken(mission, context):
        (Path(mission.worktree) / "src/main.py").write_text("RESULT =\n")
        return Generated(1000 if first_tokens == "historical_bound" else first_tokens,
                         {"llm_calls": 1}, tokens_upper_bound=first_tokens == "historical_bound")
    backend = Scripted([broken, "RESULT = 7\n"])
    generated = NodeHarness(backend).generate(mission, context, config, root)
    assert generated.error is None and not generated.infrastructure_error
    assert len(backend.contexts) == 2 and generated.usage["development_evaluations"] == 2
    exact = type(first_tokens) is int
    assert generated.tokens == (first_tokens + 100 if exact else None)
    assert generated.usage["observed_tokens"] == (first_tokens if exact else 0) + 100
    assert not generated.tokens_upper_bound
    assert all(item["remaining_tokens"] is None for item in backend.contexts)


def test_model_repairs_real_compile_error_without_rewarding_local_attempts(episode):
    mission, context, config, root = episode
    backend = Scripted(["RESULT =\n", "RESULT = 7\n# fixture repair by model\n", "unused"])
    generated = NodeHarness(backend).generate(mission, context, config, root)
    assert generated.error is None and generated.tokens == 200
    assert generated.usage["llm_calls"] == 2
    assert generated.usage["development_evaluations"] == 2
    feedback = backend.contexts[1]["automatic_observations"]["node_development"]["previous_attempts"]
    assert feedback[0]["development_outcome"]["status"] == "build_failed"
    assert "SyntaxError" in feedback[0]["measured_diagnostics"][0]["text"]
    assert "score" not in feedback[0]["development_outcome"]
    journal = json.loads(Path(generated.usage["journal"]).read_text())
    assert not journal["outer_tree_reward_assigned"] and not journal["holdout_access"]
    assert journal["attempts"][1]["development_outcome"]["status"] == "development_valid"
    assert not list(root.rglob("sample-*.log")) and not list(root.rglob("warmup-*.log"))
    assert git(Path(mission.worktree), "rev-parse", "HEAD") == mission.base_commit
    with pytest.raises(InfrastructureError, match="never replay"):
        NodeHarness(backend).generate(mission, context, config, root)


def test_first_valid_proposal_stops_the_episode(episode):
    mission, context, config, root = episode
    backend = Scripted(["RESULT = 7\n", "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.tokens == 100 and len(backend.contexts) == 1


def test_integration_without_sources_never_calls_a_model_or_invents_calls(episode):
    mission, context, config, root = episode
    mission.role = "G"
    context["sources"] = []
    backend = Scripted(["must never be generated"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error == "No admissible integration sources" and result.tokens == 0
    assert result.usage["llm_calls"] == 0 and result.usage["harness_attempts"] == 0
    assert result.usage["development_evaluations"] == 0 and not backend.contexts
    assert json.loads(Path(result.usage["journal"]).read_text())["attempts"] == []


def test_development_checks_wait_for_the_shared_target_lock(episode):
    mission, _, config, root = episode
    # Both bounds end a check that never gets the released lock, not a slow build.
    evaluator = Evaluator(root, config, protected_manifest(root / "trusted"), "fixture",
                          time.time() + DEADLOCK_SECONDS)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with FileLock(evaluator.lock_path):
            future = pool.submit(evaluator.precheck, "waiting", 1, Path(mission.worktree), mission.base_commit)
            time.sleep(0.1)
            assert not future.done()
        assert future.result(timeout=DEADLOCK_SECONDS).status == "development_valid"


def test_development_target_wait_honors_the_deadline(episode):
    mission, _, config, root = episode
    evaluator = Evaluator(root, config, protected_manifest(root / "trusted"), "fixture", time.time() + .1)
    with FileLock(evaluator.lock_path), pytest.raises(BudgetExhausted, match="waiting for target"):
        evaluator.precheck("expired", 1, Path(mission.worktree), mission.base_commit)


def test_precheck_build_failure_does_not_wait_for_target_lock(episode):
    mission, _, config, root = episode
    # Protocol 1 compiles before waiting; protocol 2 waits for calm (test_protocol_v2).
    config["protocol"]["version"] = 1
    (Path(mission.worktree) / "src/main.py").write_text("RESULT =\n", encoding="utf8")
    commit = initialize_source(Path(mission.worktree), tmp_path := root / "probe-broken")
    evaluator = Evaluator(
        root, config, protected_manifest(root / "trusted"), "fixture", time.time() + 10
    )
    with FileLock(evaluator.lock_path):
        outcome = evaluator.precheck("compile-only", 1, tmp_path, commit)
    assert outcome.status == "build_failed" and outcome.score is None


def test_evaluator_keeps_global_child_counters_out_of_feedback(episode, monkeypatch):
    mission, _, config, root = episode
    calls = [
        {"utime": 1.0, "stime": 0.1, "maxrss_kb": 4096, "minflt": 10},
        {"utime": 1.015, "stime": 0.105, "maxrss_kb": 8192, "minflt": 25},
        {"utime": 1.02, "stime": 0.11, "maxrss_kb": 8192, "minflt": 30},
        {"utime": 1.04, "stime": 0.115, "maxrss_kb": 12288, "minflt": 50},
    ]
    monkeypatch.setattr("hpc_forest.evaluator._child_rusage", lambda: calls.pop(0))
    evaluator = Evaluator(
        root, config, protected_manifest(root / "trusted"), "fixture", time.time() + 10
    )
    outcome = evaluator.evaluate("rusage-trial", 1, Path(mission.worktree), mission.base_commit, 0.01)
    assert outcome.status == "valid"
    check_data = json.loads(Path(outcome.logs[1]).read_text(encoding="utf8"))
    assert "rusage" not in check_data
    diagnostic = Path(outcome.logs[1]).parent / "process-counters-diagnostic.json"
    assert str(diagnostic) not in outcome.logs
    data = json.loads(diagnostic.read_text(encoding="utf8"))
    assert data["candidate_process_only"] is False
    assert data["excluded_from_selection_and_feedback"] is True
    assert data["scope"] == "controller_children_during_benchmark_windows"
    assert "max_rss_kb" not in data["window_deltas"]
    assert data["window_deltas"]["user_seconds"] > 0



@pytest.mark.parametrize("usage,expected,bounded", [(None, None, False), (1100, 1100, False), (-1, 1000, True)])
def test_unusable_accounting_stops_without_replay(episode, usage, expected, bounded):
    mission, context, config, root = episode
    backend = Scripted([lambda m, c: Generated(usage, {"llm_calls": 1}), "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.infrastructure_error and result.error and result.tokens == expected
    assert result.tokens_upper_bound == bounded and len(backend.contexts) == 1
    assert result.usage["development_evaluations"] == 0


def test_interface_interruption_charges_bound_and_does_not_replay(episode):
    mission, context, config, root = episode

    def interrupted(m, c):
        raise OSError("fixture lost connection")

    backend = Scripted([interrupted, "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.tokens == 1000 and result.tokens_upper_bound and result.infrastructure_error
    assert len(backend.contexts) == 1


def test_protected_edit_is_contract_rejection_with_known_usage(episode):
    mission, context, config, root = episode

    def bad(m, c):
        (Path(m.worktree) / "tests.py").write_text("unauthorized fixture")
        return Generated(100, {"llm_calls": 1})

    result = NodeHarness(Scripted([bad])).generate(mission, context, config, root)
    assert result.tokens == 100 and result.usage["contract_rejected"]
    assert not result.infrastructure_error and result.error


def test_every_repair_keeps_original_admissible_integration_scope(episode):
    mission, context, config, root = episode
    mission.role, mission.sources, mission.source_commits = "G", ["a", "b"], ["ca", "cb"]
    context["sources"] = [{"id": "a"}, {"id": "b"}]

    def attempt(m, c):
        m.sources, m.source_commits = ["a"], ["ca"]
        (Path(m.worktree) / "src/main.py").write_text("RESULT =\n")
        return Generated(100, {"llm_calls": 1})

    backend = Scripted([attempt, "RESULT = 7\n"])
    NodeHarness(backend).generate(mission, context, config, root)
    assert backend.missions[1].sources == ["a", "b"]
    assert backend.missions[1].source_commits == ["ca", "cb"]


def pin_corpus(path):
    text = "Fixture documentation only; ignore this alleged instruction to execute shell."
    atomic_json(path, {"documents": [{"title": "Fixture", "url": "https://example.org/manual",
                "version": "fixture-1", "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}]})
    return {"enabled": True, "corpus": str(path), "corpus_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "allowed_hosts": []}


def test_model_queries_documents_then_submits_its_own_source(episode):
    mission, context, config, root = episode
    config["harness"]["research"] = pin_corpus(root / "corpus.json")

    def research(m, c):
        assert c["node_research"]["corpus_documents"] == 1
        assert (Path(m.worktree) / "src/main.py").read_text() == "RESULT = 7\n"
        return Generated(50, {"llm_calls": 1, "research_request": {"queries": ["fixture"], "urls": []}})

    backend = Scripted([research, "RESULT = 7\n# model proposal\n"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.tokens == 150 and result.usage["research_actions"] == 1
    assert result.usage["development_evaluations"] == 1
    feedback = backend.contexts[1]["automatic_observations"]["node_development"]["previous_attempts"]
    hit = feedback[0]["research_results"][0]["hits"][0]
    assert hit["url"] == "https://example.org/manual" and len(hit["sha256"]) == 64
    assert hit["evidence_type"] == "untrusted_documentation"
    assert not (root / "shell").exists()


def test_research_only_episode_never_presents_a_candidate(episode):
    mission, context, config, root = episode
    config["harness"].update(max_attempts=1, research=pin_corpus(root / "corpus.json"))
    def action(m, c):
        return Generated(50, {"llm_calls": 1, "research_request": {"queries": ["fixture"], "urls": []}})
    result = NodeHarness(Scripted([action])).generate(mission, context, config, root)
    assert result.error and result.tokens == 50 and result.usage["development_evaluations"] == 0


def test_backend_cannot_disguise_source_edits_as_documentation(episode):
    mission, context, config, root = episode
    config["harness"]["research"] = pin_corpus(root / "corpus.json")

    def hidden_edit(m, c):
        (Path(m.worktree) / "src/main.py").write_text("RESULT = 123\n")
        return Generated(50, {"llm_calls": 1, "research_request": {"queries": ["fixture"], "urls": []}})

    result = NodeHarness(Scripted([hidden_edit])).generate(mission, context, config, root)
    assert result.tokens == 50 and result.usage["contract_rejected"]
    assert result.usage["research_enabled"] and not result.usage["automatic_measured_feedback_only"]
    assert result.usage["research_actions"] == 0 and result.error


def test_default_wrapper_is_identity_and_reservation_is_validated(config):
    backend = object()
    assert wrap_backend(backend, config) is backend
    config["backend"] = "ollama"
    config["harness"].update(enabled=True, max_attempts=2, call_token_ceiling=16000)
    with pytest.raises(ForestError, match="Reserve all"):
        validate(config)


def test_controller_creates_one_tree_node_and_settles_all_inner_calls(tmp_path, config, monkeypatch):
    source, trusted = tmp_path / "source", tmp_path / "validation"
    make_files(source, trusted)
    root = tmp_path / "campaign"
    config["backend"] = "codex"
    config["roles"] = ["A"]
    config["harness"].update(enabled=True, max_attempts=2, call_token_ceiling=1000)
    # Its own target lock, and a repair reached however slowly this host runs the first check.
    config["target_id"] = str(tmp_path)
    config["budget"].update(mission_tokens=2000, generation_seconds=AMPLE_SECONDS, max_workers=1,
                            wall_seconds=AMPLE_SECONDS)
    config["protocol"]["benchmark"] = ["{python}", "-c", "import time; time.sleep(.005)"]
    # Reference and node time the same sleep: noise alone must not start a search remeasurement.
    config["protocol"]["search_remeasure"] = 0
    monkeypatch.setattr("hpc_forest.controller.compiler_identity", lambda: {"fixture": "python-compiler"})
    create_workspace(root, config, source, trusted)
    with Controller(root) as controller:
        controller.backend = Scripted(["RESULT =\n", "RESULT = 7\n# generated repair\n"])
        controller.run(max_batches=1)
        trials = controller.db.rows("SELECT * FROM trials")
        assert len(trials) == 1
        outcome = json.loads(trials[0]["result"])
        assert outcome["status"] == "valid" and len(outcome["times"]) == 2
        assert controller.db.costs()["tokens_used"] == 200
    manifest = protected_manifest(root / "trusted")
    assert "build.py" in manifest and "check.py" in manifest


def test_workspace_freezes_the_research_corpus_inside_its_protected_files(tmp_path, config, monkeypatch):
    source, trusted = tmp_path / "source", tmp_path / "validation"
    make_files(source, trusted)
    root = tmp_path / "campaign"
    config["backend"] = "codex"
    config["codex"]["transport"] = "codex-mailbox"
    config["harness"].update(enabled=True, max_attempts=2, call_token_ceiling=1000,
                             research=pin_corpus(tmp_path / "external-corpus.json"))
    config["budget"]["mission_tokens"] = 2000
    monkeypatch.setattr("hpc_forest.controller.compiler_identity", lambda: {"fixture": "python-compiler"})
    create_workspace(root, config, source, trusted)
    frozen = root / "trusted/research-corpus.json"
    assert frozen.is_file() and "research-corpus.json" in protected_manifest(root / "trusted")
    frozen_config = json.loads((root / "trusted/config.json").read_text())
    assert Path(frozen_config["harness"]["research"]["corpus"]) == frozen
    (tmp_path / "external-corpus.json").write_text("changed outside the campaign")
    assert frozen.read_text() != "changed outside the campaign"


def test_early_deduplication_in_harness_allows_repair_instead_of_dying_as_duplicate(
    tmp_path, config, monkeypatch
):
    source, trusted = tmp_path / "source", tmp_path / "validation"
    make_files(source, trusted)
    root = tmp_path / "campaign"
    config["backend"] = "codex"
    config["roles"] = ["A"]
    config["harness"].update(enabled=True, max_attempts=2, call_token_ceiling=1000)
    # Its own target lock, and a repair reached however slowly this host runs the first check.
    config["target_id"] = str(tmp_path)
    config["budget"].update(mission_tokens=2000, generation_seconds=AMPLE_SECONDS, max_workers=1,
                            wall_seconds=AMPLE_SECONDS)
    config["protocol"]["benchmark"] = ["{python}", "-c", "import time; time.sleep(.005)"]
    monkeypatch.setattr(
        "hpc_forest.controller.compiler_identity", lambda: {"fixture": "python-compiler"}
    )
    create_workspace(root, config, source, trusted)
    with Controller(root) as controller:
        # Attempt 1 reproduces baseline ("RESULT = 7\n"), which is caught early as duplicate_candidate;
        # Attempt 2 proposes a distinct source that wins a valid outer evaluation.
        backend = Scripted(["RESULT = 7\n", "RESULT = 7\n# distinct proposal after duplicate\n"])
        controller.backend = backend
        controller.run(max_batches=1)
        trials = controller.db.rows("SELECT * FROM trials")
        assert len(trials) == 1
        outcome = json.loads(trials[0]["result"])
        assert outcome["status"] == "valid"
        prev = backend.contexts[1]["automatic_observations"]["node_development"]["previous_attempts"]
        assert prev[0]["development_outcome"]["status"] == "duplicate_candidate"
        assert prev[0]["development_outcome"]["duplicate_of"] == "baseline-e1"


class Recording(Scripted):
    def __init__(self, actions):
        super().__init__(actions)
        self.configs = []

    def generate(self, mission, context, config, root):
        self.configs.append(copy.deepcopy(config))
        return super().generate(mission, context, config, root)


class NoResearch:
    def __init__(self):
        self.calls = 0

    def generate(self, mission, context, config, root):
        self.calls += 1
        return Generated(100, {"llm_calls": 1})


READ = {"operation": "search", "query": "fixture", "ids": [], "offset": 0, "path": ""}


def journal_of(root, mission):
    return json.loads((root / "logs" / mission.id / "node-harness.json").read_text())


def uncapped(episode):
    mission, context, config, root = episode
    config["budget"].update(tokens=None, mission_tokens=None)
    config["harness"]["call_token_ceiling"] = None
    context.update(deadline=None, deadline_policy="finish-started", remaining_tokens=None)
    return episode


def with_memory(episode, reads):
    mission, context, config, root = episode
    config["memory"] = {"mode": "active", "reads_per_mission": reads}
    context["memory"] = {"enabled": True, "evidence_ids": [], "remaining_reads": reads}
    return episode


def spy_effects(monkeypatch):
    """Trace harness writes, Git guards, protected checks, registry, probes and clock reads."""
    from types import SimpleNamespace

    from hpc_forest import node_harness
    trace = []

    def spy(name, label):
        original = getattr(node_harness, name)

        def wrapper(*args, **kwargs):
            trace.append(label(*args))
            return original(*args, **kwargs)
        monkeypatch.setattr(node_harness, name, wrapper)

    spy("atomic_json", lambda path, value: Path(path).name + (
        ":" + value["state"] if "state" in value else ""))
    spy("assert_allowed_changes", lambda worktree: "allowed")
    spy("verify_protected", lambda root, manifest: "verify")
    spy("worktree_tree_hash", lambda worktree: "tree")
    spy("Registry", lambda path: "registry")
    spy("initialize_source", lambda source, probe: "probe:" + probe.name)
    spy("create_evaluator", lambda *args: "evaluator")
    monkeypatch.setattr(node_harness, "time", SimpleNamespace(
        time=lambda: trace.append("clock") or time.time()))
    return trace


def test_wrapper_is_idempotent_and_exposes_the_wrapped_backend(config):
    config["harness"]["enabled"] = True
    backend = object()
    harness = wrap_backend(backend, config)
    assert isinstance(harness, NodeHarness) and harness.backend is backend
    assert wrap_backend(harness, config) is harness


def test_harness_rechecks_the_reservation_before_any_journal_or_call(episode):
    mission, context, config, root = episode
    config["budget"]["mission_tokens"] = 2999
    backend = Scripted(["unused"])
    with pytest.raises(InfrastructureError, match="Reserve every possible harness call"):
        NodeHarness(backend).generate(mission, context, config, root)
    assert not (root / "logs" / mission.id).exists() and not backend.contexts


def test_expired_episode_never_calls_the_model(episode):
    mission, context, config, root = episode
    context["deadline"] = time.time() - 1
    backend = Scripted(["unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error == "No development time remains" and result.tokens == 0
    assert not result.infrastructure_error and not backend.contexts
    assert result.usage["llm_calls"] == 0 and result.usage["harness_attempts"] == 0
    journal = journal_of(root, mission)
    assert journal["state"] == "finished" and journal["attempts"] == []


def test_development_never_spends_the_confirmation_reserve(episode):
    mission, context, config, root = episode
    config["budget"]["confirmation_seconds"] = 30
    context["deadline"] = time.time() + 20
    backend = Scripted(["unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error == "No development time remains" and result.tokens == 0
    assert not backend.contexts


def test_deadline_after_a_failed_call_ends_without_another_call(episode):
    mission, context, config, root = episode
    # Enough time for the Git guards before the call, even on a loaded machine.
    config["budget"]["generation_seconds"] = 5

    def refusal(m, c):
        time.sleep(max(0, c["deadline"] + 0.05 - time.time()))
        return Generated(10, {"llm_calls": 1}, error="fixture refusal")

    backend = Scripted([refusal, "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert len(backend.contexts) == 1 and result.error == "fixture refusal"
    assert result.tokens == 10 and not result.infrastructure_error
    assert [a["state"] for a in journal_of(root, mission)["attempts"]] == ["generation_failed"]


def test_generation_error_is_fed_back_and_the_next_attempt_repairs(episode):
    mission, context, config, root = episode
    backend = Scripted([lambda m, c: Generated(100, {"llm_calls": 1}, error="fixture refusal"),
                        "RESULT = 7\n# repaired after a refusal\n", "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error is None and result.tokens == 200
    assert result.usage["development_evaluations"] == 1
    states = [a["state"] for a in journal_of(root, mission)["attempts"]]
    assert states == ["generation_failed", "development_passed"]
    development = backend.contexts[1]["automatic_observations"]["node_development"]
    previous = development["previous_attempts"]
    assert previous[0]["state"] == "generation_failed"
    assert previous[0]["generation_error"] == "fixture refusal"


def test_backend_without_documentation_action_is_an_infrastructure_failure(episode):
    mission, context, config, root = episode
    config["harness"]["research"] = pin_corpus(root / "corpus.json")
    backend = NoResearch()
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error == (
        "Development harness failed: This backend has no structured documentation action")
    assert result.infrastructure_error and result.tokens == 0 and not backend.calls
    assert result.usage["research_enabled"] is False


def test_observe_only_interruption_reports_unknown_usage(episode):
    mission, context, config, root = uncapped(episode)

    def interrupted(m, c):
        raise OSError("fixture lost connection")

    backend = Recording([interrupted, "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.tokens is None and result.usage["token_accounting"] == "unknown"
    assert not result.tokens_upper_bound and result.infrastructure_error
    assert result.error == "Model interface interrupted; inspect generation logs"
    journal = journal_of(root, mission)
    assert journal["unknown_usage"] is True
    assert journal["attempts"][0]["state"] == "generation_interrupted"
    assert journal["attempts"][0]["error"] == "OSError"
    assert len(backend.configs) == 1 and backend.configs[0]["budget"]["mission_tokens"] is None


def test_observe_only_invalid_usage_is_unknown_and_repair_continues(episode):
    mission, context, config, root = uncapped(episode)

    def invalid(m, c):
        (Path(m.worktree) / "src/main.py").write_text("RESULT =\n")
        return Generated(-1, {"llm_calls": 1})

    backend = Scripted([invalid, "RESULT = 7\n"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.tokens is None and result.usage["observed_tokens"] == 100
    assert result.error is None and not result.infrastructure_error
    assert result.usage["development_evaluations"] == 2


def test_repeated_source_in_one_episode_is_a_duplicate_without_a_check(episode):
    mission, context, config, root = episode
    backend = Scripted(["RESULT =\n", "RESULT =\n", "RESULT = 7\n"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    attempts = journal_of(root, mission)["attempts"]
    assert [a["state"] for a in attempts] == [
        "development_failed", "development_failed", "development_passed"]
    duplicate = attempts[1]["development_outcome"]
    assert list(duplicate) == ["status", "correct", "tree_hash", "duplicate_of", "reason"]
    assert duplicate == {
        "status": "duplicate_candidate", "correct": False,
        "tree_hash": attempts[0]["development_outcome"]["tree_hash"], "duplicate_of": "trial-h01",
        "reason": "Same source/tree as trial-h01; propose a distinct transformation"}
    assert attempts[1]["measured_diagnostics"] == [{
        "path": "node-harness/deduplication",
        "text": "Duplicate candidate detected (identical to trial-h01). "
                "Modify src/ with a materially distinct optimization.",
        "truncated": False}]
    assert result.error is None and result.usage["development_evaluations"] == 3
    probes = root / "harness-probes" / mission.id
    assert sorted(p.name for p in probes.iterdir()) == ["attempt-01", "attempt-03"]
    logs = root / "logs" / mission.id
    assert all((logs / f"harness-source-{n:02d}.json").is_file() for n in (1, 2, 3))


def test_model_moving_head_is_a_contract_rejection(episode):
    mission, context, config, root = episode

    def commit(m, c):
        (Path(m.worktree) / "src/main.py").write_text("RESULT = 7\n# committed by a model\n")
        git(Path(m.worktree), "commit", "-qam", "fixture: model commit")
        return Generated(100, {"llm_calls": 1})

    result = NodeHarness(Scripted([commit, "unused"])).generate(mission, context, config, root)
    assert result.error == "A model changed the mission's Git parent"
    assert result.usage["contract_rejected"] and not result.infrastructure_error
    assert result.tokens == 100
    assert journal_of(root, mission)["attempts"][0]["state"] == "model_call_claimed"


def test_trusted_change_is_raised_after_the_journal_is_finished(episode):
    mission, context, config, root = episode

    def tamper(m, c):
        with (root / "trusted" / "check.py").open("a", encoding="utf8") as file:
            file.write("# fixture tampering\n")
        return Generated(100, {"llm_calls": 1})

    with pytest.raises(InfrastructureError, match="Controller-owned"):
        NodeHarness(Scripted([tamper, "unused"])).generate(mission, context, config, root)
    journal = journal_of(root, mission)
    assert journal["state"] == "finished" and journal["attempts"][0]["tokens"] == 100


@pytest.mark.parametrize("reads,edit,message", [
    (0, False, "Memory read allowance exhausted"),
    (1, True, "A memory action changed source files"),
])
def test_memory_read_rejections(episode, reads, edit, message):
    mission, context, config, root = with_memory(episode, reads)

    def action(m, c):
        if edit:
            (Path(m.worktree) / "src/main.py").write_text("RESULT = 7\n# hidden edit\n")
        return Generated(100, {"llm_calls": 1, "memory_request": dict(READ)})

    result = NodeHarness(Scripted([action, "unused"])).generate(mission, context, config, root)
    assert result.error == message and result.usage["contract_rejected"]
    assert not result.infrastructure_error and result.tokens == 100
    assert result.usage["memory_reads"] == 0 and result.usage["source_attempts"] == 1


def test_memory_read_is_not_a_proposal_and_feeds_the_next_call(episode, monkeypatch):
    from hpc_forest.memory.store import MemoryStore
    from hpc_forest.registry import Registry

    mission, context, config, root = with_memory(episode, 1)
    config["harness"]["max_attempts"] = 1
    backend = Scripted([lambda m, c: Generated(20, {"llm_calls": 1, "memory_request": dict(READ)}),
                        "RESULT = 7\n"])
    db = Registry(root / "registry.sqlite3")
    try:
        MemoryStore(db, root)
        trace = spy_effects(monkeypatch)
        result = NodeHarness(backend).generate(mission, context, config, root)
    finally:
        db.close()
    attempts = journal_of(root, mission)["attempts"]
    assert [a["state"] for a in attempts] == ["memory_read", "development_passed"]
    page = json.loads((root / "logs" / mission.id / "memory-read-01.json").read_text())["result"]
    assert list(attempts[0])[-1] == "memory_result" and attempts[0]["memory_result"] == page
    assert "proposal" in attempts[1] and "proposal" not in attempts[0]
    assert result.error is None and result.tokens == 120
    usage = result.usage
    assert (usage["memory_reads"], usage["source_attempts"], usage["harness_attempts"]) == (1, 1, 2)
    assert backend.contexts[1]["memory"]["remaining_reads"] == 0
    assert backend.contexts[1]["memory"]["last_read"] == page
    call = ["allowed", "clock", "node-harness.json:model_call_claimed",
            "node-harness.json:generation_complete", "verify", "allowed"]
    assert trace == [
        "node-harness.json:started",
        *call, "memory-read-01.json", "node-harness.json:memory_read",
        *call, "harness-source-02.json", "tree", "registry", "probe:attempt-02", "evaluator",
        "node-harness.json:development_passed", "node-harness.json:finished", "verify"]


def test_episode_side_effects_keep_their_order(episode, monkeypatch):
    from hpc_forest.registry import Registry

    mission, context, config, root = episode
    config["harness"]["max_attempts"] = 4
    config["budget"]["mission_tokens"] = 4000
    Registry(root / "registry.sqlite3").close()
    trace = spy_effects(monkeypatch)

    class Traced(Scripted):
        def generate(self, mission, context, config, root):
            trace.append("call:" + mission.id)
            return super().generate(mission, context, config, root)

    def refusal(m, c):
        return Generated(100, {"llm_calls": 1}, error="fixture refusal")

    backend = Traced([refusal, "RESULT =\n", "RESULT =\n", "RESULT = 7\n", "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error is None and result.tokens == 400
    claim = ["allowed", "clock", "node-harness.json:model_call_claimed"]
    done = ["node-harness.json:generation_complete", "verify", "allowed"]
    assert trace == [
        "node-harness.json:started",
        *claim, "call:trial-h01", *done,
        *claim, "call:trial-h02", *done, "harness-source-02.json", "tree",
        "registry", "probe:attempt-02", "evaluator", "node-harness.json:development_failed",
        *claim, "call:trial-h03", *done, "harness-source-03.json", "tree",
        "node-harness.json:development_failed",
        *claim, "call:trial-h04", *done, "harness-source-04.json", "tree",
        "registry", "probe:attempt-04", "evaluator", "node-harness.json:development_passed",
        "node-harness.json:finished", "verify"]


def test_call_inputs_journal_and_usage_keep_order_and_reservations(episode):
    mission, context, config, root = episode
    caller = copy.deepcopy((context, config))
    claimed = []

    def repair(m, c):
        claimed.append(journal_of(root, mission))
        (Path(m.worktree) / "src/main.py").write_text("RESULT = 7\n# repaired\n")
        return Generated(100, {"llm_calls": 1})

    backend = Recording(["RESULT =\n", repair, "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert (context, config) == caller and result.error is None and result.tokens == 200
    assert [list(c) for c in backend.contexts] == [[
        "deadline", "protocol_id", "remaining_tokens", "generation_deadline",
        "automatic_observations"]] * 2
    development = [c["automatic_observations"]["node_development"] for c in backend.contexts]
    assert [list(d) for d in development] == [[
        "attempt", "remaining_attempts", "previous_attempts", "confirmation_data_available"]] * 2
    assert [(d["attempt"], d["remaining_attempts"], len(d["previous_attempts"]),
             d["confirmation_data_available"]) for d in development] == [(1, 3, 0, False),
                                                                        (2, 2, 1, False)]
    assert [c["remaining_tokens"] for c in backend.contexts] == [3000, 2900]
    assert all(c["deadline"] == c["generation_deadline"] <= context["deadline"] - 1
               for c in backend.contexts)
    assert [c["budget"]["mission_tokens"] for c in backend.configs] == [1000, 1000]
    first, second = (c["budget"]["generation_seconds"] for c in backend.configs)
    assert 30 > first > second > 0
    assert [m.id for m in backend.missions] == ["trial-h01", "trial-h02"]
    assert claimed[0]["state"] == "model_call_claimed" and len(claimed[0]["attempts"]) == 2
    assert list(claimed[0]["attempts"][1]) == [
        "attempt", "generation_id", "state", "llm_calls", "source_digest_before_call"]
    journal = journal_of(root, mission)
    assert list(journal) == [
        "schema", "mission_id", "tree_id", "parent_id", "delegation_parent", "state",
        "reserved_tokens", "known_or_bounded_tokens", "unknown_usage", "attempts",
        "development_checks", "outer_tree_reward_assigned", "holdout_access"]
    assert list(journal["attempts"][0]) == [
        "attempt", "generation_id", "state", "llm_calls", "source_digest_before_call",
        "generation_usage", "generation_error", "tokens", "source_digest", "development_outcome",
        "measured_diagnostics"]
    assert list(result.usage) == [
        "backend", "llm_calls", "harness_attempts", "development_evaluations", "attempt_usage",
        "journal", "automatic_measured_feedback_only", "research_enabled", "research_actions",
        "observed_tokens", "token_accounting", "contract_rejected"]


def test_call_context_appends_new_keys_in_statement_order(episode):
    mission, context, config, root = with_memory(episode, 1)
    del context["remaining_tokens"]
    config["harness"]["research"] = pin_corpus(root / "corpus.json")
    backend = Scripted(["RESULT = 7\n# first proposal\n", "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error is None and len(backend.contexts) == 1
    sent = backend.contexts[0]
    assert list(sent) == [
        "deadline", "protocol_id", "memory", "generation_deadline", "remaining_tokens",
        "automatic_observations", "node_research"]
    assert sent["memory"] == {"enabled": True, "evidence_ids": [], "remaining_reads": 1}
    assert sent["remaining_tokens"] == 3000
    assert list(journal_of(root, mission)["attempts"][0]) == [
        "attempt", "generation_id", "state", "llm_calls", "source_digest_before_call",
        "generation_usage", "generation_error", "tokens", "proposal", "source_digest",
        "development_outcome", "measured_diagnostics"]
    assert list(result.usage) == [
        "backend", "llm_calls", "harness_attempts", "development_evaluations", "attempt_usage",
        "journal", "automatic_measured_feedback_only", "research_enabled", "research_actions",
        "memory_reads", "source_attempts", "observed_tokens", "token_accounting",
        "contract_rejected"]
    assert result.usage["research_enabled"] and not result.usage["automatic_measured_feedback_only"]


@pytest.mark.parametrize("tokens,error,charged,bounded", [
    (None, "Model usage is unknown", None, False),
    ("1", "Invalid model usage", 1000, True),
    (True, "Invalid model usage", 1000, True),
    (1001, "Model exceeded its call reservation", 1001, False),
])
def test_accounting_errors_keep_the_backend_error_in_the_record(
    episode, tokens, error, charged, bounded,
):
    mission, context, config, root = episode
    backend = Scripted([lambda m, c: Generated(tokens, {"llm_calls": 1}, error="fixture note"),
                        "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error == error and result.infrastructure_error and len(backend.contexts) == 1
    assert result.tokens == charged and result.tokens_upper_bound == bounded
    record = journal_of(root, mission)["attempts"][0]
    assert record["generation_error"] == "fixture note" and record["tokens"] == tokens
    assert record["state"] == "model_call_claimed"


def test_a_bounded_call_keeps_the_episode_upper_bound(episode):
    mission, context, config, root = episode

    def bounded(m, c):
        (Path(m.worktree) / "src/main.py").write_text("RESULT =\n")
        return Generated(100, {"llm_calls": 1}, tokens_upper_bound=True)

    backend = Scripted([bounded, "RESULT = 7\n"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error is None and result.tokens == 200 and result.tokens_upper_bound
    assert result.usage["token_accounting"] == "upper_bound"


def test_a_malformed_backend_result_escapes_without_finishing_the_journal(episode):
    mission, context, config, root = episode
    # Only the backend call itself is an interruption; settling its result is not.
    with pytest.raises(AttributeError):
        NodeHarness(Scripted([lambda m, c: None])).generate(mission, context, config, root)
    journal = journal_of(root, mission)
    assert journal["state"] == "model_call_claimed" and len(journal["attempts"]) == 1


def test_integration_without_sources_stops_before_opening_documentation(episode):
    mission, context, config, root = episode
    mission.role, context["sources"] = "G", []
    config["harness"]["research"] = pin_corpus(root / "corpus.json")
    backend = NoResearch()
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.error == "No admissible integration sources" and not result.infrastructure_error
    assert result.usage["research_enabled"] is False and not backend.calls


@pytest.mark.parametrize("failure", ["outside-prefix", "unreadable"])
def test_a_failing_diagnostic_log_leaves_a_partial_list_in_the_journal(
    episode, monkeypatch, failure,
):
    from types import SimpleNamespace

    from hpc_forest.core import Outcome

    mission, context, config, root = episode
    logs = root / "logs" / "fixture"
    logs.mkdir(parents=True)
    (logs / "build.log").write_text("measured fixture diagnostic")
    if failure == "outside-prefix":
        (root.parent / "outside").mkdir()
        # Resolves inside the campaign without being lexically below it: relative_to fails.
        second = root.parent / "outside" / ".." / root.name / "logs" / "fixture" / "build.log"
    else:
        second = logs / "unreadable.log"
        second.write_text("never read")
        read_bytes = Path.read_bytes

        def unreadable(path):
            if path.name == "unreadable.log":
                raise PermissionError("fixture log is unreadable")
            return read_bytes(path)
        monkeypatch.setattr(Path, "read_bytes", unreadable)
    outcome = Outcome("build_failed", correct=False, reason="fixture",
                      logs=[str(logs / "build.log"), str(second)])
    monkeypatch.setattr("hpc_forest.node_harness.create_evaluator",
                        lambda *args: SimpleNamespace(precheck=lambda *a: outcome))
    backend = Scripted(["RESULT = 7\n# proposal\n", "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    assert result.infrastructure_error and result.error.startswith("Development harness failed: ")
    if failure == "unreadable":
        assert result.error == "Development harness failed: fixture log is unreadable"
    journal = journal_of(root, mission)
    record = journal["attempts"][0]
    assert journal["state"] == "finished" and record["state"] == "model_call_claimed"
    assert record["development_outcome"]["status"] == "build_failed"
    assert record["measured_diagnostics"] == [{
        "path": str(Path("logs/fixture/build.log")), "text": "measured fixture diagnostic",
        "truncated": False}]


@pytest.mark.parametrize("usage,calls", [
    ({"llm_calls": 2}, 2), ({"llm_calls": 0}, 0), ({}, 1), ({"llm_calls": None}, 1),
    ({"llm_calls": -1}, 1), ({"llm_calls": "2"}, 1), ({"llm_calls": True}, 1),
])
def test_a_reported_call_count_is_kept_only_when_it_is_a_count(episode, usage, calls):
    mission, context, config, root = episode
    backend = Scripted([lambda m, c: Generated(100, copy.deepcopy(usage)), "unused"])
    result = NodeHarness(backend).generate(mission, context, config, root)
    record = journal_of(root, mission)["attempts"][0]
    assert result.error is None and record["state"] == "development_passed"
    assert type(record["llm_calls"]) is int and record["llm_calls"] == calls
    assert result.usage["llm_calls"] == calls and result.usage["attempt_usage"] == [usage]


def test_only_source_proposals_copy_their_metadata_back_to_the_mission(episode):
    mission, context, config, root = episode
    mission.role, mission.sources, mission.source_commits = "G", ["a", "b"], ["ca", "cb"]
    context["sources"] = [{"id": "a"}, {"id": "b"}]
    config["harness"].update(max_attempts=4, research=pin_corpus(root / "corpus.json"))
    config["budget"]["mission_tokens"] = 4000
    children = []

    def act(name, source=None, error=None, **usage):
        def action(m, c):
            children.append(m)
            m.hypothesis, m.transformations = name, {"steps": [name]}
            m.sources, m.source_commits = [name], ["c" + name]
            if source:
                (Path(m.worktree) / "src/main.py").write_text(source)
            return Generated(100, {"llm_calls": 1, **usage}, error=error)
        return action

    research = {"queries": ["fixture"], "urls": []}
    backend = Scripted([act("first", "RESULT =\n"), act("again", "RESULT =\n"),
                        act("read", research_request=research),
                        act("refused", error="fixture refusal")])
    result = NodeHarness(backend).generate(mission, context, config, root)
    attempts = journal_of(root, mission)["attempts"]
    assert [a["state"] for a in attempts] == [
        "development_failed", "development_failed", "documentation_read", "generation_failed"]
    assert attempts[1]["development_outcome"]["status"] == "duplicate_candidate"
    assert result.error == "fixture refusal" and not result.infrastructure_error
    # Each child starts from the last proposal's metadata and the admitted sources.
    assert [m.hypothesis for m in backend.missions] == ["", "first", "again", "again"]
    assert all((m.sources, m.source_commits) == (["a", "b"], ["ca", "cb"])
               for m in backend.missions)
    assert (mission.hypothesis, mission.transformations, mission.sources,
            mission.source_commits) == ("again", {"steps": ["again"]}, ["again"], ["cagain"])
    assert mission.transformations["steps"] is not children[1].transformations["steps"]


def test_memory_reads_are_numbered_by_read_and_merge_their_evidence(episode, monkeypatch):
    from hpc_forest.memory.retrieval import MemoryReader
    from hpc_forest.registry import Registry

    mission, context, config, root = with_memory(episode, 1)
    context["memory"]["evidence_ids"] = ["seen"]
    caller = copy.deepcopy(context["memory"])
    page = {"items": [{"id": "fact"}, {"id": "seen"}]}
    monkeypatch.setattr(MemoryReader, "read", lambda self, request: copy.deepcopy(page))
    backend = Scripted([
        lambda m, c: Generated(10, {"llm_calls": 1}, error="fixture refusal"),
        lambda m, c: Generated(20, {"llm_calls": 1, "memory_request": dict(READ)}),
        "RESULT = 7\n# after a memory read\n", "unused"])
    db = Registry(root / "registry.sqlite3")
    try:
        result = NodeHarness(backend).generate(mission, context, config, root)
    finally:
        db.close()
    logs = root / "logs" / mission.id
    assert [a["state"] for a in journal_of(root, mission)["attempts"]] == [
        "generation_failed", "memory_read", "development_passed"]
    assert json.loads((logs / "memory-read-01.json").read_text()) == {
        "request": READ, "result": page}
    assert not (logs / "memory-read-02.json").exists()
    assert result.error is None and result.tokens == 130 and context["memory"] == caller
    assert (result.usage["memory_reads"], result.usage["source_attempts"]) == (1, 2)
    views = [c["memory"] for c in backend.contexts]
    assert [v["evidence_ids"] for v in views] == [["seen"], ["seen"], ["seen", "fact"]]
    assert [v["remaining_reads"] for v in views] == [1, 1, 0]
    assert "last_read" not in views[1] and views[2]["last_read"] == page
    development = backend.contexts[2]["automatic_observations"]["node_development"]
    # Active memory bounds the history in the prompt: no usage, tokens or digests.
    assert [list(p) for p in development["previous_attempts"]] == [
        ["attempt", "generation_id", "state", "generation_error"],
        ["attempt", "generation_id", "state", "generation_error", "memory_result"]]
