import hashlib
import json
import math
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_forest import codex_mailbox
from hpc_forest.codex_mailbox import (
    TOKEN_CEILING,
    settle_response,
    settle_unavailable,
    unavailable_usage,
)
from hpc_forest.config import validate
from hpc_forest.core import (
    CandidateRejected,
    ForestError,
    InfrastructureError,
    baseline_experiment,
    evaluation_cache_key,
    mission_parent,
    mission_provenance,
    text_digest,
)
from hpc_forest.integration_contract import selection_messages
from hpc_forest.memory.contract import ID_LENGTH, LESSON_SCHEMA, READ_SCHEMA, id_list
from hpc_forest.mother import PLANNING_SOURCE_CHARACTERS, plan_for
from hpc_forest.ollama_backend import OllamaBackend
from hpc_forest.search.diagnostics import diagnostics, trial_generator
from hpc_forest.support.budgets import (
    OBSERVE_TOKENS,
    generation_deadline,
    pipeline_complete,
    search_deadline,
)
from hpc_forest.support.sources import MAX_SOURCE_BYTES, SourceLimitExceeded, source_snapshot
from hpc_forest.support.validation import (
    positive_number,
    require_finite_number,
    require_integer,
    unique_ids,
)


def test_source_snapshot_is_ordered_bounded_and_preserves_contents(tmp_path):
    source = tmp_path / "src"
    (source / "nested").mkdir(parents=True)
    (source / "z.c").write_bytes(b"one\r\ntwo\r\n")
    (source / "nested" / "a.c").write_text("é", encoding="utf-8")
    (tmp_path / "private.txt").write_text("outside source")
    files = source_snapshot(tmp_path)
    assert list(files) == ["src/nested/a.c", "src/z.c"]
    assert files["src/z.c"] == "one\r\ntwo\r\n"
    assert files["src/nested/a.c"] == "é"


def test_snapshot_limits_count_bytes_and_characters_separately(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.c").write_text("éé", encoding="utf-8")
    assert source_snapshot(tmp_path, max_bytes=4, max_characters=2)["src/main.c"] == "éé"
    with pytest.raises(SourceLimitExceeded):
        source_snapshot(tmp_path, max_bytes=3)
    with pytest.raises(SourceLimitExceeded):
        source_snapshot(tmp_path, max_characters=1)
    assert (tmp_path / "src" / "main.c").read_bytes() == "éé".encode()


def test_snapshot_character_limit_is_cumulative_across_files(tmp_path):
    (tmp_path / "src").mkdir()
    for name in ["a.c", "b.c"]:
        (tmp_path / "src" / name).write_text("123")
    with pytest.raises(SourceLimitExceeded):
        source_snapshot(tmp_path, max_characters=5)


def test_snapshot_decoding_policy_is_explicit(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.c").write_bytes(b"\xff")
    with pytest.raises(UnicodeDecodeError):
        source_snapshot(tmp_path)
    assert source_snapshot(tmp_path, errors="replace")["src/main.c"] == "\ufffd"


def test_snapshot_rejects_missing_source_directory(tmp_path):
    with pytest.raises(InfrastructureError, match="does not exist"):
        source_snapshot(tmp_path)


@pytest.mark.parametrize("linked_path", ["src", "src/main.c"])
def test_source_link_is_refused_before_it_can_supply_context(tmp_path, monkeypatch, linked_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.c").write_text("source")
    original = Path.is_symlink
    linked = tmp_path / linked_path
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == linked or original(path))
    with pytest.raises(InfrastructureError, match="links"):
        source_snapshot(tmp_path)


@pytest.mark.parametrize("value", [-1, True, False, 1.5, math.nan, "1", None])
def test_integer_validation_rejects_invalid_accounting_values(value):
    with pytest.raises(ForestError):
        require_integer(value, "tokens")


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, True, "1", None, 10**400])
def test_nonfinite_and_ambiguous_numbers_are_rejected(value):
    with pytest.raises(ForestError):
        require_finite_number(value, "duration")


@pytest.mark.parametrize("value,rule,accepted", [
    ([], {}, True), (["a", "b"], {}, True), (["x" * 160], {}, True), ([str(i) for i in range(6)], {}, True),
    (None, {}, False), ("ab", {}, False), (("a",), {}, False), ({"a": 1}, {}, False),
    ([1], {}, False), ([None], {}, False), ([True], {}, False), ([b"a"], {}, False),
    ([["x"]], {}, False), (["a", ["x"]], {}, False),  # unhashable: rejected before set(), never raised
    ([""], {}, False), (["x" * 161], {}, False), (["a", "a"], {}, False),
    ([str(i) for i in range(7)], {}, False), (["a"] * 7, {}, False),
    ([], {"minimum": 1}, False), (["a"], {"minimum": 1}, True),
    (["a"], {"allowed": set()}, False), ([], {"allowed": set()}, True),  # an empty allowance is real
    ([], {"allowed": set(), "minimum": 1}, False), (["a"], {"allowed": {"a"}, "minimum": 1}, True),
    (["b"], {"allowed": {"a"}}, False), ([["x"]], {"allowed": {"a"}}, False),
    (["a", "a"], {"allowed": {"a"}}, False), ([1], {"allowed": {1}}, False),
    (["", "x" * 161], {"allowed": {"", "x" * 161}}, True),  # membership replaces the length rule
])
def test_evidence_id_lists_are_bounded_distinct_strings(value, rule, accepted):
    if "allowed" not in rule:
        rule = {**rule, "max_length": ID_LENGTH}
    assert unique_ids(value, 6, **rule) is accepted


def test_evidence_id_lists_need_an_allowance_or_a_length():
    with pytest.raises(TypeError):
        unique_ids(["a"], 6)
    with pytest.raises(TypeError, match="'>' not supported"):
        unique_ids(["a"], None, max_length=ID_LENGTH)


def test_evidence_id_schemas_keep_their_prompt_key_order(config):
    item = {"type": "string", "maxLength": 160}
    listed = {"type": "array", "maxItems": 6, "uniqueItems": True, "items": item}
    lesson = {"type": "array", "minItems": 1, "maxItems": 6, "uniqueItems": True, "items": item}
    config["memory"] = {"sources_per_integration": 3}
    selection = selection_messages({"assembly_selection": {}, "memory": {}}, config)["schema"]["properties"]
    for schema, expected in ((id_list(6), listed), (READ_SCHEMA["properties"]["ids"], listed),
                             (id_list(6, minimum=1), lesson), (LESSON_SCHEMA["properties"]["evidence_ids"], lesson),
                             (selection["source_ids"], {**listed, "maxItems": 3}), (selection["idea_ids"], listed)):
        assert schema == expected and list(schema) == list(expected) and list(schema["items"]) == list(item)
    assert selection["base_id"] == item and ID_LENGTH == 160
    first, second = id_list(6), id_list(6)
    assert first is not second and first["items"] is not second["items"]


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("budget", "wall_seconds", math.nan),
        ("budget", "generation_seconds", math.inf),
        ("budget", "search_slots", True),
        ("budget", "infrastructure_retries", False),
        ("protocol", "timeout_seconds", math.inf),
        ("protocol", "repetitions", True),
        ("protocol", "warmups", False),
        ("schedule", "cycles", True),
    ],
)
def test_config_rejects_values_that_could_bypass_limits(config, section, key, value):
    config[section][key] = value
    with pytest.raises(ForestError):
        validate(config)


@pytest.mark.parametrize("roles", [["AB"], [""], [None], "ABC"])
def test_config_accepts_only_individual_role_names(config, roles):
    config["roles"] = roles
    with pytest.raises(ForestError):
        validate(config)


@pytest.mark.parametrize("tokens", [-1, True, 1.5])
def test_invalid_reservation_does_not_change_registry(db, tokens):
    before = db.costs()
    with pytest.raises(ForestError):
        db.reserve("search", "invalid", tokens)
    assert db.costs() == before


def test_unknown_budget_phase_is_refused_without_writes(db):
    with pytest.raises(ForestError, match="phase"):
        db.reserve("other", "invalid")
    assert not db.rows("SELECT * FROM slots")


@pytest.mark.parametrize("tokens", [-1, True, 1.5])
def test_invalid_settlement_keeps_original_reservation(db, tokens):
    slot = db.reserve("search", "source", 70)
    before = db.costs()
    with pytest.raises(ForestError):
        db.settle_tokens(slot, tokens)
    assert db.costs() == before


def test_unknown_slot_cannot_silently_lose_usage(db):
    with pytest.raises(ForestError, match="unknown"):
        db.settle_tokens("missing", 42)
    assert not db.rows("SELECT * FROM slots")


def test_deadlines_keep_campaign_search_and_queue_limits():
    context = {"deadline": 1000, "generation_deadline": search_deadline(1000, 120)}
    assert generation_deadline(context) == 880
    assert generation_deadline(context, 600, now=500) == 880
    assert generation_deadline(context, 100, now=500) == 600
    assert generation_deadline({"deadline": 1000}, 600, now=500) == 1000
    assert generation_deadline({"deadline": 1000, "generation_deadline": 1200}) == 1000


@pytest.mark.parametrize("postprocess", [None, {}, {"mission_id": "G1"}, {"status": "running"},
                                         {"status": "complete"}])
@pytest.mark.parametrize("final_g", [None, {}, {"status": None}, {"status": "pending"},
                                     {"status": "confirmed"}, {"status": "rejected"}])
def test_a_pipeline_completes_with_its_final_assembly_and_a_final_g_verdict(postprocess, final_g):
    expected = postprocess == {"status": "complete"} and final_g in (
        {"status": "confirmed"}, {"status": "rejected"})
    assert pipeline_complete(postprocess, final_g) is expected


def test_pipeline_complete_reads_the_final_g_only_after_a_complete_assembly():
    # Like the three copies it replaced, a malformed record raises instead of reading as incomplete.
    assert pipeline_complete({"status": "running"}, ["not a record"]) is False
    with pytest.raises(AttributeError):
        pipeline_complete({"status": "complete"}, ["not a record"])
    with pytest.raises(AttributeError):
        pipeline_complete("complete", None)
    with pytest.raises(TypeError, match="unhashable"):
        pipeline_complete({"status": "complete"}, {"status": ["confirmed"]})


@pytest.fixture
def mother_setup(tmp_path, db):
    worktree = tmp_path / "tree"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "main.c").write_text("int main(void) { return 0; }\n")
    controller = SimpleNamespace(
        db=db, root=tmp_path / "campaign", statement="official facts",
        config={"codex": {"session_id": "a" * 32, "model": "fixture", "reasoning_effort": "max",
                          "mailbox_dir": str(tmp_path / "mailbox")}},
    )
    mission = SimpleNamespace(worktree=str(worktree), epoch=1)
    context = {"deadline": time.time() + 600, "generation_deadline": time.time() + 300}
    return controller, mission, context


def test_mother_phases_are_cached_and_accounted_without_replaying_calls(mother_setup, db, monkeypatch):
    controller, mission, context = mother_setup
    requests = []

    def publish(_channel, request):
        requests.append(request)
        return "a" * 64

    def response(_channel, _request, _sha):
        return {
            "usage": {"token_accounting": "exact", "tokens": 17, "llm_calls": 1},
            "data": dict.fromkeys(["analysis", "A", "B", "C", "G"], "bounded plan"),
        }

    monkeypatch.setattr("hpc_forest.mother.mailbox.publish_request", publish)
    monkeypatch.setattr("hpc_forest.mother.mailbox.wait_response", response)
    for phase in ["preparation", "synthesis"]:
        first = plan_for(controller, mission, context, phase)
        second = plan_for(controller, mission, context, phase)
        assert first == second and first["status"] == "complete"
    assert len(requests) == 2
    assert db.costs()["tokens_used"] == db.costs()["exact_tokens_used"] == 34
    assert db.costs()["tokens_reserved"] == 0


def test_mother_source_limit_releases_reservation_without_call(mother_setup, db, monkeypatch):
    controller, mission, context = mother_setup
    (Path(mission.worktree) / "src" / "main.c").write_text("x" * (PLANNING_SOURCE_CHARACTERS + 1))
    monkeypatch.setattr(
        "hpc_forest.mother.mailbox.publish_request",
        lambda *_: pytest.fail("Oversized source must not reach the model transport"),
    )
    result = plan_for(controller, mission, context, "preparation")
    assert result["status"] == "not_invoked_source_limit"
    assert result["model_calls"] == 0
    assert db.costs()["tokens_used"] == db.costs()["tokens_reserved"] == 0


def test_mother_accepts_complete_source_above_former_limit(mother_setup, monkeypatch):
    controller, mission, context = mother_setup
    source = "/*" + "x" * 33487 + "*/\nint main(void) { return 0; }\n"
    (Path(mission.worktree) / "src" / "main.c").write_bytes(source.encode())
    requests = []
    monkeypatch.setattr("hpc_forest.mother.mailbox.publish_request",
                        lambda _channel, request: requests.append(request) or "a" * 64)
    monkeypatch.setattr("hpc_forest.mother.mailbox.wait_response", lambda *_: {
        "usage": {"token_accounting": "exact", "tokens": 17, "llm_calls": 1},
        "data": dict.fromkeys(["analysis", "A", "B", "C", "G"], "bounded plan"),
    })
    assert plan_for(controller, mission, context, "preparation")["status"] == "complete"
    assert len(requests) == 1
    data = json.loads(requests[0]["messages"][1]["content"])
    assert data["current_sources_as_data"]["src/main.c"] == source


def slot_usage(db, slot):
    row = db.one("SELECT tokens_used, usage_known, tokens_reserved FROM slots WHERE id=?", (slot,))
    return row["tokens_used"], row["usage_known"], row["tokens_reserved"]


@pytest.mark.parametrize("unlimited,usage,charged,known", [
    (False, {"token_accounting": "exact", "tokens": 17, "observed_tokens": 5}, 17, 1),
    (False, {"token_accounting": "exact", "tokens": TOKEN_CEILING}, TOKEN_CEILING, 1),
    (False, {"token_accounting": "exact", "tokens": TOKEN_CEILING + 1}, TOKEN_CEILING, 2),
    (False, {"token_accounting": "upper_bound", "tokens": 17}, TOKEN_CEILING, 2),
    (False, {}, TOKEN_CEILING, 2),
    (True, {"token_accounting": "exact", "tokens": TOKEN_CEILING + 1}, TOKEN_CEILING + 1, 1),
    (True, {"token_accounting": "unknown", "tokens": None, "observed_tokens": 40}, 40, 0),
])
def test_mother_mailbox_usage_is_exact_only_within_its_contract(db, unlimited, usage, charged, known):
    slot = db.reserve("search", "mother:preparation", 0 if unlimited else TOKEN_CEILING)
    request = {"token_policy": OBSERVE_TOKENS} if unlimited else {}
    config = {"budget": {"tokens": None}} if unlimited else {}  # No budget key: a limited quota.
    response = {"usage": usage, "data": {}}
    settled, exact = settle_response(db, slot, request, response, config)
    assert settled == usage and (settled is usage or not usage) and exact is (known == 1)
    assert slot_usage(db, slot) == (charged, known, 0)


def test_mother_mailbox_ceiling_and_fallback_are_read_when_charging(db, monkeypatch):
    monkeypatch.setattr(codex_mailbox, "TOKEN_CEILING", 20)
    slot = db.reserve("search", "mother:preparation", 20)
    response = {"usage": {"token_accounting": "exact", "tokens": 21}}
    assert settle_response(db, slot, {}, response, {}) == (response["usage"], False)
    assert slot_usage(db, slot) == (20, 2, 0)
    monkeypatch.setattr(codex_mailbox, "unavailable_usage", lambda request: {
        "tokens": 7, "token_accounting": "upper_bound", "exact_tokens": None, "llm_calls": 1})
    slot = db.reserve("search", "mother:synthesis", 20)
    assert settle_unavailable(db, slot, {})["tokens"] == 7 and slot_usage(db, slot) == (7, 2, 0)


@pytest.mark.parametrize("observe", [False, True])
def test_interrupted_mother_call_is_charged_once_without_a_replay(db, observe):
    request = {"token_policy": OBSERVE_TOKENS} if observe else {}
    slot = db.reserve("search", "mother:preparation", 0 if observe else TOKEN_CEILING)
    assert settle_unavailable(db, slot, request) == unavailable_usage(request)
    assert slot_usage(db, slot) == ((0, 0, 0) if observe else (TOKEN_CEILING, 2, 0))


def test_evaluation_payload_reads_one_experiment_phase(db):
    search = {"correct": True, "mean_seconds": 2.0}
    confirmation = {"correct": True, "mean_seconds": 1.5}
    db.record_evaluation("baseline-e1", 1, "search", search)
    db.record_evaluation("baseline-e1", 1, "confirmation", confirmation)
    db.record_evaluation("empty", 1, "search", {})
    assert db.evaluation_payload("baseline-e1") == search
    assert db.evaluation_payload("baseline-e1", "confirmation") == confirmation
    assert db.evaluation_payload("baseline-e1", "postprocess") is None
    assert db.evaluation_payload("empty") == {}  # Found though falsy: callers test `is None`.
    assert db.evaluation_payload("missing") is None


def completed_trial(db, identity, role, tree_hash, seconds, correct=True):
    outcome = {"correct": correct, "mean_seconds": seconds, "tree_hash": tree_hash}
    with db.connection:
        db.connection.execute("INSERT OR IGNORE INTO slots(id,phase,purpose,tokens_reserved,"
                              "created) VALUES('s','search','x',0,0)")
        db.connection.execute("INSERT OR IGNORE INTO trees(id,epoch,role,checkpoint,sha256,"
                              "version) VALUES(?,1,?,x'00','s','v')", (role, role))
        db.connection.execute("INSERT INTO trials VALUES(?,?,?,1,?,'s',?,x'00','completed',?,?)", (
            identity, role, identity, role, json.dumps({"id": identity, "role": role}),
            json.dumps(outcome), time.time()))


def test_distinct_archive_keeps_the_fastest_program_of_each_tree(db):
    for identity, role, tree, seconds in [("a", "T1", "x", 3.0), ("b", "T1", "x", 1.0),
                                          ("c", "T2", "x", 2.0), ("d", "T2", "y", 0.5)]:
        completed_trial(db, identity, role, tree, seconds)
    completed_trial(db, "e", "T1", "z", 0.1, correct=False)
    assert [r["id"] for r in db.archive(1)] == ["d", "b", "c", "a"]
    assert [r["id"] for r in db.distinct_archive(1)] == ["d", "b"]
    assert [r["id"] for r in db.distinct_archive(1, "T2")] == ["d", "c"]
    assert db.distinct_archive(2) == []


def test_distinct_archive_calls_an_instance_patched_archive_positionally(db, monkeypatch):
    calls = []
    rows = [{"id": "a", "tree_hash": "x"}, {"id": "b", "tree_hash": "y"},
            {"id": "c", "tree_hash": "x"}]
    monkeypatch.setattr(db, "archive", lambda *args: calls.append(args) or rows)
    assert db.distinct_archive(1) == rows[:2] and db.distinct_archive(1, "T1") == rows[:2]
    assert calls == [(1,), (1, "T1")]


def test_baseline_sources_keep_their_two_record_shapes():
    from hpc_forest import completion, integration_policy

    epoch = {"id": 2, "base_commit": "base"}
    baseline = {"mean_seconds": 1.5, "commit": "measured", "correct": True}
    source = completion._baseline_source(epoch, baseline)
    assert list(source.items()) == [
        ("id", "baseline-e2"), ("role", "baseline"), ("commit", "base"), ("transformations", {}),
        ("mean_seconds", 1.5), ("baseline", True)]
    # The assembly reference spreads the whole measured outcome, whose commit wins, and has no flag.
    original = integration_policy._original(epoch, baseline)
    assert list(original.items()) == [
        ("id", "baseline-e2"), ("role", "baseline"), ("commit", "measured"),
        ("transformations", {}), ("mean_seconds", 1.5), ("correct", True)]
    again = completion._baseline_source(epoch, baseline)
    assert again["transformations"] is not source["transformations"]


def test_a_recorded_baseline_is_reused_or_refused_without_a_reservation(db):
    from hpc_forest.controller import Controller

    controller = SimpleNamespace(db=db)
    db.record_evaluation("baseline-e1", 1, "search", {"correct": True, "mean_seconds": 2.0})
    assert Controller._baseline(controller, {"id": 1}) == {"correct": True, "mean_seconds": 2.0}
    db.record_evaluation("baseline-e2", 2, "search", {"correct": False, "mean_seconds": None})
    with pytest.raises(ForestError, match="^Baseline failed validation; inspect evidence"):
        Controller._baseline(controller, {"id": 2})
    assert db.costs()["slots"] == 0


def seed_trial(db, outcome, **mission):
    completed_trial(db, "s1", "T1", "x", outcome["mean_seconds"])
    with db.connection:  # A seed also needs a commit, a score and the mission ordinal.
        db.connection.execute("UPDATE trials SET result=?,mission=? WHERE id='s1'", (
            json.dumps(outcome), json.dumps({"id": "s1", "role": "T1", **mission})))


@pytest.mark.parametrize("seconds", [True, 0, -1.5, math.inf, math.nan, "2", None, 10**400])
def test_a_seed_needs_a_positive_finite_measurement(db, seconds):
    from hpc_forest.active_state import measured_source

    outcome = {"correct": True, "commit": "c", "score": 1.0, "mean_seconds": seconds}
    seed_trial(db, outcome, ordinal=1)
    if seconds == 10**400:  # The old predicate let the overflow escape; so does positive_number.
        with pytest.raises(OverflowError):
            measured_source(db, 1, "s1")
        return
    message = "^A seed requires a correct measured final program: s1$"
    with pytest.raises(InfrastructureError, match=message):
        measured_source(db, 1, "s1")


def test_a_seed_keeps_its_measured_outcome(db):
    from hpc_forest.active_state import measured_source

    outcome = {"correct": True, "commit": "c", "score": 1.0, "mean_seconds": 1.5}
    seed_trial(db, outcome, ordinal=3, transformations={"a": 1})
    assert measured_source(db, 1, "s1") == {
        **outcome, "id": "s1", "role": "T1", "transformations": {"a": 1}, "ordinal": 3}


def test_expired_local_generation_never_contacts_metadata_or_model(tmp_path, config, monkeypatch):
    monkeypatch.setattr(
        "hpc_forest.ollama_backend.resolve_model",
        lambda *_: pytest.fail("Expired generation must not contact the local engine"),
    )
    result = OllamaBackend().generate(
        SimpleNamespace(role="A"),
        {"deadline": time.time() + 60, "generation_deadline": time.time() - 1},
        config, tmp_path,
    )
    assert result.tokens == 0 and result.usage["llm_calls"] == 0


def test_spreadsheet_cells_never_start_a_formula():
    from hpc_forest.support.spreadsheet import inert, inert_row

    for text in ('=HYPERLINK("x")', "+1", "-2", "@SUM(A1)", "\tcmd", "\rcmd"):
        assert inert(text) == "'" + text
    row = {"reason": "=danger", "score": -0.5, "note": "measured"}
    assert inert_row(row) == {"reason": "'=danger", "score": -0.5, "note": "measured"}


def test_text_digest_hashes_the_utf8_bytes_of_text():
    assert text_digest("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert text_digest("é") == "4a99557e4033c3539de2eb65472017cad5f9557f7a0625a09f1c3f6e2ba69c4c"
    text = "naïve 日本 \U0001f600"
    assert text_digest(text) == hashlib.sha256(text.encode("utf-8")).hexdigest() == (
        "cb7466fa2ca9c9fb4599eab0f98177aa4ee729b159f8ee138963189cdb4cffe8")
    with pytest.raises(UnicodeEncodeError):
        text_digest("\ud800")


@pytest.mark.parametrize("arguments,text", [
    (("4b825dc6", "pé", 2), '{"epoch":2,"protocol":"pé","tree":"4b825dc6"}'),
    (("t", None, 1), '{"epoch":1,"protocol":null,"tree":"t"}'),
])
def test_the_evaluation_cache_key_hashes_sorted_compact_utf8_json(arguments, text):
    # Registries keep this key to recognise a duplicate program: never reformat it.
    assert evaluation_cache_key(*arguments) == hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("value,expected", [
    (1, True), (2**63, True), (0.5, True), (5e-324, True), (0, False), (0.0, False), (-0.0, False),
    (-1, False), (-0.5, False), (math.inf, False), (-math.inf, False), (math.nan, False),
    (True, False), (False, False), (None, False), ("1", False), ([1], False),
])
def test_positive_numbers_are_finite_ints_or_floats_above_zero(value, expected):
    assert positive_number(value) is expected


def test_positive_number_lets_the_overflow_of_a_huge_integer_escape():
    # The predicates it replaced raised here; finite_number rejects such a value instead.
    with pytest.raises(OverflowError):
        positive_number(10**400)


def test_mission_provenance_keeps_the_report_order_and_names_imports():
    mission = {"import_ids": ["i"], "advice_ids": ["a"], "control_decision_id": "d",
               "base_source_id": "s", "kind": "refinement", "role": "T1"}
    assert list(mission_provenance(mission).items()) == [
        ("kind", "refinement"), ("base_source_id", "s"), ("control_decision_id", "d"),
        ("advice_ids", ["a"]), ("authorized_import_ids", ["i"])]
    assert mission_provenance({}) == {"kind": "research", "base_source_id": None,
                                      "control_decision_id": None, "advice_ids": [],
                                      "authorized_import_ids": []}


def test_a_trial_starts_from_its_parent_its_base_source_or_the_epoch_baseline():
    assert baseline_experiment(3) == "baseline-e3"  # Persisted in registries: never reformat.
    # The snapshot's epoch is read only when the trial names no parent or base source.
    assert mission_parent({"parent_id": "p", "base_source_id": "s"}, {}) == "p"
    assert mission_parent({"parent_id": None, "base_source_id": "s"}, {}) == "s"
    assert mission_parent({"parent_id": "", "base_source_id": ""}, {"epoch": 3}) == "baseline-e3"
    assert mission_parent({}, {"epoch": 3}) == "baseline-e3"
    with pytest.raises(KeyError):
        mission_parent({}, {})
    with pytest.raises(AttributeError):  # The mission is read first, as before.
        mission_parent(["p"], {})


def test_trial_generator_is_the_trial_model_or_the_campaign_codex_identity():
    codex = {"model": "m", "reasoning_effort": "e"}
    config = {"backend": "codex", "codex": codex}
    assert trial_generator(config, {"generator": {"model": "g"}}) == {"model": "g"}
    assert trial_generator(config, {"generator": {}}) is codex
    assert trial_generator(config, {}) is codex
    assert trial_generator({"backend": "codex"}, {"generator": None}) == {}
    ollama = {"backend": "ollama", "codex": codex}
    assert trial_generator(ollama, {"generator": {"model": "g"}}) == {}
    assert trial_generator(ollama, None) == {}  # Other backends never read the mission.


def test_search_diagnostics_time_only_correct_positive_finite_trials(config):
    seconds = [0.5, 0.25, 0, -1.0, float("inf"), float("nan"), True, "0.1", None, 0.75]
    rows = [{"role": "T1", "tree_id": "t1", "mission": {}, "result": {"correct": True,
                                                                     "mean_seconds": value}}
            for value in seconds]
    rows.append({"role": "T1", "tree_id": "t1", "mission": {},
                 "result": {"correct": False, "mean_seconds": 0.1}})
    (group,) = diagnostics(config, rows)["models"]
    assert group["best_seconds"] == 0.25 and group["admitted"] == len(seconds) + 1
    rows = [{"role": "T1", "tree_id": "t1", "mission": {}, "result": {"correct": True,
                                                                     "mean_seconds": 0}}]
    assert diagnostics(config, rows)["models"][0]["best_seconds"] is None


def test_one_mib_bounds_proposals_and_snapshots_alike(tmp_path):
    from hpc_forest.proposal_contract import validate_files

    (tmp_path / "src").mkdir()
    data = {"hypothesis": "", "transformations": [], "sources_kept": [], "notes": "",
            "files": [{"path": "src/a.c", "content": "x" * MAX_SOURCE_BYTES}]}
    assert MAX_SOURCE_BYTES == 1024 * 1024 and len(validate_files(tmp_path, data, [])) == 1
    data["files"][0]["content"] += "x"
    with pytest.raises(CandidateRejected, match="^Source result exceeds one MiB$"):
        validate_files(tmp_path, data, [])
    (tmp_path / "src" / "a.c").write_bytes(b"x" * MAX_SOURCE_BYTES)
    assert len(source_snapshot(tmp_path)["src/a.c"]) == MAX_SOURCE_BYTES
    (tmp_path / "src" / "a.c").write_bytes(b"x" * (MAX_SOURCE_BYTES + 1))
    with pytest.raises(SourceLimitExceeded, match="bounded snapshot limit"):
        source_snapshot(tmp_path)
