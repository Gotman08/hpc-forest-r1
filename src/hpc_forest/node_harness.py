"""Bounded, model-independent development checks inside a single search mission.

No optimization code or repair is supplied here. All edits come from the wrapped
backend. Development results never become tree rewards or confirmation results.
"""
from __future__ import annotations

import copy
import time
from dataclasses import asdict
from pathlib import Path

from hpc_forest.memory.context import bounded_history
from hpc_forest.memory.contract import active, enabled
from hpc_forest.memory.contract import settings as memory_settings
from hpc_forest.memory.retrieval import MemoryReader, evidence_ids

from .backends import NO_INTEGRATION_SOURCES, Generated
from .core import (
    BudgetExhausted,
    CandidateRejected,
    InfrastructureError,
    atomic_json,
    digest,
    evaluation_cache_key,
    protected_manifest,
    verify_protected,
)
from .evaluator import create_evaluator
from .gitops import assert_allowed_changes, git, initialize_source, worktree_tree_hash
from .harness_research import DocumentationReader
from .registry import Registry
from .support.budgets import expired, generation_deadline, search_deadline, unlimited_tokens
from .support.sources import SourceLimitExceeded, source_snapshot


def wrap_backend(backend, config):
    if not config.get("harness", {}).get("enabled") or isinstance(backend, NodeHarness):
        return backend
    return NodeHarness(backend)


def _source_snapshot(worktree):
    try:
        return source_snapshot(worktree)
    except SourceLimitExceeded as exc:
        raise CandidateRejected("Development source snapshot exceeds one MiB") from exc


def _episode_deadline(context, budget):
    # All local work shares the original mission deadline and confirmation reserve.
    deadline = generation_deadline(context, budget["generation_seconds"])
    if deadline is not None:
        deadline = min(deadline, search_deadline(
            context["deadline"], budget["confirmation_seconds"]))
    return deadline


def _duplicate_feedback(tree_hash, duplicate_of):
    outcome = {
        "status": "duplicate_candidate",
        "correct": False,
        "tree_hash": tree_hash,
        "duplicate_of": duplicate_of,
        "reason": f"Same source/tree as {duplicate_of}; propose a distinct transformation",
    }
    diagnostics = [{
        "path": "node-harness/deduplication",
        "text": (
            f"Duplicate candidate detected (identical to {duplicate_of}). "
            "Modify src/ with a materially distinct optimization."
        ),
        "truncated": False,
    }]
    return outcome, diagnostics


class NodeHarness:
    """Repair failed development proposals using only measured compiler/checker feedback.

    A first passing development check ends the local episode. Optimization and
    branch selection continue through TreeQuest; this does not hide a second
    optimizer inside a vertex or choose a transformation for the model.
    """

    def __init__(self, backend):
        self.backend = backend

    def generate(self, mission, context, config, root):
        episode = _Episode(self.backend, mission, context, config, root)
        episode.persist("started")
        try:
            return episode.run()
        except CandidateRejected as exc:
            return episode.stop(str(exc), False, rejected=True)
        except BudgetExhausted as exc:
            return episode.stop(str(exc), False)
        except (InfrastructureError, OSError, ValueError) as exc:
            return episode.stop(f"Development harness failed: {exc}", True)
        finally:
            verify_protected(episode.root / "trusted", episode.manifest)


class _Episode:
    """State of one generate call; one NodeHarness serves concurrent missions and stores none."""

    def __init__(self, backend, mission, context, config, root):
        self.root, self.worktree = Path(root), Path(mission.worktree)
        self.backend, self.mission, self.context, self.config = backend, mission, context, config
        self.settings = config["harness"]
        self.attempts = self.settings["max_attempts"]
        self.ceiling = self.settings["call_token_ceiling"]
        self.reservation = config["budget"]["mission_tokens"]
        self.observe_only = unlimited_tokens(config)
        if not self.observe_only and self.reservation < self.attempts * self.ceiling:
            raise InfrastructureError("Reserve every possible harness call before admitting a node")
        self.deadline = _episode_deadline(context, config["budget"])
        self.journal = self.root / "logs" / mission.id / "node-harness.json"
        if self.journal.exists():
            raise InfrastructureError("This harness episode already started; never replay model calls")
        self.manifest = protected_manifest(self.root / "trusted")
        self.history, self.total = [], 0
        self.seen: dict[str, str] = {}
        self.bounded, self.unknown = False, False
        self.last = Generated()
        self.source_ids, self.source_commits = list(mission.sources), list(mission.source_commits)
        self.reader = None
        self.memory = copy.deepcopy(context.get("memory", {}))
        self.memory_cfg = memory_settings(config)
        self.read_limit = self.memory_cfg["reads_per_mission"] if active(config) else 0
        self.reads, self.proposals = 0, 0

    def persist(self, state):
        mission = self.mission
        atomic_json(self.journal, {
            "schema": "hpc-forest-node-harness-v1", "mission_id": mission.id,
            "tree_id": mission.tree_id, "parent_id": mission.parent_id,
            "delegation_parent": mission.delegation_parent,
            "state": state, "reserved_tokens": self.reservation,
            "known_or_bounded_tokens": self.total,
            "unknown_usage": self.unknown, "attempts": self.history,
            "development_checks": self.checks(),
            "outer_tree_reward_assigned": False, "holdout_access": False,
        })

    def checks(self):
        return sum("development_outcome" in h for h in self.history)

    def result(self):
        self.persist("finished")
        history, last = self.history, self.last
        return Generated(None if self.unknown else self.total,
            {"backend": "node-harness", "llm_calls": sum(
                h.get("llm_calls", 0) for h in history),
             "harness_attempts": len(history),
             "development_evaluations": self.checks(),
             "attempt_usage": [h.get("generation_usage", {}) for h in history],
             "journal": str(self.journal),
             "automatic_measured_feedback_only": not bool(self.reader or self.memory),
             "research_enabled": bool(self.reader),
             "research_actions": sum("research_results" in h for h in history),
             **({"memory_reads": self.reads, "source_attempts": self.proposals}
                if self.memory else {}),
             "observed_tokens": self.total,
             "token_accounting": "unknown" if self.unknown
             else "upper_bound" if self.bounded else "exact",
             "contract_rejected": last.usage.get("contract_rejected", False)},
            last.error, last.infrastructure_error, self.bounded)

    def stop(self, error, infrastructure, *, rejected=False):
        self.last.error, self.last.infrastructure_error = error, infrastructure
        if rejected:
            self.last.usage["contract_rejected"] = True
        return self.result()

    def run(self):
        if self.mission.role == "G" and not self.context.get("sources"):
            self.last = Generated(0, {"llm_calls": 0}, error=NO_INTEGRATION_SOURCES)
            return self.result()
        self.open_research()
        for number in range(1, self.attempts + self.read_limit + 1):
            if self.proposals >= self.attempts or self.out_of_time():
                break
            if not self.attempt(number):
                break
        return self.result()

    def out_of_time(self):
        if not expired(self.deadline):
            return False
        if not self.history:
            self.last = Generated(0, error="No development time remains")
        return True

    def attempt(self, number):
        """One model call and its feedback; False ends the episode."""
        self.guard()
        before = self.snapshot()
        child = self.child(number)
        context, config = self.call_inputs(number)
        record = self.claim(number, child, before)
        if not self.call(child, context, config, record):
            return False
        self.settle(record)
        verify_protected(self.root / "trusted", self.manifest)
        self.guard()
        if self.last.infrastructure_error or (self.unknown and not self.observe_only):
            return False
        if self.last.error:
            record["state"] = "generation_failed"
            return True
        if self.memory and (request := self.last.usage.get("memory_request")):
            self.read_memory(record, request, before)
            return True
        if self.reader and (request := self.last.usage.get("research_request")):
            self.read_documents(record, request, number, before)
            return True
        return not self.develop(record, child, number)

    def open_research(self):
        if self.settings.get("research", {}).get("enabled"):
            if not getattr(self.backend, "supports_harness_research", False):
                raise InfrastructureError("This backend has no structured documentation action")
            self.reader = DocumentationReader(
                self.settings["research"], self.journal.parent / "research", self.deadline)

    def guard(self):
        assert_allowed_changes(self.worktree)
        if git(self.worktree, "rev-parse", "HEAD") != self.mission.base_commit:
            raise CandidateRejected("A model changed the mission's Git parent")

    def snapshot(self):
        return digest(_source_snapshot(self.worktree))

    def child(self, number):
        child = copy.deepcopy(self.mission)
        child.id = f"{self.mission.id}-h{number:02d}"
        child.sources, child.source_commits = list(self.source_ids), list(self.source_commits)
        return child

    def call_inputs(self, number):
        config, context = copy.deepcopy(self.config), copy.deepcopy(self.context)
        config["budget"]["mission_tokens"] = None if self.observe_only else self.ceiling
        if self.deadline is not None:
            config["budget"]["generation_seconds"] = max(0.001, self.deadline - time.time())
        context["deadline"] = self.deadline
        context["generation_deadline"] = self.deadline
        context["remaining_tokens"] = None if self.observe_only else min(
            self.reservation - self.total, self.context.get("remaining_tokens", self.reservation))
        if self.memory:
            context["memory"] = {**self.memory, "remaining_reads": self.read_limit - self.reads}
        context.setdefault("automatic_observations", {})["node_development"] = self.feedback(number)
        if self.reader:
            context["node_research"] = self.reader.capabilities()
        return context, config

    def feedback(self, number):
        return {
            "attempt": number, "remaining_attempts": self.attempts - self.proposals,
            "previous_attempts": (
                bounded_history(self.history, self.memory_cfg["context_characters"])
                if self.memory else copy.deepcopy(self.history)),
            "confirmation_data_available": False,
        }

    def claim(self, number, child, before):
        record = {"attempt": number, "generation_id": child.id,
                  "state": "model_call_claimed", "llm_calls": 1,
                  "source_digest_before_call": before}
        self.history.append(record)
        self.proposals += 1
        self.persist("model_call_claimed")
        return record

    def call(self, child, context, config, record):
        try:
            self.last = self.backend.generate(child, context, config, self.root)
        except Exception as exc:
            # The service may have accepted the call. Never invent exact usage.
            self.charge_ceiling()
            record.update(state="generation_interrupted", error=type(exc).__name__)
            self.last = Generated(error="Model interface interrupted; inspect generation logs",
                                  infrastructure_error=True)
            return False
        return True

    def settle(self, record):
        last = self.last
        record["generation_usage"] = copy.deepcopy(last.usage)
        calls = last.usage.get("llm_calls", 1)
        record["llm_calls"] = calls if type(calls) is int and calls >= 0 else 1
        record["generation_error"] = last.error
        if error := self.charge(last):
            last.error, last.infrastructure_error = error, True
        record["tokens"] = last.tokens
        self.persist("generation_complete")

    def charge(self, generated):
        tokens = generated.tokens
        if tokens is None:
            self.unknown = True
            return None if self.observe_only else "Model usage is unknown"
        if type(tokens) is not int or tokens < 0:
            self.charge_ceiling()
            return None if self.observe_only else "Invalid model usage"
        if self.observe_only and generated.tokens_upper_bound:
            # A historical reservation is not a bound on an uncapped call.
            self.unknown = True
            return None
        self.total += tokens
        self.bounded |= generated.tokens_upper_bound
        if not self.observe_only and tokens > self.ceiling:
            return "Model exceeded its call reservation"
        return None

    def charge_ceiling(self):
        if self.observe_only:
            self.unknown = True
        else:
            self.total += self.ceiling
            self.bounded = True

    def read_memory(self, record, request, before):
        if self.snapshot() != before:
            raise CandidateRejected("A memory action changed source files")
        if self.reads >= self.read_limit:
            raise CandidateRejected("Memory read allowance exhausted")
        self.reads += 1
        self.proposals -= 1
        with MemoryReader(self.root, self.mission, self.config,
                          self.context["protocol_id"]) as memory_reader:
            try:
                page = memory_reader.read(request)
            except CandidateRejected as exc:
                page = {"error": str(exc), "evidence_ids": []}
        record.update(state="memory_read", memory_result=page)
        memory = self.memory
        memory["evidence_ids"] = list(dict.fromkeys(
            [*memory.get("evidence_ids", []), *evidence_ids(page)]))
        memory["last_read"] = page
        atomic_json(self.journal.parent / f"memory-read-{self.reads:02d}.json",
                    {"request": request, "result": page})
        self.last.error = "Memory read ended without a subsequent source proposal"
        self.persist("memory_read")

    def read_documents(self, record, request, number, before):
        if self.snapshot() != before:
            raise CandidateRejected("A documentation action changed source files")
        record["research_results"] = self.reader.read(request, number)
        record["state"] = "documentation_read"
        # A read is not a candidate and cannot receive an outer reward.
        self.last.error = "Documentation action ended without a subsequent source proposal"
        self.persist(record["state"])

    def develop(self, record, child, number):
        # Retain only metadata which a normal generation backend is allowed to change.
        for name in ("hypothesis", "transformations", "sources", "source_commits"):
            setattr(self.mission, name, copy.deepcopy(getattr(child, name)))
        files = _source_snapshot(self.worktree)
        if enabled(self.config):
            record["proposal"] = {
                "hypothesis": child.hypothesis, "transformations": child.transformations}
        record["source_digest"] = digest(files)
        atomic_json(self.journal.parent / f"harness-source-{number:02d}.json", files)
        tree_hash = worktree_tree_hash(self.worktree)
        duplicate_of = self.duplicate(record["source_digest"], tree_hash)
        self.seen.setdefault(record["source_digest"], child.id)
        if duplicate_of:
            record["development_outcome"], record["measured_diagnostics"] = _duplicate_feedback(
                tree_hash, duplicate_of)
            record["state"] = "development_failed"
            self.persist(record["state"])
            return False
        outcome = self.precheck(child, number)
        self.diagnose(record, outcome)
        self.persist(record["state"])
        return bool(outcome.correct)

    def duplicate(self, source_digest, tree_hash):
        duplicate_of = self.seen.get(source_digest)
        if not duplicate_of and (self.root / "registry.sqlite3").is_file():
            cache_key = evaluation_cache_key(tree_hash, self.context["protocol_id"],
                                             self.mission.epoch)
            db = Registry(self.root / "registry.sqlite3")
            try:
                cached = db.cached(cache_key)
            finally:
                db.close()
            if cached:
                duplicate_of = cached["experiment_id"]
        return duplicate_of

    def precheck(self, child, number):
        # The development checker sees a private source snapshot, never the mutable
        # candidate directory or a confirmation phase. Its score is never backpropagated.
        probe = self.root / "harness-probes" / self.mission.id / f"attempt-{number:02d}"
        probe.parent.mkdir(parents=True, exist_ok=True)
        commit = initialize_source(self.worktree, probe)
        evaluator = create_evaluator(
            self.root, self.config, self.manifest, self.context["protocol_id"], self.deadline)
        return evaluator.precheck(child.id, self.mission.epoch, probe, commit)

    def diagnose(self, record, outcome):
        data = asdict(outcome)
        data.pop("score", None)
        data.pop("mean_seconds", None)
        record["development_outcome"] = data
        record["measured_diagnostics"] = []
        for name in outcome.logs[:2]:
            path = Path(name)
            if path.is_file() and path.resolve().is_relative_to(self.root.resolve()):
                raw = path.read_bytes()
                record["measured_diagnostics"].append({
                    "path": str(path.relative_to(self.root)),
                    "text": raw[:4000].decode("utf8", errors="replace"),
                    "truncated": len(raw) > 4000,
                })
        record["state"] = "development_passed" if outcome.correct else "development_failed"
