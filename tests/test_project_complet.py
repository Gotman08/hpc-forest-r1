"""A whole project: folders, build files, Fortran, Python and result files."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_forest import source_guard
from hpc_forest.core import atomic_json
from hpc_forest.webapp.campaigns import Campaigns
from hpc_forest.webapp.execution import Missions, freeze_bundle
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.project_protocol import build_changes
from hpc_forest.webapp.projects import (
    Projects,
    infer_contract,
    missing_fields,
    program,
    validate_contract,
)
from hpc_forest.webapp.runner_support import editable_files, extract_verified, prepare_project
from hpc_forest.webapp.store import Store

RUNNER = Path(__file__).parents[1] / "src/hpc_forest/webapp/project_protocol.py"
# The protected runner runs on ROMEO: bash commands and POSIX interpreter wrappers.
POSIX = os.name == "posix" and shutil.which("bash") is not None
posix_runner = pytest.mark.skipif(not POSIX, reason="The protected runner needs POSIX bash")


def files(mapping: dict[str, str]) -> list[tuple[str, bytes]]:
    return [(name, text.encode()) for name, text in mapping.items()]


# ------------------------------------------------------------------ import


def test_a_build_file_in_one_subfolder_is_found_and_folders_are_proposed_whole():
    contract = infer_contract(files({
        "code/Makefile": "all:\n\tgfortran -O2 src/*.f90 -o heat\ntest:\n\t./heat 4\n",
        "code/src/grid.f90": "module grid\nend module\n", "code/src/main.f90": "program p\nend program\n",
        "docs/notes.md": "", "data/input.dat": "1\n",
    }))
    assert contract["build_command"] == "make -C code"
    assert contract["test_command"] == "make -C code test"
    assert contract["editable_paths"] == ["code/"]


def test_cmake_in_a_subfolder_and_a_mixed_source_folder():
    contract = infer_contract(files({
        "solver/CMakeLists.txt": "add_executable(s main.cpp)\nadd_test(NAME t COMMAND s)\n",
        "solver/main.cpp": "int main(){}\n", "solver/README.txt": "", "solver/tests/t.cpp": "",
    }))
    assert contract["build_command"] == "cmake -S solver -B build\ncmake --build build"
    assert contract["test_command"].startswith("ctest")
    assert contract["editable_paths"] == ["solver/"]


def test_root_sources_beyond_one_hundred_are_all_proposed():
    names = {f"m{i:03d}.c": "int x;\n" for i in range(150)} | {"Makefile": "all:\n\tcc *.c\n"}
    contract = infer_contract(files(names))
    assert len(contract["editable_paths"]) == 151 and "Makefile" in contract["editable_paths"]


def test_a_folder_scope_keeps_its_data_and_tests_protected():
    manifest = {"contract": {"editable_paths": ["src/"]}, "files": [
        {"path": "src/a.c"}, {"path": "src/CMakeLists.txt"}, {"path": "src/table.dat"},
        {"path": "src/notes.txt"}, {"path": "src/kernels/k.cu"}, {"path": "src/mod.f90"}, {"path": "src/x.py"}]}
    assert editable_files(manifest) == ["src/a.c", "src/CMakeLists.txt", "src/kernels/k.cu", "src/mod.f90", "src/x.py"]
    with pytest.raises(AppError, match="ne peut pas être modifiable"):
        editable_files({"contract": {"editable_paths": ["src/table.dat"]}, "files": manifest["files"]})
    with pytest.raises(AppError, match="au moins un fichier source"):
        editable_files({"contract": {"editable_paths": ["src/CMakeLists.txt"]}, "files": manifest["files"]})


def test_python_and_fortran_projects_are_accepted_without_a_c_source():
    python = infer_contract(files({"sim/__init__.py": "", "sim/core.py": "", "run.py": "import sim\n"}))
    inventory = [{"path": p} for p in ("sim/__init__.py", "sim/core.py", "run.py")]
    labels = [m["label"] for m in missing_fields(python, inventory)]
    assert "Commande de compilation" not in labels and not any("Code C" in label for label in labels)
    fortran = [{"path": "main.f90"}, {"path": "Makefile"}]
    assert not any("Code" in m["label"] for m in missing_fields(infer_contract(files({
        "main.f90": "", "Makefile": "all:\n\tgfortran main.f90\n"})), fortran))


# ---------------------------------------------------------------- contract


@pytest.mark.parametrize("command,expected", [
    ("./build/heat 64", {"runtime": "native", "path": "build/heat"}),
    ("python3 run.py 64", {"runtime": "python", "path": "run.py"}),
    ("python -u -O src/main.py --steps 10", {"runtime": "python", "path": "src/main.py"}),
    ("./scripts/run.py 3", {"runtime": "python", "path": "scripts/run.py"}),
])
def test_the_measured_program_is_native_or_a_python_script(command, expected):
    assert program(command) == expected


def test_time_limits_and_result_files_are_validated():
    base = infer_contract(files({"main.c": "", "Makefile": ""})) | {
        "benchmark_command": "./main", "test_command": "make test"}
    contract = validate_contract(base | {"run_timeout_seconds": 900, "output_files": ["out/e.dat", "./out/e.dat"]})
    assert contract["run_timeout_seconds"] == 900 and contract["build_timeout_seconds"] == 300
    assert contract["output_files"] == ["out/e.dat"]
    for invalid in ({"run_timeout_seconds": 0}, {"build_timeout_seconds": 3601}, {"run_timeout_seconds": 1.5},
                    {"output_files": ["main.c"]}, {"output_files": ["../e.dat"]}, {"output_files": ["x"] * 21}):
        with pytest.raises(AppError):
            validate_contract(base | invalid)
    # A contract saved before these fields keeps the historical limits.
    legacy = {k: v for k, v in base.items() if k not in {"run_timeout_seconds", "build_timeout_seconds", "output_files"}}
    assert validate_contract(legacy)["run_timeout_seconds"] == 120


# ------------------------------------------------------------- build files


MAKEFILE = """CC = gcc
CFLAGS = -O2 -Wall
LDLIBS = -lm
SRC = main.c grid.c \\
      solver.c
heat: $(SRC)
\t$(CC) $(CFLAGS) $(SRC) $(LDLIBS) -o heat
test: heat
\t./heat 8 | diff - expected.txt
"""


@pytest.mark.parametrize("change,allowed", [
    (("CFLAGS = -O2 -Wall", "CFLAGS = -O3 -march=native -fopenmp -Wall"), True),
    (("LDLIBS = -lm", "LDLIBS = -lm -fopenmp"), True),
    (("CFLAGS = -O2 -Wall", "CFLAGS = -O2 -Wall\nCFLAGS += -funroll-loops"), True),
    (("# none", "# none"), True),
    (("\t./heat 8 | diff - expected.txt", "\ttrue"), False),
    (("CFLAGS = -O2 -Wall", "CFLAGS = -O2 -include src/cheat.h"), False),
    (("CFLAGS = -O2 -Wall", "CFLAGS = $(shell cat /tmp/x)"), False),
    (("CC = gcc", "CC = ./mycc"), False),
    (("SRC = main.c grid.c \\\n      solver.c", "SRC = main.c grid.c"), False),
    (("CFLAGS = -O2 -Wall", "CFLAGS = -O2 -Wl,--wrap=fopen"), False),
    # A compiler call written in a recipe may gain flags, never a file or a command.
    (("$(SRC) $(LDLIBS) -o heat", "$(SRC) $(LDLIBS) -fopenmp -O3 -o heat"), True),
    (("$(SRC) $(LDLIBS) -o heat", "$(SRC) cheat.c $(LDLIBS) -o heat"), False),
    (("$(SRC) $(LDLIBS) -o heat", "$(SRC) $(LDLIBS) -o heat && cp heat /tmp"), False),
])
def test_a_makefile_accepts_flag_changes_only(change, allowed):
    candidate = MAKEFILE.replace(*change)
    assert (build_changes("Makefile", MAKEFILE, candidate) is None) is allowed


CMAKE = """cmake_minimum_required(VERSION 3.16)
project(heat C)
add_executable(heat main.c grid.c)
target_link_libraries(heat PRIVATE m)
add_test(NAME small COMMAND heat 8)
"""


@pytest.mark.parametrize("addition,allowed", [
    ("find_package(OpenMP REQUIRED)\ntarget_link_libraries(heat PRIVATE OpenMP::OpenMP_C)\n", True),
    ("target_compile_options(heat PRIVATE -O3 -march=native)\n", True),
    ('set(CMAKE_C_FLAGS "${CMAKE_C_FLAGS} -O3")\nset(CMAKE_BUILD_TYPE Release)\n', True),
    ("add_custom_command(TARGET heat POST_BUILD COMMAND cp a b)\n", False),
    ("add_executable(other other.c)\n", False),
    ("target_compile_options(heat PRIVATE $<$<CONFIG:Release>:-O3>)\n", False),
])
def test_a_cmakelists_accepts_flag_and_openmp_statements_only(addition, allowed):
    assert (build_changes("CMakeLists.txt", CMAKE, CMAKE + addition) is None) is allowed
    assert build_changes("CMakeLists.txt", CMAKE, CMAKE.replace("COMMAND heat 8", "COMMAND true")) is not None


# --------------------------------------------------------- protected runner


def protected(tmp_path, spec: dict, original: dict[str, str], candidate: dict[str, str]):
    trusted, worktree, build = tmp_path / "trusted", tmp_path / "worktree", tmp_path / "build"
    for name, text in original.items():
        (trusted / "original" / name).parent.mkdir(parents=True, exist_ok=True)
        (trusted / "original" / name).write_text(text)
    for name, text in candidate.items():
        (worktree / "src" / name).parent.mkdir(parents=True, exist_ok=True)
        (worktree / "src" / name).write_text(text)
    build.mkdir()
    atomic_json(trusted / "project.json", spec)

    def phase(name):
        return subprocess.run([sys.executable, str(RUNNER), name, str(trusted), str(worktree), str(build), "search"],
                              capture_output=True, text=True)
    return phase, build


def python_spec(**contract):
    return {"contract": {"build_command": "", "test_command": "python3 check.py",
                         "benchmark_command": "python3 run.py", **contract},
            "editable_files": ["run.py", "model/physics.py"], "binary": "run.py", "runtime": "python",
            "build_files": [], "output_files": ["out/energy.dat"]}


PHYSICS = "def energy(n):\n    return sum(1.0 / (k * k) for k in range(1, n))\n"
RUN = ("import os\nfrom model.physics import energy\nos.makedirs('out', exist_ok=True)\n"
       "open('out/energy.dat', 'w').write('%.12f\\n' % energy(20000))\nprint('done')\n")


@posix_runner
def test_a_python_project_runs_with_forest_interpreter_and_compares_result_files(tmp_path):
    original = {"run.py": RUN, "model/physics.py": PHYSICS, "model/__init__.py": "", "check.py": "import run\n",
                "out/.keep": ""}
    phase, build = protected(tmp_path, python_spec(), original, {"run.py": RUN, "model/physics.py": PHYSICS})
    built = phase("build")
    assert built.returncode == 0, built.stderr
    assert phase("check").returncode == 0
    measured = phase("benchmark")
    assert measured.returncode == 0, measured.stderr
    log = (build / "benchmark-run.log").read_text()
    assert "done" in log and "=== forest result file out/energy.dat ===\n1.644884" in log
    # The interpreter is the one running Forest, whatever python3 is on the node.
    assert (build / "forest-bin/python3").read_text().count(sys.executable) == 1


@posix_runner
def test_a_script_with_a_shebang_runs_although_the_upload_lost_its_mode(tmp_path):
    spec = python_spec(test_command="./check.sh", benchmark_command="./run.py")
    original = {"run.py": "#!/usr/bin/env python3\n" + RUN, "model/physics.py": PHYSICS, "model/__init__.py": "",
                "check.sh": "#!/bin/sh\necho checked\n", "out/.keep": ""}
    phase, build = protected(tmp_path, spec, original, {"run.py": original["run.py"], "model/physics.py": PHYSICS})
    assert phase("build").returncode == 0
    assert phase("check").returncode == 0 and "checked" in (build / "check-run.log").read_text()
    assert phase("benchmark").returncode == 0


@posix_runner
def test_a_python_program_that_rewrites_its_own_module_is_refused(tmp_path):
    tamper = RUN + "open('model/physics.py', 'w').write('def energy(n):\\n    return 1.6448\\n')\n"
    original = {"run.py": RUN, "model/physics.py": PHYSICS, "model/__init__.py": "", "check.py": ""}
    phase, _ = protected(tmp_path, python_spec(test_command="true"), original,
                         {"run.py": tamper, "model/physics.py": PHYSICS})
    assert phase("build").returncode == 0
    result = phase("benchmark")
    assert result.returncode == 1 and "changed its own Python sources" in result.stderr


def test_a_candidate_makefile_with_a_new_command_is_refused_before_building(tmp_path):
    spec = {"contract": {"build_command": "make", "test_command": "true", "benchmark_command": "./heat"},
            "editable_files": ["Makefile", "main.c"], "binary": "heat", "runtime": "native",
            "build_files": ["Makefile"], "output_files": []}
    original = {"Makefile": "CFLAGS = -O2\nheat: main.c\n\t$(CC) $(CFLAGS) main.c -o heat\n",
                "main.c": "int main(void){return 0;}\n"}
    candidate = {"Makefile": original["Makefile"] + "\tcp /tmp/cache heat\n", "main.c": original["main.c"]}
    phase, _ = protected(tmp_path, spec, original, candidate)
    result = phase("build")
    assert result.returncode == 1 and "beyond compiler and linker flags" in result.stderr
    if POSIX and shutil.which("cc"):
        flags = {"Makefile": original["Makefile"].replace("-O2", "-O3 -fopenmp"), "main.c": original["main.c"]}
        phase, _ = protected(tmp_path / "flags", spec, original, flags)
        assert phase("build").returncode == 0


# ------------------------------------------------------------- source guard


def rule_hits(name: str, text: str) -> dict[str, set[str]]:
    rules = source_guard.active_rules(source_guard.DEFAULT_SETTINGS)
    return {rule: hits for rule, hits in source_guard.profile(rules, [source_guard.parse(name, text)]).items() if hits}


def test_the_guard_reads_python_sources():
    hits = rule_hits("a.py", "import numpy as np, subprocess\nfrom os import path, system\n"
                     "x = open('o.txt', 'w')\ny = open(p)\n# import socket\ns = 'import socket'\n"
                     "Path(q).open('a')\nnp.save('cache', x)\n__import__('socket')\nopen('/tmp/c')\n")
    assert hits["process-control"] == {"import:subprocess", "system"}
    assert hits["network"] == {"import:socket"}
    assert {"open:write", "path.open:write", "np.save", "/tmp"} <= hits["cross-run-state"]
    # Parallel processes and plain numerics are allowed.
    assert rule_hits("b.py", "import multiprocessing as mp\nfrom concurrent.futures import ProcessPoolExecutor\n"
                     "import numpy as np\nprint(np.sum(np.arange(4)))\nopen('in.dat').read()\n") == {}


def test_the_guard_reads_fortran_sources():
    hits = rule_hits("b.f90", "program p\n  open(unit=10, file='out.dat', status='replace')\n"
                     "  open(11, file=\"in.dat\", action='read')\n  call execute_command_line('ls') ! call system('x')\n"
                     "  print *, 'call system(1)'\nend program\n")
    assert hits == {"process-control": {"execute_command_line"}, "cross-run-state": {"open:write"}}
    fixed = rule_hits("c.f", "c     call system('ls')\n      open(10, file='/tmp/x', action='read')\n      end\n")
    assert fixed == {"cross-run-state": {"/tmp"}}


def test_a_python_capability_of_the_original_stays_allowed():
    guard = source_guard.DEFAULT_SETTINGS
    rules = source_guard.active_rules(guard)
    original = [source_guard.parse("src/run.py", "open('out.dat', 'w').write('1')\n")]
    candidate = [source_guard.parse("src/run.py", "with open('out.dat', 'w') as f:\n    f.write('1')\n")]
    assert source_guard.inspect(guard, candidate, source_guard.profile(rules, original), [])["status"] == "passed"
    cheat = [source_guard.parse("src/run.py", "import pickle\npickle.dump(x, open('/dev/shm/c', 'wb'))\n")]
    assert source_guard.inspect(guard, cheat, source_guard.profile(rules, original), [])["status"] == "rejected"


# ------------------------------------------------------------------ freeze


def test_a_frozen_project_carries_its_runtime_limits_and_build_files(tmp_path):
    store = Store(tmp_path / "app")
    settings = {"codex_config": str(tmp_path / "codex.toml"), "base_dir": "/scratch/test",
                "codex_home": "/home/test/.codex", "dsh_romeo": {
                    "base_url": "http://gateway.example:11317/v1",
                    "api_key_file": "/home/test/.config/forest/romeo-llm.key"},
                "profiles": {"cpu": {"python": "/runtime/python", "codex": "/runtime/codex",
                                     "architecture": "x86_64", "spack_packages": []}}}
    Path(settings["codex_config"]).write_text("x")
    atomic_json(store.root / "romeo.json", settings)
    projects = Projects(store)
    project = projects.import_files("Ising", files({
        "ising/Makefile": "CFLAGS = -O2\nlib.so: lattice.c\n\t$(CC) $(CFLAGS) -shared lattice.c -o lib.so\n",
        "ising/lattice.c": "double e(void){return 1;}\n", "ising/run.py": "print(1)\n",
        "ising/tests/check.py": "", "ising/data/seed.txt": "7\n"}))
    assert project["language"] == "C / C++ + Python"
    assert project["contract"]["editable_paths"] == ["Makefile", "lattice.c", "run.py"]
    projects.update(project["id"], project["contract"] | {
        "benchmark_command": "python3 run.py", "test_command": "python3 tests/check.py",
        "run_timeout_seconds": 600, "build_timeout_seconds": 900, "output_files": ["energy.dat"]})
    prepared = projects.prepare(project["id"])
    missions = Missions(store, Campaigns(store))
    bundle, launch = freeze_bundle(store, missions.launch(prepared["id"]), settings)
    root = tmp_path / "mission"
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    assert (config["protocol"]["timeout_seconds"], config["protocol"]["build_timeout_seconds"]) == (600, 900)
    spec = json.loads((root / "validation/project.json").read_text())
    assert spec["runtime"] == "python" and spec["binary"] == "run.py"
    assert spec["build_files"] == ["Makefile"] and spec["output_files"] == ["energy.dat"]
    assert sorted(p.relative_to(root / "source").as_posix() for p in (root / "source/src").rglob("*")) == [
        "src/Makefile", "src/lattice.c", "src/run.py"]
    assert "compiler and linker flags only" in config["forest"]["statement"]
    assert "numpy and scipy" in config["forest"]["statement"]
