"""Import projects as data; never execute uploaded build or test commands."""
from __future__ import annotations

import hashlib
import io
import json
import re
import shlex
import shutil
import stat
import uuid
import zipfile
from pathlib import Path

from hpc_forest.search.policy import settings as search_settings

from ..compatibility import RETIRED_SETTINGS, RETIREMENT_MESSAGE, require_current, without_retired
from ..config import DEFAULT as CONFIG_DEFAULT
from ..config import MAX_SEED
from ..core import ForestError, InfrastructureError
from ..evolution_archive import settings as evolution_settings
from ..execution_validation import requirements
from ..forest import BEST_GRAFT, MOTHER_PLANNINGS
from ..memory.contract import POLICY as MEMORY_GUIDED
from ..model_policy import DSH_MODEL, EFFORT, MODEL, generator_pool, require_identity
from ..remeasure import MAX_SEARCH_REMEASURE
from ..storage.files import atomic_bytes
from .libraries import detect as detect_libraries
from .libraries import validate as validate_libraries
from .paths import (
    MAX_EXPANDED,
    MAX_FILE,
    MAX_FILES,
    MAX_UPLOAD,
    AppError,
    contained,
    regular_zip_entry,
    relative_name,
)
from .store import Store

IGNORED = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"}
# Compiled sources: C, C++, CUDA and Fortran (fixed and free form, preprocessed or not).
NATIVE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".cu", ".cuh",
                   ".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08", ".fpp"}
FORTRAN_SUFFIXES = {".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08", ".fpp"}
PYTHON_SUFFIXES = {".py"}
# Every file a model may rewrite, besides the build files below.
SOURCE_SUFFIXES = NATIVE_SUFFIXES | PYTHON_SUFFIXES
# Build files stay in the project's own layout. A model may change their compiler and linker
# flags only: the protected build refuses any other change (project_protocol.build_changes).
BUILD_NAMES = {"makefile", "gnumakefile", "cmakelists.txt"}
BUILD_SUFFIXES = {".mk", ".cmake"}
# What each run and each build may take, unless the contract says otherwise (seconds).
DEFAULT_RUN_TIMEOUT, DEFAULT_BUILD_TIMEOUT, MAX_TIMEOUT = 120, 300, 3600
MAX_OUTPUT_FILES = 20
MAX_EDITABLE_PATHS = 500
# Un chemin qui traverse l'un de ces dossiers reste protégé : il ne peut pas être modifiable.
PROTECTED_PARTS = {"test", "tests", "validation"}
CONTRACT_FIELDS = {
    "build_command", "test_command", "benchmark_command", "expected_result",
    "editable_paths", "target", "duration_minutes", "statement",
    "model", "reasoning_effort", "search", "generator_pool", "evolution",
    "execution_validation", "target_description", "seed", "search_remeasure",
    "holdout_benchmark_command", "tuned_build_command", "output_ignore_pattern",
    "run_timeout_seconds", "build_timeout_seconds", "output_files", "libraries", "python_packages",
}
# Defaults of the fields added after the first contracts: an older saved contract keeps them.
LATER_FIELDS = {"run_timeout_seconds": DEFAULT_RUN_TIMEOUT, "build_timeout_seconds": DEFAULT_BUILD_TIMEOUT,
                "output_files": [], "libraries": [], "python_packages": []}
# A contract without a seed keeps the historical campaign seed.
DEFAULT_SEED = CONFIG_DEFAULT["seed"]
# Present only for a non-default final integration: the default contract stays unchanged.
OPTIONAL_CONTRACT_FIELDS = {"forest_integration", "web_research", "mother_planning"}
FOREST_INTEGRATIONS = (MEMORY_GUIDED, BEST_GRAFT)  # The first is the application default.
# Mother's preparation before research; the first is the application default (forest.py).
# Fresh pairs for a search candidate that claims the minimum gain; 0 turns the remeasure off.
DEFAULT_SEARCH_REMEASURE = CONFIG_DEFAULT["protocol"]["search_remeasure"]
# Model of a new project: DeepSeek V4.1 Flash through dsh-romeo, the model validated on ROMEO
# missions in December 2026, while the ChatGPT sign-in that GPT-6 Luna needs on ROMEO can
# expire unseen by the launch check. MODEL/EFFORT stay the defaults of contracts saved without
# a model, which predate this choice, and of the command-line engine.
APP_MODEL, APP_EFFORT = DSH_MODEL, "max"

# A new project measures its program on 16 ROMEO cores (17 reserved: one for the model client).
# The models may parallelize; a sequential version stays valid (parallelism not required).
# Historical contracts without execution_validation keep the one-core profile.
DEFAULT_COMPUTE_CORES = 16


def core_preset(cores: int) -> dict | None:
    """The validation contract behind the form's core choice; one core means none."""
    return ({"nodes": 1, "cpus_per_task": cores + 1, "required_threads": cores,
             "parallelism": "not_required"} if cores > 1 else None)


# Lines that print a measured duration: a word of time, then a number with a time unit.
# "temps de calcul : 12.3 s" and "Elapsed time: 1.2 seconds" match; "time = 0.5" does not.
TIME_LINES = (r"(?i)\b(temps|time|elapsed|écoulé|ecoule|durée|duree|duration|wall|chrono|runtime)\b"
              r".*\d\s*(s|ms|µs|us|ns|sec|secs|secondes?|seconds?)\b")
MAX_IGNORE_PATTERN = 500


DEFAULT_EXPECTED_RESULT = ("La sortie du programme reste identique à celle du code d'origine, "
                           "à 1e-9 près en valeur relative pour les nombres.")


def unpack(files: list[tuple[str, bytes]]) -> tuple[list[tuple[str, bytes]], int]:
    if not files or len(files) > MAX_FILES:
        raise AppError(f"Importez entre 1 et {MAX_FILES} fichiers.")
    if sum(len(data) for _, data in files) > MAX_UPLOAD:
        raise AppError("Le dépôt dépasse la limite de 64 Mio.")
    if len(files) == 1 and files[0][0].lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(files[0][1])) as archive:
                members = archive.infolist()
                if len(members) > MAX_FILES or sum(m.file_size for m in members) > MAX_EXPANDED:
                    raise AppError("L'archive décompressée dépasse les limites du projet.")
                unpacked = []
                for member in members:
                    mode = member.external_attr >> 16
                    if not regular_zip_entry(mode) or member.flag_bits & 1:
                        raise AppError("Les archives chiffrées ou contenant des liens sont refusées.")
                    if member.is_dir() or stat.S_ISDIR(mode):
                        directory = member.filename.replace("\\", "/").rstrip("/")
                        if not any(part.casefold() in IGNORED for part in directory.split("/")):
                            relative_name(directory)
                        continue
                    if member.file_size > MAX_FILE:
                        raise AppError("Un fichier de l'archive dépasse 32 Mio.")
                    with archive.open(member) as stream:
                        data = stream.read(MAX_FILE + 1)
                    if len(data) > MAX_FILE:
                        raise AppError("Un fichier décompressé dépasse 32 Mio.")
                    unpacked.append((member.filename, data))
                files = unpacked
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise AppError("Archive ZIP illisible ou non prise en charge.") from exc
    normalized, seen, ignored = [], set(), 0
    total = 0
    for name, data in files:
        if any(part.casefold() in IGNORED for part in name.replace("\\", "/").split("/")):
            ignored += 1
            continue
        name = relative_name(name)
        if len(data) > MAX_FILE:
            raise AppError("Un fichier dépasse la limite de 32 Mio.")
        total += len(data)
        if total > MAX_EXPANDED:
            raise AppError("Le projet décompressé dépasse 256 Mio.")
        if name.casefold() in seen:
            raise AppError("Deux fichiers ont le même nom, y compris après changement de casse.")
        seen.add(name.casefold())
        normalized.append((name, data))
    if not normalized:
        raise AppError("Aucun fichier de projet exploitable dans le dépôt.")
    # Unwrap the directory selected by a browser, or a ZIP's enclosing project folder.
    first = {name.split("/")[0] for name, _ in normalized}
    if (len(first) == 1 and all("/" in name for name, _ in normalized)
            and next(iter(first)).casefold() not in {"src", "include", "tests", "data", "validation"}):
        normalized = [(name.split("/", 1)[1], data) for name, data in normalized]
    # A file cannot also serve as the parent directory of another file.
    names = {name.casefold() for name, _ in normalized}
    for name in names:
        if any("/".join(name.split("/")[:i]) in names for i in range(1, len(name.split("/")))):
            raise AppError("Conflit entre un fichier et un dossier dans le projet.")
    return normalized, ignored


def protected_path(path: str) -> bool:
    return any(part.casefold() in PROTECTED_PARTS for part in path.split("/"))


def build_file(path: str) -> bool:
    name = Path(path).name.casefold()
    return name in BUILD_NAMES or Path(name).suffix in BUILD_SUFFIXES


def source_file(path: str) -> bool:
    return Path(path).suffix.lower() in SOURCE_SUFFIXES


def editable_file(path: str) -> bool:
    """A file a model may change: a source, or a build file whose flags it may tune."""
    return (source_file(path) or build_file(path)) and not protected_path(path)


def languages(names) -> str:
    names = list(names)
    found = [label for label, suffixes in (
        ("CUDA", {".cu", ".cuh"}), ("C / C++", NATIVE_SUFFIXES - FORTRAN_SUFFIXES - {".cu", ".cuh"}),
        ("Fortran", FORTRAN_SUFFIXES), ("Python", PYTHON_SUFFIXES))
        if any(Path(n).suffix.lower() in suffixes for n in names)]
    if "CUDA" in found and "C / C++" in found:
        found.remove("C / C++")
    return " + ".join(found) or "À préciser"


def main_build_file(names: list[str]) -> tuple[str, str, str] | None:
    """(folder, kind, path) of the project's build file: at the root, else in its one shallowest folder.

    CMake drives the build when a folder holds both a CMakeLists.txt and a Makefile.
    """
    found = []
    for name in names:
        base = Path(name).name.casefold()
        kind = "cmake" if base == "cmakelists.txt" else "make" if base in {"makefile", "gnumakefile"} else None
        if kind and not protected_path(name):
            found.append((name.count("/"), kind != "cmake", name, kind))
    if not found:
        return None
    depth = min(item[0] for item in found)
    shallowest = sorted(item for item in found if item[0] == depth)
    folders = {item[2].rsplit("/", 1)[0] if "/" in item[2] else "" for item in shallowest}
    if len(folders) != 1:
        return None  # Several candidate folders: the user names the build command.
    _, _, path, kind = shallowest[0]
    return folders.pop(), kind, path


def infer_contract(files: list[tuple[str, bytes]]) -> dict:
    names = [name for name, _ in files]
    texts = {name: data.decode("utf-8", errors="replace")[:200000] for name, data in files if build_file(name)}
    build, test = "", ""
    located = main_build_file(names)
    if located:
        folder, kind, path = located
        if kind == "cmake":
            build = f"cmake -S {shlex.quote(folder or '.')} -B build\ncmake --build build"
            if any(re.search(r"\badd_test\s*\(", text, re.I) for name, text in texts.items()
                   if Path(name).name.casefold() == "cmakelists.txt"
                   and (not folder or name.startswith(folder + "/"))):
                test = "ctest --test-dir build --output-on-failure --no-tests=error"
        else:
            directory = "" if not folder else " -C " + shlex.quote(folder)
            build = "make" + directory
            if re.search(r"(?m)^test\s*:", texts.get(path, "")):
                test = "make" + directory + " test"
    # A folder that holds sources is proposed whole: the protected build keeps its other
    # files (data, documents, tests) out of reach, so the proposal saves as it is.
    editable = []
    for name in names:
        if not editable_file(name):
            continue
        entry = name.split("/", 1)[0] + "/" if "/" in name else name
        if entry not in editable:
            editable.append(entry)
    # External libraries named by the sources: loaded with Spack on ROMEO before the build.
    libraries, python_packages = detect_libraries(files)
    return {
        "build_command": build, "test_command": test, "benchmark_command": "",
        # What the evaluator checks anyway: each measured output against the original's.
        "expected_result": DEFAULT_EXPECTED_RESULT, "editable_paths": editable[:MAX_EDITABLE_PATHS],
        "target": "cpu",
        "duration_minutes": 120, "statement": "", "target_description": "",
        "model": APP_MODEL, "reasoning_effort": APP_EFFORT,
        "search": search_settings({}), "generator_pool": [],
        "evolution": evolution_settings({"evolution": {"enabled": True}}),
        "seed": DEFAULT_SEED, "search_remeasure": DEFAULT_SEARCH_REMEASURE,
        "holdout_benchmark_command": "", "tuned_build_command": "", "output_ignore_pattern": "",
        "execution_validation": requirements(core_preset(DEFAULT_COMPUTE_CORES)), **LATER_FIELDS,
        "libraries": libraries, "python_packages": python_packages,
    }


PYTHON_COMMAND = re.compile(r"python(?:3(?:\.\d+)?)?")
# Interpreter options that keep the script's folder on sys.path and take no value.
PYTHON_OPTIONS = {"-O", "-OO", "-u", "-B", "-s", "-E"}
# An MPI program runs on the mission's node: mpirun starts its processes there.
MPI_LAUNCHERS = {"mpirun", "mpiexec"}
MPI_RANKS = {"-n", "-np", "--np", "--n"}
MPI_VALUE_OPTIONS = MPI_RANKS | {"--map-by", "--bind-to", "--rank-by"}
MPI_FLAGS = {"--oversubscribe", "--report-bindings", "--use-hwthread-cpus"}
MAX_RANKS = 512


def _launcher(words: list[str]) -> tuple[list[str], dict]:
    """The program after mpirun's options, and the number of processes."""
    if words[0] in {"srun", "salloc", "sbatch"}:
        raise AppError("Lancez vos processus avec mpirun -np 4 ./programme : Forest exécute déjà votre programme "
                       "dans sa réservation ROMEO.")
    if words[0] not in MPI_LAUNCHERS:
        return words, {}
    index, ranks = 1, None
    while index < len(words) and words[index].startswith("-"):
        option = words[index]
        if option in MPI_VALUE_OPTIONS and index + 1 < len(words):
            if option in MPI_RANKS:
                ranks = int(words[index + 1]) if words[index + 1].isdigit() else 0
            index += 2
        elif option in MPI_FLAGS:
            index += 1
        else:
            raise AppError("Option de mpirun non prise en charge : " + option + ". Acceptées : "
                           + ", ".join(sorted(MPI_VALUE_OPTIONS | MPI_FLAGS)) + ".")
    if ranks is None or not 1 <= ranks <= MAX_RANKS:
        raise AppError(f"Indiquez le nombre de processus, de 1 à {MAX_RANKS} : mpirun -np 4 ./programme.")
    if index >= len(words):
        raise AppError("Après mpirun et ses options, indiquez votre programme : mpirun -np 4 ./programme.")
    return words[index:], {"launcher": "mpirun", "ranks": ranks}


def program(command: str) -> dict:
    """What a measured command runs: a native executable built by the project, or a Python script.

    Native: ./programme or ./build/programme. Python: python3 [options] script.py, where
    python3 is the interpreter that Forest provides on ROMEO, or ./script.py with a shebang.
    """
    try:
        words = shlex.split(command)
        words[0]
    except (ValueError, IndexError) as exc:
        raise AppError("Indiquez le chemin de l'exécutable dans la commande à mesurer.") from exc
    words, launcher = _launcher(words)
    first = words[0]
    if PYTHON_COMMAND.fullmatch(first):
        index = 1
        while index < len(words) and words[index] in PYTHON_OPTIONS:
            index += 1
        if index >= len(words) or words[index].startswith("-"):
            raise AppError("Après python3, indiquez le script de votre projet, par exemple "
                           "python3 simulation.py 512 ou python3 src/main.py.")
        return {"runtime": "python", "path": relative_name(words[index].removeprefix("./")), **launcher}
    explicit = first.startswith("./")
    if explicit:
        first = first[2:]
    if "/" not in first and not explicit:
        raise AppError("La commande à mesurer doit commencer par votre exécutable, par exemple "
                       "./programme 512 ou ./build/programme 512, ou par python3 et votre script.")
    path = relative_name(first)
    return {"runtime": "python" if Path(path).suffix.lower() in PYTHON_SUFFIXES else "native", "path": path,
            **launcher}


def executable(contract: dict) -> str:
    return program(contract["benchmark_command"])["path"]


def _timeout(value, label: str) -> int:
    if type(value) is not int or not 1 <= value <= MAX_TIMEOUT:
        raise AppError(f"{label} doit être un nombre entier de secondes entre 1 et {MAX_TIMEOUT}.")
    return value


def _output_files(value) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_OUTPUT_FILES:
        raise AppError(f"Indiquez au plus {MAX_OUTPUT_FILES} fichiers de résultat.")
    result = []
    for name in value:
        if not isinstance(name, str):
            raise AppError("Fichier de résultat invalide.")
        name = relative_name(name.strip().replace("\\", "/").removeprefix("./"))
        if source_file(name) or build_file(name):
            raise AppError("Un fichier de résultat ne peut pas être un fichier source ou de compilation : " + name)
        result.append(name)
    return list(dict.fromkeys(result))


def validate_contract(value: dict) -> dict:
    if isinstance(value, dict):
        try:
            require_current(value)
        except ForestError as exc:
            raise AppError(str(exc)) from exc
        value = {"model": MODEL, "reasoning_effort": EFFORT, "search": {}, "generator_pool": [], "evolution": {},
                 "execution_validation": None, "target_description": "", "seed": DEFAULT_SEED,
                 "search_remeasure": DEFAULT_SEARCH_REMEASURE,
                 "holdout_benchmark_command": "", "tuned_build_command": "", "output_ignore_pattern": "",
                 **LATER_FIELDS, **value}
    if (not isinstance(value, dict)
            or not CONTRACT_FIELDS <= set(value) <= CONTRACT_FIELDS | OPTIONAL_CONTRACT_FIELDS):
        raise AppError("Le contrat contient des champs manquants ou non reconnus.")
    if "forest_integration" in value:
        if not isinstance(value["forest_integration"], str) or value["forest_integration"] not in FOREST_INTEGRATIONS:
            raise AppError("Politique d'intégration finale inconnue.")
        if value["forest_integration"] == FOREST_INTEGRATIONS[0]:
            value = {key: val for key, val in value.items() if key != "forest_integration"}
    # Web research is on by default; only its refusal is stored in the contract.
    if "web_research" in value:
        if type(value["web_research"]) is not bool:
            raise AppError("La recherche web doit être activée ou désactivée.")
        if value["web_research"]:
            value = {key: val for key, val in value.items() if key != "web_research"}
    if "mother_planning" in value:
        if not isinstance(value["mother_planning"], str) or value["mother_planning"] not in MOTHER_PLANNINGS:
            raise AppError("Préparation de Mother inconnue.")
        if value["mother_planning"] == MOTHER_PLANNINGS[0]:
            value = {key: val for key, val in value.items() if key != "mother_planning"}
    try:
        value["execution_validation"] = requirements(value["execution_validation"])
        require_identity(value)
        pool = generator_pool(value)
        value = {**value, "search": search_settings(value),
                 "evolution": evolution_settings(value),
                 "generator_pool": pool if value["generator_pool"] else []}
    except InfrastructureError as exc:
        raise AppError("Choisissez un modèle et un effort compatibles.") from exc
    except ForestError as exc:
        raise AppError("Paramètres de recherche invalides : " + str(exc)) from exc
    for key in ("build_command", "test_command", "benchmark_command", "expected_result", "statement",
                "target_description", "holdout_benchmark_command", "tuned_build_command"):
        if not isinstance(value[key], str) or len(value[key]) > (30000 if key == "statement" else 6000):
            raise AppError("Un champ du contrat est invalide ou trop long.")
    for key in ("build_command", "test_command", "benchmark_command", "holdout_benchmark_command",
                "tuned_build_command"):
        try:
            for line in value[key].splitlines():
                if line.strip():
                    shlex.split(line)
        except ValueError as exc:
            raise AppError("Une commande contient des guillemets non fermés.") from exc
    if value["benchmark_command"].strip():
        # Checked when saved, not only at launch: the measured command names the built executable.
        executable(value)
    pattern = value["output_ignore_pattern"]
    if not isinstance(pattern, str) or len(pattern) > MAX_IGNORE_PATTERN:
        raise AppError("L'expression des lignes ignorées est invalide ou trop longue.")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise AppError("L'expression des lignes ignorées est invalide : " + str(exc)) from exc
    holdout = value["holdout_benchmark_command"]
    if holdout.strip() and (not value["benchmark_command"].strip()
                            or program(holdout)["path"] != program(value["benchmark_command"])["path"]):
        raise AppError("La charge réservée doit lancer le même exécutable que la commande à mesurer.")
    value["run_timeout_seconds"] = _timeout(value["run_timeout_seconds"], "La durée maximale d'une exécution")
    value["build_timeout_seconds"] = _timeout(value["build_timeout_seconds"], "La durée maximale de compilation")
    value["output_files"] = _output_files(value["output_files"])
    value["libraries"], value["python_packages"] = validate_libraries(value["libraries"], value["python_packages"])
    if value["benchmark_command"].strip() and "launcher" in program(value["benchmark_command"]) \
            and "mpi" not in value["libraries"]:
        # mpirun comes with the MPI library that the job loads.
        value["libraries"] = validate_libraries([*value["libraries"], "mpi"], [])[0]
    if type(value["seed"]) is not int or not 0 <= value["seed"] <= MAX_SEED:
        raise AppError("La graine doit être un entier entre 0 et 1 000 000 000.")
    pairs = value["search_remeasure"]
    if type(pairs) is not int or not 0 <= pairs <= MAX_SEARCH_REMEASURE:
        raise AppError(f"La remesure doit être un entier entre 0 et {MAX_SEARCH_REMEASURE}.")
    minutes = value["duration_minutes"]
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        raise AppError("La durée doit être comprise entre 1 et 1 440 minutes.")
    if not isinstance(value["target"], str) or value["target"] not in {"cpu", "gpu"}:
        raise AppError("Choisissez une cible CPU ou GPU sur ROMEO.")
    if value["target"] != "cpu" and value["execution_validation"] is not None:
        raise AppError("Ce contrôle de configuration et de parallélisme s'applique aux campagnes CPU.")
    paths = value["editable_paths"]
    if not isinstance(paths, list) or len(paths) > MAX_EDITABLE_PATHS:
        raise AppError("Le périmètre modifiable doit être une liste de chemins.")
    normalized = []
    for path in paths:
        if not isinstance(path, str):
            raise AppError("Chemin modifiable invalide.")
        path = relative_name(path.replace("\\", "/").rstrip("/"))
        if protected_path(path):
            raise AppError("Les tests de référence doivent rester protégés.")
        normalized.append(path)
    return {key: val.strip() if isinstance(val, str) else val for key, val in
            {**value, "editable_paths": list(dict.fromkeys(normalized))}.items()}


def missing_fields(contract: dict, inventory: list[dict]) -> list[dict]:
    labels = {
        "build_command": "Commande de compilation",
        "test_command": "Commande de vérification",
        "benchmark_command": "Commande à mesurer",
        "expected_result": "Résultat attendu et critère de correction",
        "editable_paths": "Périmètre modifiable",
    }
    # A Python program without compiled sources runs as it is: it needs no build command.
    if not any(Path(item["path"]).suffix.lower() in NATIVE_SUFFIXES for item in inventory):
        labels.pop("build_command")
    missing = [{"field": key, "label": label} for key, label in labels.items() if not contract[key]]
    if not any(source_file(item["path"]) for item in inventory):
        missing.append({"field": "source", "label": "Code C, C++, CUDA, Fortran ou Python"})
    elif not any(any(item["path"] == p.rstrip("/") or item["path"].startswith(p.rstrip("/") + "/")
                     for p in contract["editable_paths"]) and editable_file(item["path"])
                 and not build_file(item["path"]) for item in inventory) and contract["editable_paths"]:
        missing.append({"field": "editable_paths", "label": "Le périmètre modifiable ne contient aucun fichier source"})
    for name in contract["editable_paths"]:
        prefix = name.rstrip("/")
        if not any(item["path"] == prefix or item["path"].startswith(prefix + "/")
                   for item in inventory):
            missing.append({"field": "editable_paths", "label": f"Chemin absent : {name}"})
    return missing


def project_view(record: dict) -> dict:
    record = {**record, "contract": {"model": MODEL, "reasoning_effort": EFFORT,
                                    "search": search_settings({}), "generator_pool": [],
                                    "evolution": evolution_settings({}), "seed": DEFAULT_SEED,
                                    "search_remeasure": DEFAULT_SEARCH_REMEASURE,
                                    "holdout_benchmark_command": "", "tuned_build_command": "",
                                    "output_ignore_pattern": "", **LATER_FIELDS, **record["contract"]}}
    missing = missing_fields(record["contract"], record["files"])
    if RETIRED_SETTINGS.intersection(record["contract"]):
        missing.append({"field": "migration", "label": RETIREMENT_MESSAGE})
    return {**record, "missing": missing, "ready": not missing,
            "model": record["contract"]["model"], "effort": record["contract"]["reasoning_effort"],
            "state": "needs_input" if missing else "ready"}


class Projects:
    def __init__(self, store: Store):
        self.store = store

    def _discard_created(self, folder: Path) -> None:
        """Remove only this operation's UUID directory within the application store."""
        verified = contained(self.store.root, folder.relative_to(self.store.root).as_posix())
        if verified.resolve() == self.store.root.resolve():
            raise AppError("Le dossier de l'application ne peut pas être supprimé.")
        shutil.rmtree(verified)

    def import_files(self, name: str, uploads: list[tuple[str, bytes]]) -> dict:
        if not name.strip() or len(name.strip()) > 100:
            raise AppError("Donnez au projet un nom de 1 à 100 caractères.")
        files, ignored = unpack(uploads)
        identifier = uuid.uuid4().hex
        root = contained(self.store.root, f"projects/{identifier}")
        root.mkdir(parents=True)
        inventory = []
        try:
            for relative, content in files:
                destination = contained(root / "source", relative)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
                inventory.append({"path": relative, "bytes": len(content),
                                  "sha256": hashlib.sha256(content).hexdigest()})
            inventory.sort(key=lambda item: item["path"])
            record = self.store.create("project", {
                "name": name.strip(), "files": inventory, "ignored_files": ignored,
                "total_bytes": sum(item["bytes"] for item in inventory),
                "contract": infer_contract(files), "attachments": [],
                "language": languages(n for n, _ in files),
            }, identifier)
        except Exception:
            # This UUID folder was created by this operation, never an imported user directory.
            self._discard_created(root)
            raise
        return project_view(record)

    def update(self, identifier: str, contract: dict) -> dict:
        # A body without an optional field keeps the chosen value; the default value removes it.
        kept_fields = [key for key in sorted(OPTIONAL_CONTRACT_FIELDS)
                       if isinstance(contract, dict) and key not in contract]
        contract = validate_contract(contract)

        def save(payload):
            kept = {key: payload["contract"][key] for key in kept_fields if payload["contract"].get(key)}
            return {**payload, "contract": {**contract, **kept}}

        return project_view(self.store.mutate(identifier, save, kind="project"))

    def attach(self, identifier: str, role: str, filename: str, data: bytes) -> dict:
        if role not in {"statement", "test_data"} or not data or len(data) > MAX_FILE:
            raise AppError("Document vide, trop volumineux ou de type inconnu.")
        name = relative_name(filename)
        if "/" in name:
            raise AppError("Le document doit avoir un nom de fichier simple.")
        self.store.get(identifier, "project")
        folder = contained(self.store.root, f"projects/{identifier}/attachments")
        folder.mkdir(exist_ok=True)
        stored = uuid.uuid4().hex + Path(name).suffix.lower()
        atomic_bytes(folder / stored, data)
        def append(payload):
            payload["attachments"].append({"name": name, "role": role, "stored": stored,
                                           "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            return payload
        return project_view(self.store.mutate(identifier, append, kind="project"))

    def prepare(self, identifier: str) -> dict:
        project = project_view(self.store.get(identifier, "project"))
        validate_contract(project["contract"])
        if not project["ready"]:
            raise AppError("Complétez le contrat de vérification avant de préparer la mission.")
        mission_id = uuid.uuid4().hex
        folder = contained(self.store.root, f"prepared/{mission_id}")
        folder.mkdir(parents=True)
        contract = {
            "schema": "forest-app-project-v1", "mission_id": mission_id,
            "name": project["name"], "model": project["model"], "reasoning_effort": project["effort"],
            "execution": "ROMEO", "memory": "fresh", "submitted": False,
            "verification": "not_run", "contract": project["contract"],
            "files": project["files"], "attachments": project["attachments"],
        }
        source = contained(self.store.root, f"projects/{identifier}")
        try:
            with zipfile.ZipFile(folder / "input.zip", "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("forest-project.json", json.dumps(contract, ensure_ascii=False, indent=2))
                archive.writestr("README.md", "# Mission préparée\n\n"
                    "Ce dossier contient le code initial et un contrat, pas un résultat optimisé.\n"
                    "Aucun job ROMEO n'a été soumis et aucune vérification n'a été exécutée.\n"
                    "Le connecteur de soumission et le profil d'évaluation devront être configurés "
                    "avant une exécution.\n")
                for item in project["files"]:
                    path = contained(source / "source", item["path"])
                    data = path.read_bytes()
                    if hashlib.sha256(data).hexdigest() != item["sha256"]:
                        raise AppError("Le projet sauvegardé a changé ; importez une nouvelle copie.")
                    archive.writestr("source/" + item["path"], data)
                for item in project["attachments"]:
                    data = contained(source / "attachments", item["stored"]).read_bytes()
                    if hashlib.sha256(data).hexdigest() != item["sha256"]:
                        raise AppError("Un document sauvegardé a changé.")
                    archive.writestr("attachments/" + item["stored"], data)
            return self.store.create("prepared", {
                "name": project["name"], "project_id": identifier, "state": "prepared",
                "contract": contract, "target": project["contract"]["target"],
                "submitted": False,
            }, mission_id)
        except Exception:
            self._discard_created(folder)
            raise

    def migrate(self, identifier: str) -> dict:
        """Copy a historical project into a new contract; preserve its record/files."""
        record = self.store.get(identifier, "project")
        if not RETIRED_SETTINGS.intersection(record["contract"]):
            raise AppError("Ce projet utilise déjà le contrat courant.")
        contract = validate_contract(without_retired(record["contract"]))
        source = contained(self.store.root, "projects/" + identifier)
        new_id = uuid.uuid4().hex
        destination = contained(self.store.root, "projects/" + new_id)
        destination.mkdir(parents=True)
        entries = [("source/" + item["path"], item["sha256"]) for item in record["files"]]
        entries += [("attachments/" + item["stored"], item["sha256"]) for item in record["attachments"]]
        try:
            for name, expected in entries:
                content = contained(source, name).read_bytes()
                if hashlib.sha256(content).hexdigest() != expected:
                    raise AppError("Une source historique a changé ; migration refusée.")
                atomic_bytes(contained(destination, name), content)
            (destination / "attachments").mkdir(exist_ok=True)
            payload = {**self.store.payload(record), "contract": contract,
                       "migration_from": identifier, "name": record["name"] + " · nouveau contrat"}
            return project_view(self.store.create("project", payload, new_id))
        except Exception:
            self._discard_created(destination)
            raise
