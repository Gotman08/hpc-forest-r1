"""Source, backup, diagnostic and project paths refuse symbolic links and Windows junctions."""
import os
from pathlib import Path

import pytest

from hpc_forest.core import ForestError, InfrastructureError
from hpc_forest.diagnostics import files_under
from hpc_forest.diagnostics_contract import owned
from hpc_forest.storage.backups import backup_application
from hpc_forest.storage.files import extended_path, is_link
from hpc_forest.support.sources import source_snapshot
from hpc_forest.webapp.paths import AppError, contained
from hpc_forest.webapp.store import Store


def link(target: Path, path: Path) -> None:
    """A directory junction on Windows (no privilege needed), a symbolic link elsewhere."""
    if os.name != "nt":
        path.symlink_to(target, target_is_directory=True)
        return
    if not hasattr(Path, "is_junction"):
        pytest.skip("Python before 3.12 cannot recognize Windows junctions")
    import _winapi

    _winapi.CreateJunction(str(target), str(path))


def test_is_link_names_links_and_junctions_but_not_their_targets(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    link(target, tmp_path / "alias")
    assert is_link(tmp_path / "alias") and is_link(extended_path(tmp_path / "alias"))
    assert not is_link(target) and not is_link(tmp_path / "missing")
    original, marked = Path.is_symlink, tmp_path / "marked"
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == marked or original(path))
    assert is_link(marked)


def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "private.c").write_text("outside the allowed root")
    return folder


@pytest.mark.parametrize("linked", ["src", "src/linked"])
def test_source_snapshot_refuses_a_linked_directory(tmp_path, linked):
    (tmp_path / Path(linked).parent).mkdir(exist_ok=True)
    link(outside(tmp_path), tmp_path / linked)
    with pytest.raises(InfrastructureError, match="^Source links are not allowed$"):
        source_snapshot(tmp_path)


def test_backup_refuses_a_linked_directory_beyond_the_extended_prefix(tmp_path):
    source = tmp_path / "app"
    Store(source)
    link(outside(tmp_path), source / "missions")
    with pytest.raises(ForestError) as caught:
        backup_application(source, tmp_path / "backup")
    assert str(caught.value) == "Backup refuses links: " + str(source.resolve() / "missions")


def test_diagnostic_files_skip_linked_directories(tmp_path):
    root = tmp_path / "collection"
    root.mkdir()
    (root / "kept.txt").write_text("collected")
    link(outside(tmp_path), root / "linked")
    assert [path.name for path in files_under(root)] == ["kept.txt"]


def test_diagnostic_and_project_paths_refuse_links_that_stay_inside_the_root(tmp_path):
    root = tmp_path / "root"
    (root / "real").mkdir(parents=True)
    link(root / "real", root / "alias")
    assert owned(root, "real/evidence.json") == root / "real/evidence.json"
    with pytest.raises(ValueError, match="^Diagnostic links are forbidden$"):
        owned(root, "alias/evidence.json")
    assert contained(root, "real/evidence.json") == root / "real/evidence.json"
    with pytest.raises(AppError, match="^Les liens symboliques ne sont pas pris en charge[.]$"):
        contained(root, "alias/evidence.json")
