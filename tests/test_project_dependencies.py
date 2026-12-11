"""A project's external libraries, Python packages, new source files and MPI launch."""
from __future__ import annotations

import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from hpc_forest.core import InfrastructureError, atomic_json
from hpc_forest.gitops import git
from hpc_forest.webapp import libraries
from hpc_forest.webapp.campaigns import Campaigns
from hpc_forest.webapp.execution import Missions, freeze_bundle
from hpc_forest.webapp.paths import AppError
from hpc_forest.webapp.project_protocol import PROTECTED_PARTS, build_changes
from hpc_forest.webapp.projects import PROTECTED_PARTS as PROJECT_PROTECTED_PARTS
from hpc_forest.webapp.projects import Projects, infer_contract, program, validate_contract
from hpc_forest.webapp.runner_support import extract_verified, package_project, prepare_project
from hpc_forest.webapp.store import Store

RUNNER = Path(__file__).parents[1] / "src/hpc_forest/webapp/project_protocol.py"
POSIX = os.name == "posix" and shutil.which("bash") is not None
posix = pytest.mark.skipif(not POSIX, reason="The protected runner and Spack need POSIX bash")
compiler = pytest.mark.skipif(not POSIX or not shutil.which("cc"), reason="Needs POSIX bash and a C compiler")


def files(mapping: dict[str, str]) -> list[tuple[str, bytes]]:
    return [(name, text.encode()) for name, text in mapping.items()]


# ------------------------------------------------------------------ detection


def test_the_import_ticks_the_libraries_that_the_sources_name():
    found, packages = libraries.detect(files({
        "src/spectre.c": "#include <stdio.h>\n#include <fftw3.h>\n",
        "src/solve.f90": "program p\n  use, intrinsic :: iso_c_binding\n  use hdf5\n  include 'mpif.h'\nend\n",
        "Makefile": "LDLIBS = -lfftw3 -llapack -lm\n",
        "lin/CMakeLists.txt": "find_package(Eigen3 REQUIRED)\n",
        "lin/m.cpp": "#include <Eigen/Dense>\n"}))
    assert found == ["fftw", "blas-lapack", "hdf5", "eigen", "mpi"]
    assert packages == []


def test_python_imports_outside_the_project_and_numpy_become_pip_packages():
    found, packages = libraries.detect(files({
        "sim/run.py": "import os, sys\nimport numpy as np\nimport h5py\nfrom mesh import grid\n"
                      "from sklearn.linear_model import Ridge\nfrom mpi4py import MPI\nfrom . import local\n",
        "sim/mesh.py": "grid = 1\n", "sim/tools/__init__.py": "", "sim/other.py": "import tools\n"}))
    assert found == ["mpi"]
    assert packages == ["h5py", "mpi4py", "scikit-learn"]


def test_an_intrinsic_fortran_module_and_a_plain_c_project_need_nothing():
    assert libraries.detect(files({"a.f90": "use, intrinsic :: iso_fortran_env\nuse omp_lib\n",
                                   "b.c": "#include <math.h>\n#include \"mesh.h\"\n",
                                   "Makefile": "LDLIBS = -lm -fopenmp\n"})) == ([], [])


def test_the_inferred_contract_carries_the_detected_libraries():
    contract = infer_contract(files({"Makefile": "x: x.c\n\t$(CC) x.c -lgsl -o x\n", "x.c": "#include <gsl/gsl_sf.h>\n",
                                     "plot.py": "import numba\n"}))
    assert contract["libraries"] == ["gsl"] and contract["python_packages"] == ["numba"]


# ------------------------------------------------------------------ contract


def contract(**changes):
    value = infer_contract(files({"Makefile": "x: x.c\n\t$(CC) x.c -o x\n", "x.c": "int main(void){return 0;}\n"}))
    return validate_contract({**value, "benchmark_command": "./x", "test_command": "./x", **changes})


def test_libraries_and_packages_are_checked_when_saved():
    assert contract(libraries=["mpi", "fftw"])["libraries"] == ["fftw", "mpi"]
    assert contract(python_packages=["h5py", "numba==0.61.2", "pyFFTW>=0.13"])["python_packages"] == [
        "h5py", "numba==0.61.2", "pyFFTW>=0.13"]
    for bad in (["petsc"], "fftw", [1]):
        with pytest.raises(AppError, match="Bibliothèque inconnue"):
            contract(libraries=bad)
    for bad in ("h5py; rm -rf /", "--index-url=http://x", "git+https://x/y", "a b"):
        with pytest.raises(AppError, match="Paquet Python invalide"):
            contract(python_packages=[bad])
    with pytest.raises(AppError, match="déjà fourni"):
        contract(python_packages=["numpy==1.26"])


@pytest.mark.parametrize("command, expected", [
    ("mpirun -np 4 ./build/heat 100", {"runtime": "native", "path": "build/heat", "launcher": "mpirun", "ranks": 4}),
    ("mpiexec -n 2 --bind-to core python3 run.py", {"runtime": "python", "path": "run.py", "launcher": "mpirun",
                                                     "ranks": 2}),
])
def test_an_mpi_program_starts_with_mpirun(command, expected):
    assert program(command) == expected


@pytest.mark.parametrize("command, message", [
    ("srun -n 4 ./heat", "mpirun -np 4"), ("mpirun ./heat", "nombre de processus"),
    ("mpirun -np 4 -x SECRET ./heat", "non prise en charge"), ("mpirun -np 0 ./heat", "nombre de processus"),
    ("mpirun -np 4", "indiquez votre programme"),
])
def test_an_mpi_launch_forest_cannot_run_is_explained(command, message):
    with pytest.raises(AppError, match=message):
        program(command)


def test_mpirun_brings_the_mpi_library_and_a_holdout_may_change_its_input():
    value = contract(benchmark_command="mpirun -np 4 ./x 64", holdout_benchmark_command="mpirun -np 4 ./x 96")
    assert value["libraries"] == ["mpi"]


# ------------------------------------------------------------------ loading on the node


def fake_spack(folder: Path, prefixes: dict[str, Path]) -> Path:
    """spack load --sh --first NAME for prefixes laid out as Spack installs them."""
    cases = "".join(f"  {name}) echo 'export CMAKE_PREFIX_PATH={prefix}'\"${{CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}}\"';'"
                    f" ;;\n" for name, prefix in prefixes.items())
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "spack"
    script.write_text("#!/bin/sh\n[ \"$1 $2 $3\" = 'load --sh --first' ] || exit 2\ncase \"$4\" in\n" + cases
                      + "  *) echo \"==> Error: Spec '$4' matches no installed packages.\" >&2; exit 1 ;;\nesac\n")
    script.chmod(0o755)
    return folder


def mini_library(prefix: Path, name: str, header: str, symbol: str) -> None:
    (prefix / "include").mkdir(parents=True)
    (prefix / "lib").mkdir()
    (prefix / "include" / header).write_text(f"double {symbol}(double);\n")
    source = prefix / "mini.c"
    source.write_text(f"double {symbol}(double x){{return 2*x;}}\n")
    subprocess.run(["cc", "-shared", "-fPIC", str(source), "-o", str(prefix / "lib" / f"lib{name}.so")], check=True)


@compiler
def test_a_loaded_library_is_found_by_a_plain_makefile(tmp_path):
    prefix = tmp_path / "opt/fftw-3.3.10-abc"
    mini_library(prefix, "fftw3", "fftw3.h", "fftw_twice")
    bin_dir = fake_spack(tmp_path / "bin", {"fftw": prefix})
    environ = {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"], "HOME": str(tmp_path)}
    report = libraries.load_libraries(tmp_path, [{"name": "fftw", "spack": "fftw"}], environ)
    assert report == [{"name": "fftw", "spack": "fftw", "prefixes": [str(prefix)], "root_variable": "FFTW_ROOT"}]
    assert environ["FFTW_ROOT"] == str(prefix) and environ["CPATH"] == str(prefix / "include")
    assert environ["LIBRARY_PATH"] == environ["LD_LIBRARY_PATH"] == str(prefix / "lib")
    (tmp_path / "main.c").write_text('#include <fftw3.h>\n#include <stdio.h>\n'
                                     'int main(void){printf("%g\\n", fftw_twice(21));return 0;}\n')
    subprocess.run(["cc", "main.c", "-lfftw3", "-o", "main"], cwd=tmp_path, env=environ, check=True)
    assert subprocess.run(["./main"], cwd=tmp_path, env=environ, capture_output=True, text=True).stdout == "42\n"


@compiler
def test_openblas_answers_to_the_blas_and_lapack_names(tmp_path):
    prefix = tmp_path / "opt/openblas-0.3.29-xyz"
    mini_library(prefix, "openblas", "cblas.h", "ddot_twice")
    bin_dir = fake_spack(tmp_path / "bin", {"openblas": prefix})
    environ = {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}
    libraries.load_libraries(tmp_path, [{"name": "blas-lapack", "spack": "openblas"}], environ)
    assert (tmp_path / "forest-libraries/openblas/liblapack.so").resolve() == prefix / "lib/libopenblas.so"
    (tmp_path / "main.c").write_text("double ddot_twice(double);\nint main(void){return ddot_twice(1) == 2 ? 0 : 1;}\n")
    subprocess.run(["cc", "main.c", "-lblas", "-llapack", "-o", "main"], cwd=tmp_path, env=environ, check=True)
    assert subprocess.run(["./main"], cwd=tmp_path, env=environ).returncode == 0


@posix
def test_a_library_missing_on_romeo_stops_the_mission_with_its_name(tmp_path):
    environ = {"PATH": str(fake_spack(tmp_path / "bin", {})) + os.pathsep + os.environ["PATH"]}
    with pytest.raises(InfrastructureError, match=r"spack load hdf5@1\.14 \(==> Error: Spec 'hdf5@1\.14'"):
        libraries.load_libraries(tmp_path, [{"name": "hdf5", "spack": "hdf5@1.14"}], environ)
    with pytest.raises(InfrastructureError, match="Spack est introuvable"):
        libraries.load_libraries(tmp_path, [{"name": "hdf5", "spack": "hdf5"}], {"PATH": str(tmp_path / "none")})
    assert libraries.load_libraries(tmp_path, [], {}) == []


def test_a_profile_may_pin_the_spack_spec_of_a_library():
    assert libraries.specs(["fftw", "mpi"], {"library_specs": {"mpi": "openmpi@4.1.6 /abc"}}) == [
        {"name": "fftw", "spack": "fftw"}, {"name": "mpi", "spack": "openmpi@4.1.6 /abc"}]
    with pytest.raises(AppError, match="library_specs"):
        libraries.specs(["fftw"], {"library_specs": {"fftw": ""}})


def test_a_dependency_already_in_forest_python_is_not_shadowed(tmp_path):
    version = importlib.metadata.version("numpy")
    for name, release, module in (("numpy", version, "numpy"), ("tinyextra", "1.0", "tinyextra")):
        info = tmp_path / f"{name}-{release}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {release}\n")
        (tmp_path / module).mkdir()
        (tmp_path / module / "__init__.py").write_text("")
        (info / "RECORD").write_text(f"{module}/__init__.py,,\n{info.name}/METADATA,,\n{info.name}/RECORD,,\n"
                                     "../outside.txt,,\n")
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("kept")
    libraries._drop_provided(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tinyextra", "tinyextra-1.0.dist-info"]
    assert outside.read_text() == "kept"


# ------------------------------------------------------------------ new source files


def test_the_runner_keeps_the_projects_protected_folders():
    assert PROTECTED_PARTS == PROJECT_PROTECTED_PARTS


MAKEFILE = "SRC = main.c mesh.c\nOBJ = $(SRC:.c=.o)\nheat: $(OBJ)\n\t$(CC) $(CFLAGS) $(OBJ) -o heat\n"


@pytest.mark.parametrize("candidate, allowed", [
    (MAKEFILE.replace("mesh.c", "mesh.c fast.c"), True),
    (MAKEFILE + "SRC += fast.c\n", True),
    (MAKEFILE + "fast.o: fast.c mesh.h\n", True),
    (MAKEFILE.replace("$(OBJ) -o", "$(OBJ) fast.o -o"), True),
    (MAKEFILE.replace("mesh.c", "mesh.c other.c"), False),
    (MAKEFILE + "fast.o: fast.c\n\tcp /tmp/fast.o fast.o\n", False),
    (MAKEFILE.replace("main.c mesh.c", "fast.c mesh.c"), False),
    (MAKEFILE + "CC += fast.c\n", False),
])
def test_a_makefile_may_name_a_new_source_of_the_candidate(candidate, allowed):
    assert (build_changes("Makefile", MAKEFILE, candidate, ["fast.c"]) is None) is allowed


CMAKE = "cmake_minimum_required(VERSION 3.16)\nproject(p CXX)\nadd_executable(app src/main.cpp src/grid.cpp)\n"


@pytest.mark.parametrize("candidate, added, allowed", [
    (CMAKE.replace("src/grid.cpp", "src/grid.cpp src/simd.cpp"), ["src/simd.cpp"], True),
    (CMAKE + "target_sources(app PRIVATE src/simd.cpp)\n", ["src/simd.cpp"], True),
    (CMAKE.replace("src/grid.cpp", "src/grid.cpp src/simd.cpp"), [], False),
    (CMAKE + "target_sources(app PRIVATE src/simd.cpp)\nadd_custom_command(OUTPUT x COMMAND cp a b)\n",
     ["src/simd.cpp"], False),
    (CMAKE.replace("src/main.cpp ", ""), ["src/simd.cpp"], False),
])
def test_a_cmakelists_may_name_a_new_source_of_the_candidate(candidate, added, allowed):
    assert (build_changes("CMakeLists.txt", CMAKE, candidate, added) is None) is allowed


def protected(tmp_path, spec, original, candidate, env=None):
    trusted, worktree, build = tmp_path / "trusted", tmp_path / "worktree", tmp_path / "build"
    for root, mapping in ((trusted / "original", original), (worktree / "src", candidate)):
        for name, text in mapping.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
    build.mkdir()
    atomic_json(trusted / "project.json", spec)

    def phase(name):
        return subprocess.run([sys.executable, str(RUNNER), name, str(trusted), str(worktree), str(build), "search"],
                              capture_output=True, text=True, env=env)
    return phase


RULES = {"trees": ["model"], "folders": [""], "suffixes": [".c", ".py"], "max": 2}
PHYSICS = "def energy(n):\n    return sum(1.0 / (k * k) for k in range(1, n))\n"


def python_project(**spec):
    return {"contract": {"build_command": "", "test_command": "python3 run.py",
                         "benchmark_command": "python3 run.py"},
            "editable_files": ["run.py", "model/physics.py"], "binary": "run.py", "runtime": "python",
            "build_files": [], "output_files": [], "new_files": RULES, **spec}


@posix
def test_a_candidate_may_add_a_module_inside_an_editable_folder(tmp_path):
    original = {"run.py": "from model.physics import energy\nprint(energy(2000))\n", "model/physics.py": PHYSICS,
                "model/__init__.py": ""}
    candidate = {"run.py": original["run.py"], "model/physics.py": "from model.fast import energy\n",
                 "model/fast.py": PHYSICS}
    phase = protected(tmp_path, python_project(), original, candidate)
    assert phase("build").returncode == 0
    measured = phase("benchmark")
    assert measured.returncode == 0, measured.stderr


@pytest.mark.parametrize("name, content", [
    ("model/tests/test_fast.py", ""), ("model/table.dat", "1\n"), ("other/fast.py", ""),
    ("model/__init__.py", ""), ("model/Makefile", "all:\n"),
])
@posix
def test_a_new_file_outside_the_rules_is_refused(tmp_path, name, content):
    original = {"run.py": "print(1)\n", "model/physics.py": PHYSICS, "model/__init__.py": "", "other/x.txt": ""}
    candidate = {"run.py": "print(1)\n", "model/physics.py": PHYSICS, name: content}
    result = protected(tmp_path, python_project(), original, candidate)("build")
    assert result.returncode == 1 and "unapproved file: " + name in result.stderr


@posix
def test_too_many_new_files_are_refused(tmp_path):
    original = {"run.py": "print(1)\n", "model/physics.py": PHYSICS}
    candidate = {**original, "a.py": "", "model/b.py": "", "model/c.py": ""}
    result = protected(tmp_path, python_project(), original, candidate)("build")
    assert result.returncode == 1 and "at most 2 new files" in result.stderr


@compiler
def test_a_makefile_compiles_the_candidates_new_c_file(tmp_path):
    makefile = "SRC = main.c\nheat: $(SRC)\n\t$(CC) -O2 $(SRC) -o heat\n"
    original = {"Makefile": makefile, "main.c": "int main(void){return 0;}\n"}
    candidate = {"Makefile": makefile.replace("SRC = main.c", "SRC = main.c fast.c"),
                 "main.c": "int fast(void);\nint main(void){return fast();}\n", "fast.c": "int fast(void){return 0;}\n"}
    spec = {"contract": {"build_command": "make", "test_command": "./heat", "benchmark_command": "./heat"},
            "editable_files": ["Makefile", "main.c"], "binary": "heat", "runtime": "native",
            "build_files": ["Makefile"], "output_files": [],
            "new_files": {"trees": [], "folders": [""], "suffixes": [".c", ".h"], "max": 8}}
    phase = protected(tmp_path, spec, original, candidate)
    built = phase("build")
    assert built.returncode == 0, built.stderr
    assert phase("check").returncode == 0


# ------------------------------------------------------------------ MPI and pip packages on the node


@posix
def test_an_mpi_program_runs_outside_slurms_step(tmp_path):
    env = {**os.environ, "SLURM_JOB_ID": "852999", "SLURM_STEP_ID": "0", "PMIX_RANK": "0"}
    check = 'test -z "${SLURM_JOB_ID:-}${SLURM_STEP_ID:-}${PMIX_RANK:-}"'
    original = {"run.py": "print(1)\n", "model/physics.py": PHYSICS}
    spec = python_project(mpi=True)
    spec["contract"]["test_command"] = check
    phase = protected(tmp_path / "mpi", spec, original, original, env)
    assert phase("build").returncode == 0 and phase("check").returncode == 0
    plain = python_project()
    plain["contract"]["test_command"] = check
    phase = protected(tmp_path / "plain", plain, original, original, env)
    assert phase("build").returncode == 0 and phase("check").returncode == 1


@posix
def test_the_projects_pip_packages_reach_its_python(tmp_path):
    packages = tmp_path / "python-packages"
    (packages / "tinyextra").mkdir(parents=True)
    (packages / "tinyextra/__init__.py").write_text("VALUE = 6 * 7\n")
    original = {"run.py": "import tinyextra\nprint(tinyextra.VALUE)\n", "model/physics.py": PHYSICS}
    phase = protected(tmp_path / "p", python_project(python_path=str(packages)), original, original)
    assert phase("build").returncode == 0
    assert phase("benchmark").returncode == 0
    assert (tmp_path / "p/build/benchmark-run.log").read_text() == "42\n"


# ------------------------------------------------------------------ freeze and delivery


def settings_file(tmp_path, store):
    settings = {"codex_config": str(tmp_path / "codex.toml"), "base_dir": "/scratch/test",
                "codex_home": "/home/test/.codex", "dsh_romeo": {
                    "base_url": "http://gateway.example:11317/v1",
                    "api_key_file": "/home/test/.config/forest/romeo-llm.key"},
                "profiles": {"cpu": {"python": "/runtime/python", "codex": "/runtime/codex",
                                     "architecture": "x86_64", "spack_packages": [],
                                     "library_specs": {"fftw": "fftw@3.3.10 %gcc@13"}}}}
    Path(settings["codex_config"]).write_text("x")
    atomic_json(store.root / "romeo.json", settings)
    return settings


def test_a_frozen_mission_carries_its_libraries_packages_and_new_file_rules(tmp_path):
    store = Store(tmp_path / "app")
    settings = settings_file(tmp_path, store)
    projects = Projects(store)
    project = projects.import_files("Ondes", files({
        "ondes/Makefile": "LDLIBS = -lfftw3 -lm\nondes: src/main.c\n\t$(CC) -O2 src/main.c $(LDLIBS) -o ondes\n",
        "ondes/src/main.c": "#include <fftw3.h>\nint main(void){return 0;}\n", "ondes/post/plot.py": "import h5py\n",
        "ondes/tests/run.sh": "./ondes 8\n"}))
    assert project["contract"]["libraries"] == ["fftw"] and project["contract"]["python_packages"] == ["h5py"]
    projects.update(project["id"], project["contract"] | {
        "benchmark_command": "mpirun -np 4 ./ondes 64", "test_command": "sh tests/run.sh"})
    prepared = projects.prepare(project["id"])
    bundle, launch = freeze_bundle(store, Missions(store, Campaigns(store)).launch(prepared["id"]), settings)
    assert launch["libraries"] == [{"name": "fftw", "spack": "fftw@3.3.10 %gcc@13"},
                                   {"name": "mpi", "spack": "openmpi"}]
    assert launch["python_packages"] == ["h5py"]
    root = tmp_path / "mission"
    extract_verified(bundle, root)
    config = prepare_project(root, launch)
    spec = json.loads((root / "validation/project.json").read_text())
    assert spec["mpi"] is True and spec["python_path"] == str(root / "python-packages")
    assert spec["new_files"]["trees"] == ["post", "src"] and spec["new_files"]["folders"] == ["post", "src"]
    statement = config["forest"]["statement"]
    assert "FFTW (transformées de Fourier) (fftw)" in statement and "FFTW_ROOT" in statement
    assert "MPI program started as `mpirun -np 4 ./ondes 64`" in statement and "at most 8 new source files" in statement
    other = tmp_path / "other"
    extract_verified(bundle, other)
    with pytest.raises(InfrastructureError, match="frozen libraries"):
        prepare_project(other, {**launch, "libraries": []})


def test_the_delivery_adds_the_sources_that_the_best_version_created(tmp_path):
    campaign = tmp_path / "campaign"
    original = campaign / "trusted/original"
    (original / "model").mkdir(parents=True)
    (original / "model/physics.py").write_text(PHYSICS)
    (original / "run.py").write_text("print(1)\n")
    atomic_json(campaign / "trusted/project.json", {"contract": {"benchmark_command": "python3 run.py"},
                                                    "editable_files": ["model/physics.py"]})
    repo = campaign / "repo"
    (repo / "src/model").mkdir(parents=True)
    git(repo.parent, "init", "-q", str(repo))
    (repo / "src/model/physics.py").write_text("from model.fast import energy\n")
    (repo / "src/model/fast.py").write_text(PHYSICS)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "best")
    commit = git(repo, "rev-parse", "HEAD").strip()
    with zipfile.ZipFile(package_project(tmp_path, campaign, {"commit": commit})) as archive:
        assert sorted(archive.namelist()) == ["forest-result.json", "model/fast.py", "model/physics.py", "run.py"]
        assert archive.read("model/physics.py") == b"from model.fast import energy\n"
        assert json.loads(archive.read("forest-result.json"))["new_files"] == ["model/fast.py"]
