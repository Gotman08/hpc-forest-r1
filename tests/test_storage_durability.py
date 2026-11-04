"""Crash boundaries, concurrent writers, backups and safe restoration."""
import json
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from hpc_forest.core import FileLock, ForestError, InfrastructureError, atomic_json, file_digest
from hpc_forest.maintenance import migrate_config
from hpc_forest.registry import Registry
from hpc_forest.storage.backups import backup_application, restore_application, verify_backup
from hpc_forest.storage.files import atomic_path, extended_path, plain_path
from hpc_forest.storage.sqlite import backup_database, transaction
from hpc_forest.webapp.paths import NotFound
from hpc_forest.webapp.store import Store


def test_failed_atomic_write_preserves_previous_file(tmp_path):
    path = tmp_path / "state.json"
    atomic_json(path, {"before": True})
    before = path.read_bytes()
    with pytest.raises(RuntimeError), atomic_path(path) as temporary:
        temporary.write_bytes(b"half a document")
        raise RuntimeError("process failed before publish")
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_concurrent_atomic_writes_publish_complete_documents(tmp_path):
    path = tmp_path / "state.json"
    values = [{"i": n, "padding": str(n) * 10000} for n in range(20)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda value: atomic_json(path, value), values))
    assert json.loads(path.read_text()) in values
    assert len(list(tmp_path.iterdir())) == 1


def test_concurrent_record_mutations_do_not_lose_fields(tmp_path):
    store = Store(tmp_path)
    record = store.create("mission", {"state": "planned"})
    def change(index):
        store.mutate(record["id"], lambda value: {**value, str(index): index}, kind="mission")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(change, range(40)))
    assert all(store.get(record["id"])[str(i)] == i for i in range(40))
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda _: store.transition(record["id"], "planned",
                                                         {"state": "submitting"}, kind="mission"), range(20)))
    assert claims.count(True) == 1


def test_transaction_commits_or_rolls_back_and_always_closes(tmp_path):
    path = tmp_path / "unit.sqlite3"
    with transaction(path, timeout=1) as db:
        db.execute("CREATE TABLE evidence(value)")
        db.execute("INSERT INTO evidence VALUES(1)")
        assert db.execute("SELECT value FROM evidence").fetchone() == (1,)
    with pytest.raises(RuntimeError, match="rolled back"), transaction(path, timeout=1) as db:
        db.execute("INSERT INTO evidence VALUES(2)")
        raise RuntimeError("rolled back")
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute("SELECT 1")
    with transaction(path, timeout=1, rows=True) as db:
        assert [row["value"] for row in db.execute("SELECT value FROM evidence")] == [1]


def test_record_claims_refuse_missing_records_without_writing(tmp_path):
    store = Store(tmp_path)
    record = store.create("mission", {"state": "planned"})
    for identifier, kind in (("missing", "mission"), (record["id"], "project")):
        with pytest.raises(NotFound) as caught:
            store.mutate(identifier, lambda value: pytest.fail("A missing record has no payload"), kind=kind)
        assert str(caught.value) == "Projet ou mission introuvable."
        with pytest.raises(NotFound) as caught:
            store.transition(identifier, "planned", {"state": "submitting"}, kind=kind)
        assert str(caught.value) == "Projet ou mission introuvable."
    assert store.get(record["id"]) == record


def test_refused_record_changes_roll_back_and_saved_ones_keep_their_text_form(tmp_path):
    store = Store(tmp_path)
    record = store.create("mission", {"state": "planned", "label": "é"})
    assert store.transition(record["id"], "running", {"state": "failed"}, kind="mission") is False
    with pytest.raises(ValueError, match="JSON compliant"):
        store.mutate(record["id"], lambda value: {**value, "speedup": math.nan}, kind="mission")

    def refuse(value):
        raise RuntimeError("change refused")
    with pytest.raises(RuntimeError, match="change refused"):
        store.mutate(record["id"], refuse, kind="mission")
    assert store.get(record["id"]) == record
    store.mutate(record["id"], lambda value: {**value, "label": "è"}, kind="mission")
    assert store.transition(record["id"], "planned", {"state": "submitting"}, kind="mission") is True
    db = sqlite3.connect(store.database)
    try:
        stored = db.execute("SELECT payload FROM records WHERE id=?", (record["id"],)).fetchone()
    finally:
        db.close()
    assert stored == ('{"state": "submitting", "label": "è"}',)


def test_transitions_keep_storing_the_non_finite_numbers_that_mutations_refuse(tmp_path):
    store = Store(tmp_path)
    record = store.create("mission", {"state": "planned"})
    changes = {"state": "running", "speedup": math.nan}
    assert store.transition(record["id"], "planned", changes, kind="mission") is True
    with store.connect() as db:
        stored = db.execute("SELECT payload FROM records").fetchone()[0]
    assert stored == '{"state": "running", "speedup": NaN}'
    assert math.isnan(store.get(record["id"])["speedup"])


def test_records_list_payload_fields_then_their_identity(tmp_path):
    store = Store(tmp_path)
    first = store.create("campaign", {"name": "first", "id": "spoofed", "kind": "other"})
    second = store.create("campaign", {"name": "second"}, identifier="fixed")
    assert list(first) == list(second) == ["name", "id", "kind", "created", "updated"]
    assert first["id"] != "spoofed" and first["kind"] == "campaign" and second["id"] == "fixed"
    with store.connect() as db:  # Newest first, whatever the clock resolution.
        db.execute("UPDATE records SET updated=? WHERE id=?", (second["updated"] + 1, first["id"]))
    assert store.list("campaign") == [store.get(first["id"]), second]
    assert [list(record) for record in store.list("campaign")] == [list(second)] * 2
    assert store.list("mission") == []


def test_record_connections_are_one_unit_of_work_with_named_rows(tmp_path, monkeypatch):
    calls, connect = [], sqlite3.connect

    def spy(*args, **options):
        calls.append((args, options))
        return connect(*args, **options)
    monkeypatch.setattr(sqlite3, "connect", spy)
    store = Store(tmp_path)
    assert calls == [((store.database,), {"timeout": 10})]
    with pytest.raises(RuntimeError, match="rolled back"), store.connect() as db:
        db.execute("INSERT INTO records VALUES('x','mission',0,0,'{}')")
        assert isinstance(db.execute("SELECT id FROM records").fetchone(), sqlite3.Row)
        raise RuntimeError("rolled back")
    with pytest.raises(sqlite3.ProgrammingError):
        db.execute("SELECT 1")
    assert store.list("mission") == []


def test_sqlite_backup_includes_uncheckpointed_wal(tmp_path):
    source = tmp_path / "source.sqlite3"
    db = sqlite3.connect(source)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE evidence(value TEXT)")
    db.execute("INSERT INTO evidence VALUES('measured')")
    db.commit()
    destination = tmp_path / "copy.sqlite3"
    backup_database(source, destination)
    with sqlite3.connect(destination) as copy:
        assert copy.execute("SELECT value FROM evidence").fetchall() == [("measured",)]
    db.close()


def test_legacy_registry_is_backed_up_before_schema_migration(tmp_path):
    path = tmp_path / "registry.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE slots(id TEXT PRIMARY KEY, phase TEXT, purpose TEXT, "
                   "tokens_reserved INTEGER, tokens_used INTEGER, usage_known INTEGER, created REAL)")
        db.execute("INSERT INTO slots VALUES('old','search','generation',0,17,1,1)")
    before = path.read_bytes()
    readonly = Registry(path, readonly=True)
    assert readonly.one("SELECT tokens_used FROM slots")["tokens_used"] == 17
    readonly.close()
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.before-*.sqlite3"))
    current = Registry(path)
    assert current.one("SELECT tokens_settled,tokens_used FROM slots") == {"tokens_settled": 1, "tokens_used": 17}
    current.close()
    backup, = tmp_path.glob("*.before-*.sqlite3")
    with sqlite3.connect(backup) as db:
        assert "tokens_settled" not in {row[1] for row in db.execute("PRAGMA table_info(slots)")}
        assert db.execute("SELECT tokens_used FROM slots").fetchone() == (17,)
    current = Registry(path)
    current.close()
    assert len(list(tmp_path.glob("*.before-*.sqlite3"))) == 1


def test_backup_restore_verifies_bytes_preserves_data_and_quarantines_submission(tmp_path):
    source = tmp_path / "app"
    store = Store(source)
    pending = store.create("mission", {"state": "planned", "prepared_id": "one"})
    completed = store.create("mission", {"state": "completed", "prepared_id": "two", "job_id": "123"})
    campaign = store.create("campaign", {"source_root": str(source / "missions/one/view")})
    external = store.create("campaign", {"source_root": str(tmp_path / "external")})
    (source / "original.tmp").write_bytes(b"preserve even a user temporary file")
    (source / "original.lock").write_bytes(b"preserve project lockfiles")
    backup, restored = tmp_path / "backup", tmp_path / "restored"
    with FileLock(source / "application.lock"), pytest.raises(InfrastructureError):
        backup_application(source, backup)
    backup_application(source, backup)
    before = file_digest(backup / "data/application.sqlite3")
    result = restore_application(backup, restored)
    assert result["quarantined_missions"] == [pending["id"]]
    assert file_digest(backup / "data/application.sqlite3") == before
    assert Store(restored).get(pending["id"])["state"] == "recovery_required"
    assert Store(restored).get(completed["id"])["job_id"] == "123"
    assert Store(restored).get(campaign["id"])["source_root"] == str(restored / "missions/one/view")
    assert Store(restored).get(external["id"])["source_root"] == str(tmp_path / "external")
    assert result["external_campaigns"] == [str(tmp_path / "external")]
    assert (restored / "original.tmp").read_bytes() == (source / "original.tmp").read_bytes()
    assert store.get(pending["id"])["state"] == "planned"
    with pytest.raises(ForestError):
        restore_application(backup, restored)
    (backup / "data/original.tmp").write_bytes(b"corrupted")
    with pytest.raises(ForestError, match="integrity"):
        verify_backup(backup)
    with pytest.raises(ForestError):
        restore_application(backup, tmp_path / "corrupt-restore")
    assert not (tmp_path / "corrupt-restore").exists()


def test_backup_keeps_files_beyond_max_path_and_relocates_extended_views(tmp_path):
    source = tmp_path / "app"
    store = Store(source)
    # The application records views installed beyond MAX_PATH with the \\?\ prefix.
    view = extended_path(source / "missions" / ("m" * 32) / ("view-" + "v" * 32))
    deep = view.joinpath(*[f"nested-evidence-{i:02d}" for i in range(12)], "evidence.json")
    deep.parent.mkdir(parents=True)
    deep.write_bytes(b"{}")
    assert len(str(plain_path(deep))) > 260
    campaign = store.create("campaign", {"source_root": str(view)})
    backup, restored = tmp_path / "backup", tmp_path / "restored"
    receipt = backup_application(source, backup)
    relative = plain_path(deep).relative_to(source.resolve()).as_posix()
    assert relative in receipt["files"] and receipt["external_campaigns"] == []
    restore_application(backup, restored)
    assert (extended_path(restored) / relative).read_bytes() == b"{}"
    moved = Store(restored).get(campaign["id"])["source_root"]
    assert plain_path(moved) == restored.resolve() / plain_path(view).relative_to(source.resolve())
    assert moved == str(extended_path(plain_path(moved)))


def test_restore_keeps_the_state_saved_by_an_earlier_quarantine(tmp_path):
    source = tmp_path / "app"
    mission = Store(source).create("mission", {"state": "recovery_required", "previous_state": "submitting"})
    backup_application(source, tmp_path / "backup")
    receipt = restore_application(tmp_path / "backup", tmp_path / "restored")
    restored = Store(tmp_path / "restored").get(mission["id"])
    assert receipt["quarantined_missions"] == [mission["id"]]
    assert restored["state"] == "recovery_required" and restored["previous_state"] == "submitting"


def test_explicit_config_migration_does_not_modify_source(tmp_path, config):
    source, destination = tmp_path / "old.json", tmp_path / "new.json"
    atomic_json(source, {**config, "advisor": {"enabled": True}, "advisor_runtime": {}})
    before = source.read_bytes()
    receipt = migrate_config(source, destination)
    assert receipt["removed_settings"] == ["advisor", "advisor_runtime"]
    assert "advisor" not in json.loads(destination.read_text())
    assert source.read_bytes() == before
    with pytest.raises(FileExistsError):
        migrate_config(source, destination)
