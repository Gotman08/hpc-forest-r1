"""La proposition de contrat faite à l'import doit être enregistrable telle quelle."""
from __future__ import annotations

import pytest

from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.projects import infer_contract, validate_contract

SOURCE = b"int f(void){return 0;}\n"


def saved(files):
    proposal = infer_contract(files)
    return validate_contract(proposal | {"test_command": "bash tests/check.sh",
                                         "benchmark_command": "./prog 10",
                                         "expected_result": "identique"})


def test_test_sources_stay_out_of_the_proposed_scope():
    files = [("Makefile", b"prog:\n"), ("main.c", SOURCE), ("kernel.c", SOURCE),
             ("tests/reference.c", SOURCE), ("validation/oracle.c", SOURCE)]
    # The root Makefile is proposed too: the protected build accepts only flag changes to it.
    assert infer_contract(files)["editable_paths"] == ["Makefile", "main.c", "kernel.c"]
    assert saved(files)["editable_paths"] == ["Makefile", "main.c", "kernel.c"]


def test_a_source_folder_is_proposed_whole_and_its_tests_stay_protected():
    from hpc_forest.webapp.runner_support import editable_files

    clean = [("src/a.c", SOURCE), ("src/a.h", SOURCE), ("tests/t.c", SOURCE)]
    assert infer_contract(clean)["editable_paths"] == ["src/"]
    mixed = [("src/a.c", SOURCE), ("src/tests/t.c", SOURCE), ("src/CMakeLists.txt", b""), ("src/table.dat", b"")]
    assert infer_contract(mixed)["editable_paths"] == ["src/"]
    contract = saved(mixed)
    assert contract["editable_paths"] == ["src"]
    # The folder selects its sources and build files; its tests and data stay protected.
    assert editable_files({"contract": contract, "files": [{"path": name} for name, _ in mixed]}) == [
        "src/a.c", "src/CMakeLists.txt"]


def test_a_test_path_is_still_refused_when_chosen_explicitly():
    proposal = infer_contract([("main.c", SOURCE), ("tests/t.c", SOURCE)])
    with pytest.raises(AppError, match="protégés"):
        validate_contract(proposal | {"editable_paths": ["main.c", "Tests/t.c"]})


def test_the_proposal_states_the_output_check_and_the_measure_names_the_executable():
    proposal = infer_contract([("Makefile", b"prog:\n"), ("main.c", SOURCE)])
    assert "identique à celle du code d'origine" in proposal["expected_result"]
    for command in ("prog 10", "make run"):
        with pytest.raises(AppError, match="commencer par votre exécutable"):
            validate_contract(proposal | {"benchmark_command": command})
    assert validate_contract(proposal | {"benchmark_command": ""})["benchmark_command"] == ""
