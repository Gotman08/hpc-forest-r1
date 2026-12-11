"""External libraries of a project: what the import detects and how a ROMEO job loads them.

A physicist names no Spack spec. The import proposes catalog entries from the sources
(#include <fftw3.h>, use hdf5, -llapack, find_package(HDF5), import h5py) and the job
loads each one with Spack before the original is built. Spack itself sets little more than
CMAKE_PREFIX_PATH, so the job also opens each loaded prefix to a plain Makefile: CPATH,
LIBRARY_PATH, LD_LIBRARY_PATH and a <NAME>_ROOT variable. Python packages that Forest's
interpreter lacks are installed with pip into the mission folder.
"""
from __future__ import annotations

import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..core import InfrastructureError
from .paths import AppError


@dataclass(frozen=True)
class Library:
    label: str
    spack: str  # The spec loaded on ROMEO unless the profile's library_specs names another.
    root: str  # <root>_ROOT names the loaded prefix for a Makefile.
    headers: tuple[str, ...] = ()  # Included names; one ending in "/" is a folder of headers.
    fortran: tuple[str, ...] = ()  # Fortran modules (USE name).
    links: tuple[str, ...] = ()  # -l names.
    cmake: tuple[str, ...] = ()  # find_package names.
    python: tuple[str, ...] = ()  # Python imports that need the native library too.
    commands: tuple[str, ...] = ()  # Compiler wrappers and launchers named in build files.
    aliases: tuple[str, ...] = ()  # Libraries this one provides under another name (-lblas).
    include_subdirs: tuple[str, ...] = ()


CATALOG = {
    "fftw": Library(
        "FFTW (transformées de Fourier)", "fftw", "FFTW",
        headers=("fftw3.h", "fftw3-mpi.h", "fftw3.f03", "fftw3.f", "fftw3l.f03", "fftw3q.f03"),
        links=("fftw3", "fftw3f", "fftw3l", "fftw3_omp", "fftw3f_omp", "fftw3_threads", "fftw3f_threads",
               "fftw3_mpi"),
        cmake=("FFTW", "FFTW3", "FFTW3f")),
    "blas-lapack": Library(
        "BLAS et LAPACK (algèbre linéaire, OpenBLAS)", "openblas", "OPENBLAS",
        headers=("cblas.h", "lapacke.h", "lapack.h", "f77blas.h", "openblas_config.h"),
        links=("blas", "cblas", "lapack", "lapacke", "openblas"), cmake=("BLAS", "LAPACK", "OpenBLAS"),
        aliases=("blas", "cblas", "lapack", "lapacke")),
    "hdf5": Library(
        "HDF5 (fichiers de données)", "hdf5", "HDF5",
        headers=("hdf5.h", "hdf5_hl.h", "H5Cpp.h"), fortran=("hdf5", "h5lt", "h5ds"),
        links=("hdf5", "hdf5_hl", "hdf5_cpp", "hdf5_fortran", "hdf5hl_fortran"), cmake=("HDF5",),
        commands=("h5cc", "h5c++", "h5fc")),
    "netcdf-c": Library("NetCDF en C", "netcdf-c", "NETCDF", headers=("netcdf.h",), links=("netcdf",),
                        cmake=("netCDF",)),
    "netcdf-fortran": Library("NetCDF en Fortran", "netcdf-fortran", "NETCDF_FORTRAN", fortran=("netcdf",),
                              links=("netcdff",)),
    "gsl": Library("GSL (bibliothèque scientifique GNU)", "gsl", "GSL", headers=("gsl/",),
                   links=("gsl", "gslcblas"), cmake=("GSL",)),
    "eigen": Library("Eigen (algèbre linéaire C++)", "eigen", "EIGEN", headers=("Eigen/", "unsupported/Eigen/"),
                     cmake=("Eigen3",), include_subdirs=("eigen3",)),
    "boost": Library("Boost (C++)", "boost", "BOOST", headers=("boost/",), cmake=("Boost",)),
    "mpi": Library(
        "MPI (plusieurs processus, Open MPI)", "openmpi", "MPI",
        headers=("mpi.h", "mpif.h"), fortran=("mpi", "mpi_f08"),
        links=("mpi", "mpi_cxx", "mpi_mpifh", "mpi_usempif08"), cmake=("MPI",), python=("mpi4py",),
        commands=("mpicc", "mpicxx", "mpic++", "mpiCC", "mpif77", "mpif90", "mpifort", "mpirun", "mpiexec")),
}
# What Forest's interpreter on ROMEO provides already (requirements-linux-py312.lock).
PROVIDED_PYTHON = {"numpy", "scipy"}
# Import name to the package that pip installs, where the two differ.
PIP_NAMES = {"sklearn": "scikit-learn", "skimage": "scikit-image", "yaml": "PyYAML", "PIL": "Pillow",
             "cv2": "opencv-python-headless", "Bio": "biopython", "mpl_toolkits": "matplotlib",
             "dateutil": "python-dateutil", "attr": "attrs", "pyfftw": "pyFFTW"}
MAX_PYTHON_PACKAGES = 20
REQUIREMENT = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?(?:\[[A-Za-z0-9._,-]+\])?"
                         r"(?:(?:==|>=|<=|~=|!=|>|<)[A-Za-z0-9.*+!-]+(?:,(?:==|>=|<=|~=|!=|>|<)[A-Za-z0-9.*+!-]+)*)?$")

C_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".cu", ".cuh"}
FORTRAN_SUFFIXES = {".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08", ".fpp"}
INCLUDE = re.compile(r'(?m)^\s*#\s*include\s*[<"]([^>"\n]+)[>"]')
FORTRAN_INCLUDE = re.compile(r"""(?im)^\s*include\s*['"]([^'"\n]+)['"]""")
FORTRAN_USE = re.compile(r"(?im)^\s*use\b\s*(,\s*(?:non_)?intrinsic\s*)?(?:::)?\s*([a-z_][a-z0-9_]*)")
LINK = re.compile(r"(?<![A-Za-z0-9_])-l\s?([A-Za-z0-9_+.-]+)")
FIND_PACKAGE = re.compile(r"(?i)\bfind_package\s*\(\s*([A-Za-z0-9_]+)")
PY_IMPORT = re.compile(r"(?m)^\s*import\s+([A-Za-z_][\w.]*(?:\s*(?:as\s+\w+)?\s*,\s*[A-Za-z_][\w.]*)*)")
PY_FROM = re.compile(r"(?m)^\s*from\s+([A-Za-z_][\w.]*)\s+import\b")


def _is_build_file(name: str) -> bool:
    base = PurePosixPath(name).name.casefold()
    return base in {"makefile", "gnumakefile", "cmakelists.txt"} or PurePosixPath(base).suffix in {".mk", ".cmake"}


def _python_imports(text: str) -> set[str]:
    found = set()
    for match in PY_IMPORT.finditer(text):
        for part in match.group(1).split(","):
            found.add(part.split()[0].split(".")[0])
    found.update(match.group(1).split(".")[0] for match in PY_FROM.finditer(text))
    return found


def detect(files: list[tuple[str, bytes]]) -> tuple[list[str], list[str]]:
    """(catalog keys, pip packages) that the project's sources and build files name."""
    headers, modules, links, packages, words, imports = set(), set(), set(), set(), set(), set()
    own = set()
    for name, _ in files:
        parts = PurePosixPath(name).parts
        own.update(parts[:-1])
        own.add(PurePosixPath(parts[-1]).stem)
    for name, data in files:
        suffix = PurePosixPath(name).suffix.lower()
        text = data[:400000].decode("utf-8", errors="replace")
        if suffix in C_SUFFIXES or suffix in FORTRAN_SUFFIXES:
            headers.update(INCLUDE.findall(text))
        if suffix in FORTRAN_SUFFIXES:
            headers.update(FORTRAN_INCLUDE.findall(text))
            modules.update(m.group(2).casefold() for m in FORTRAN_USE.finditer(text) if not m.group(1))
        if suffix == ".py":
            imports.update(_python_imports(text))
        if _is_build_file(name) or suffix in {".sh"}:
            links.update(LINK.findall(text))
            packages.update(FIND_PACKAGE.findall(text))
            words.update(re.findall(r"[A-Za-z0-9_+.-]+", text))
    found = []
    for key, library in CATALOG.items():
        if (any(h in headers if not h.endswith("/") else any(i.startswith(h) for i in headers)
                for h in library.headers)
                or modules.intersection(library.fortran) or links.intersection(library.links)
                or packages.intersection(library.cmake) or imports.intersection(library.python)
                or words.intersection(library.commands)):
            found.append(key)
    external = sorted(imports - set(sys.stdlib_module_names) - own - PROVIDED_PYTHON - {"__future__"})
    return found, list(dict.fromkeys(PIP_NAMES.get(name, name) for name in external))


def validate(libraries, python_packages) -> tuple[list[str], list[str]]:
    if not isinstance(libraries, list) or any(not isinstance(k, str) or k not in CATALOG for k in libraries):
        raise AppError("Bibliothèque inconnue. Choisissez dans la liste : " + ", ".join(CATALOG) + ".")
    if not isinstance(python_packages, list) or len(python_packages) > MAX_PYTHON_PACKAGES:
        raise AppError(f"Indiquez au plus {MAX_PYTHON_PACKAGES} paquets Python.")
    packages = []
    for item in python_packages:
        if not isinstance(item, str) or not REQUIREMENT.fullmatch(item.strip()):
            raise AppError("Paquet Python invalide : " + str(item)[:80]
                           + ". Écrivez un nom pip, avec une version facultative, par exemple h5py ou numba==0.61.2.")
        name = re.split(r"[\[<>=!~]", item.strip(), maxsplit=1)[0]
        if name.casefold().replace("_", "-") in PROVIDED_PYTHON:
            raise AppError(name + " est déjà fourni par le Python de Forest sur ROMEO : retirez-le de la liste.")
        packages.append(item.strip())
    chosen = set(libraries)
    return [key for key in CATALOG if key in chosen], list(dict.fromkeys(packages))


def specs(libraries: list[str], profile: dict) -> list[dict]:
    """What the job loads: the catalog's Spack spec, unless the ROMEO profile pins another."""
    pinned = profile.get("library_specs", {})
    if not isinstance(pinned, dict) or any(not isinstance(v, str) or not v.strip() for v in pinned.values()):
        raise AppError("library_specs du profil ROMEO doit associer une bibliothèque à une spécification Spack.")
    return [{"name": key, "spack": pinned.get(key, CATALOG[key].spack)} for key in libraries]


# ------------------------------------------------------------------ on the ROMEO node

IGNORED_VARIABLES = {"_", "SHLVL", "PWD", "OLDPWD"}


def spack_command(environ) -> str:
    found = shutil.which("spack", path=environ.get("PATH"))
    if found:
        return found
    root = environ.get("SPACK_ROOT")
    if root and os.access(Path(root, "bin", "spack"), os.X_OK):
        return str(Path(root, "bin", "spack"))
    raise InfrastructureError("Spack est introuvable sur le nœud : les bibliothèques du projet ne peuvent pas "
                              "être chargées.")


def _loaded(spack: str, spec: str, environ: dict[str, str]) -> dict[str, str]:
    """The environment after `spack load --first SPEC`, read back from a child shell."""
    script = 'out=$("$0" load --sh --first "$1") || exit 3\neval "$out" || exit 4\nexec env -0'
    result = subprocess.run(["bash", "-c", script, spack, spec], env=environ, capture_output=True,
                            timeout=600, check=False)
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["sans message"]
        raise InfrastructureError("Bibliothèque introuvable sur ROMEO : spack load " + spec + " (" + reason[0][:300] + ")")
    after = {}
    for entry in result.stdout.split(b"\0"):
        key, separator, value = entry.decode(errors="surrogateescape").partition("=")
        if separator and key not in IGNORED_VARIABLES:
            after[key] = value
    return after


def _prepend(environ: dict[str, str], key: str, paths: list[str]) -> None:
    old = [p for p in environ.get(key, "").split(os.pathsep) if p]
    environ[key] = os.pathsep.join(dict.fromkeys([*paths, *old]))


def _spec_name(spec: str) -> str:
    return re.split(r"[@%+~^\s/=]", spec.strip(), maxsplit=1)[0]


def load_libraries(root: Path, entries: list[dict], environ: dict[str, str]) -> list[dict]:
    """Load each library into environ; a missing one stops the mission before any build."""
    if not entries:
        return []
    spack = spack_command(environ)
    report = []
    for entry in entries:
        library = CATALOG[entry["name"]]
        before = [p for p in environ.get("CMAKE_PREFIX_PATH", "").split(os.pathsep) if p]
        environ.update(_loaded(spack, entry["spack"], environ))
        prefixes = [p for p in environ.get("CMAKE_PREFIX_PATH", "").split(os.pathsep)
                    if p and p not in before and Path(p).is_dir()]
        includes = [str(Path(p, "include", sub)) for p in prefixes for sub in ("", *library.include_subdirs)
                    if Path(p, "include", sub).is_dir()]
        directories = [str(Path(p, lib)) for p in prefixes for lib in ("lib", "lib64") if Path(p, lib).is_dir()]
        name = _spec_name(entry["spack"])
        main = next((p for p in prefixes if Path(p).name.startswith(name)), prefixes[0] if prefixes else "")
        aliases = _aliases(root, library, name, directories)
        if aliases:
            directories.append(aliases)
        _prepend(environ, "CPATH", [p.rstrip("/") for p in includes])
        _prepend(environ, "LIBRARY_PATH", directories)
        _prepend(environ, "LD_LIBRARY_PATH", directories)
        if main:
            environ[library.root + "_ROOT"] = main
        report.append({"name": entry["name"], "spack": entry["spack"], "prefixes": prefixes,
                       "root_variable": library.root + "_ROOT" if main else None})
    return report


def _aliases(root: Path, library: Library, name: str, directories: list[str]) -> str | None:
    """-lblas or -llapack against OpenBLAS: links named after the generic libraries."""
    if not library.aliases:
        return None
    target = next((Path(d, "lib" + name + ".so") for d in directories if Path(d, "lib" + name + ".so").exists()),
                  None)
    if target is None:
        return None
    folder = root / "forest-libraries" / name
    folder.mkdir(parents=True, exist_ok=True)
    for alias in library.aliases:
        if not any(Path(d, "lib" + alias + ".so").exists() for d in directories):
            link = folder / ("lib" + alias + ".so")
            if not link.exists():
                link.symlink_to(target)
    return str(folder)


def install_python_packages(root: Path, packages: list[str]) -> str | None:
    """pip installs the project's packages into the mission folder; numpy and scipy stay Forest's."""
    if not packages:
        return None
    target = root / "python-packages"
    constraints = root / "python-constraints.txt"
    pinned = []
    for name in sorted(PROVIDED_PYTHON):
        try:
            pinned.append(name + "==" + importlib.metadata.version(name))
        except importlib.metadata.PackageNotFoundError:
            continue
    constraints.write_text("\n".join(pinned) + "\n", encoding="utf8")
    result = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                             "--no-input", "--target", str(target), "--constraint", str(constraints), *packages],
                            capture_output=True, timeout=1800, check=False)
    if result.returncode:
        reason = result.stderr.decode(errors="replace").strip()[-400:] or "sans message"
        raise InfrastructureError("Paquets Python non installés sur ROMEO (" + ", ".join(packages) + ") : " + reason)
    _drop_provided(target)
    return str(target)


def _drop_provided(target: Path) -> None:
    """A dependency already in Forest's interpreter stays there: its copy would shadow it."""
    for distribution in importlib.metadata.distributions(path=[str(target)]):
        name = distribution.metadata["Name"]
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        if installed != distribution.version:
            continue
        # Only inside the target: a RECORD may list scripts as ../../bin/name.
        paths = [path for path in (Path(target, item).resolve() for item in distribution.files or [])
                 if target.resolve() in path.parents]
        for path in paths:
            if path.is_file() or path.is_symlink():
                path.unlink()
        for folder in sorted({path.parent for path in paths}, key=lambda p: len(p.parts), reverse=True):
            while folder != target.resolve() and target.resolve() in folder.parents and folder.is_dir() \
                    and not any(folder.iterdir()):
                folder.rmdir()
                folder = folder.parent
