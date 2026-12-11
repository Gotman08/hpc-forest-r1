"""Protected project adapter, executed only inside an allocated compute job."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath


def execution_environment(inherited: dict[str, str]) -> dict[str, str]:
    """Minimize accidental credential propagation; this is not an OS sandbox."""
    private = re.compile(r"(?:TOKEN|SECRET|PASSWORD|API_KEY|PRIVATE_KEY|CREDENTIAL)", re.I)
    return {key: value for key, value in inherited.items()
            if not private.search(key) and key not in {"CODEX_HOME", "SSH_AUTH_SOCK", "SSH_AGENT_PID",
                                                       "FOREST_STUDY_BROKER", "AWS_PROFILE"}}


# --------------------------------------------------------------- build files

# A candidate may change a build file's compiler and linker flags, never its commands,
# targets, sources or tests. Each changed statement must set flags from this vocabulary.
FLAG_VARIABLE = re.compile(r"(?i)^[A-Z0-9_]*(?:FLAGS|LIBS|OPT|OPTS|OPTIM|OPTIMIZE|ARCH)$")
FLAG_TOKEN = re.compile(r"^(?:-[A-Za-z0-9][A-Za-z0-9_=+.,:/@%-]*|\$[({][A-Za-z0-9_]+[)}])$")
# A reference to another variable stays a reference to flags.
# Flags that inject code or files into every compilation, rename outputs or swap tools.
UNSAFE_FLAG = re.compile(r"^-(?:include|imacros|B|specs|-specs|fplugin|wrapper|o$|x$|Xlinker|Wl,.*--(?:wrap|defsym))")
MAKE_ASSIGNMENT = re.compile(
    r"^\s*(?:override\s+|export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:::=|:=|\+=|\?=|=)\s*(.*?)\s*$")
CMAKE_FLAG_VARIABLE = re.compile(
    r"^CMAKE_(?:(?:C|CXX|Fortran|CUDA)_FLAGS|(?:EXE|SHARED|MODULE)_LINKER_FLAGS)(?:_[A-Z]+)?$")
CMAKE_SETTINGS = {"CMAKE_BUILD_TYPE": re.compile(r"^(?:Release|RelWithDebInfo|MinSizeRel|Debug)$"),
                  "CMAKE_INTERPROCEDURAL_OPTIMIZATION": re.compile(r"^(?:ON|OFF|TRUE|FALSE)$", re.I),
                  "CMAKE_CUDA_ARCHITECTURES": re.compile(r"^[0-9a-z;-]+$")}
CMAKE_OPTION_COMMANDS = {"add_compile_options", "add_link_options",
                         "target_compile_options", "target_link_options"}
CMAKE_SCOPES = {"PRIVATE", "PUBLIC", "INTERFACE", "BEFORE"}
CMAKE_LIBRARIES = {"OpenMP::OpenMP_C", "OpenMP::OpenMP_CXX", "OpenMP::OpenMP_Fortran", "m"}


def _flags(values) -> bool:
    tokens = [token for value in values for token in value.split()]
    return all(FLAG_TOKEN.fullmatch(t) and not UNSAFE_FLAG.match(t) for t in tokens)


def make_statements(text: str) -> list[str]:
    """Logical lines of a Makefile: continuations joined, comments and blank lines dropped."""
    lines, current = [], ""
    for raw in text.splitlines():
        current += raw.rstrip()
        if current.endswith("\\"):
            current = current[:-1] + " "
            continue
        if current.strip() and not current.lstrip().startswith("#"):
            lines.append(current)
        current = ""
    if current.strip():
        lines.append(current)
    return lines


def make_flag_statement(line: str) -> bool:
    match = MAKE_ASSIGNMENT.match(line)
    return bool(match and not line.startswith("\t") and FLAG_VARIABLE.match(match.group(1))
                and _flags([match.group(2)]))


ARGUMENT_SEPARATOR = "\x1f"  # Keeps a quoted argument with spaces whole in a normalized statement.


def cmake_statements(text: str) -> list[str]:
    """CMake command invocations, each normalized to name(arg arg ...), comments removed."""
    result, i, length = [], 0, len(text)
    while i < length:
        if text[i] == "#":
            end = text.find("\n", i)
            i = length if end < 0 else end
            continue
        match = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\s*\(").match(text, i)
        if not match:
            i += 1
            continue
        name, depth, k, args, word, quoted = match.group(0).split("(")[0].strip(), 1, match.end(), [], "", False
        while k < length and depth:
            char = text[k]
            if quoted:
                word += char
                if char == '"' and text[k - 1] != "\\":
                    quoted = False
            elif char == '"':
                quoted, word = True, word + char
            elif char == "#" :
                end = text.find("\n", k)
                k = length if end < 0 else end
                continue
            elif char == "(":
                depth, word = depth + 1, word + char
            elif char == ")":
                depth -= 1
                if depth:
                    word += char
            elif char.isspace():
                if word:
                    args.append(word)
                word = ""
            else:
                word += char
            k += 1
        if word:
            args.append(word)
        result.append(name.lower() + "(" + ARGUMENT_SEPARATOR.join(args) + ")")
        i = k
    return result


def cmake_flag_statement(statement: str) -> bool:
    name, _, rest = statement.partition("(")
    args = [a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a
            for a in rest[:-1].split(ARGUMENT_SEPARATOR) if a]
    # Generator expressions are refused; a ${...} reference may only read a CMake flags variable.
    if any("$<" in a or any(not CMAKE_FLAG_VARIABLE.match(v) for v in re.findall(r"\$\{([^}]*)\}", a))
           for a in args):
        return False
    if name == "set" and args:
        variable, values = args[0], [a for a in args[1:] if a not in {"CACHE", "STRING", "FORCE", ""}]
        if CMAKE_FLAG_VARIABLE.match(variable):
            return _flags(values)
        return variable in CMAKE_SETTINGS and len(values) == 1 and bool(CMAKE_SETTINGS[variable].match(values[0]))
    if name == "string" and len(args) >= 3 and args[0] == "APPEND" and CMAKE_FLAG_VARIABLE.match(args[1]):
        return _flags(args[2:])
    if name in CMAKE_OPTION_COMMANDS:
        values = args[1:] if name.startswith("target_") else args
        return _flags([a for a in values if a not in CMAKE_SCOPES])
    if name == "find_package" and args[:1] == ["OpenMP"]:
        return all(a in {"OpenMP", "REQUIRED", "COMPONENTS", "C", "CXX", "Fortran"} for a in args)
    if name == "target_link_libraries" and len(args) >= 2:
        return all(a in CMAKE_SCOPES or a in CMAKE_LIBRARIES for a in args[1:])
    return False


def build_changes(name: str, original: str, candidate: str, added=()) -> str | None:
    """The first change that is not a flags statement, or None when only flags changed.

    added holds the candidate's new source files, relative to the build file's folder: a
    source list, a dependency rule or a compiler call may name them, and nothing else.
    """
    from difflib import SequenceMatcher

    cmake = Path(name).name.casefold() == "cmakelists.txt" or name.casefold().endswith(".cmake")
    parse, allowed = (cmake_statements, cmake_flag_statement) if cmake else (make_statements, make_flag_statement)
    new = new_file_tokens(added)
    before, after = parse(original), parse(candidate)
    for tag, i1, i2, j1, j2 in SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace" and i2 - i1 == j2 - j1:
            # A command line, such as a compiler call in a recipe, may gain or lose flags.
            pairs = list(zip(before[i1:i2], after[j1:j2], strict=True))
            if all((cmake_sources_only(old, candidate_line, new) if cmake else flags_only(old, candidate_line, new))
                   or (allowed(old) and allowed(candidate_line)) for old, candidate_line in pairs):
                continue
        for statement in before[i1:i2]:
            if not allowed(statement):
                return statement
        for statement in after[j1:j2]:
            if not allowed(statement) and not new_source_statement(statement, new, cmake):
                return statement
    return None


def flags_only(before: str, after: str, new=frozenset()) -> bool:
    """The two lines differ only by compiler flags, or by names of the candidate's new sources."""
    from difflib import SequenceMatcher

    if before[:1].isspace() != after[:1].isspace():
        return False
    old, candidate = before.split(), after.split()
    for tag, i1, i2, j1, j2 in SequenceMatcher(a=old, b=candidate, autojunk=False).get_opcodes():
        if tag == "equal" or _flags([*old[i1:i2], *candidate[j1:j2]]):
            continue
        if not (tag == "insert" and new and all(names_new_file(t, new) for t in candidate[j1:j2])):
            return False
    return True


# A new source file may appear in the build file under its name, its path or its object.
SOURCE_LIST_VARIABLE = re.compile(r"(?i)(?:SRC|SOURCE|OBJ|OBJECT|FILE|MODULE|MOD)S?")
OBJECT_TOKEN = re.compile(r"^(?:[A-Za-z0-9_.$(){}-]+/)*[A-Za-z0-9_.+-]+$")


def new_file_tokens(added) -> frozenset:
    names = set()
    for path in added:
        pure = PurePosixPath(path)
        names.update({pure.name, pure.stem + ".o", pure.stem + ".mod"})
    return frozenset(names)


def names_new_file(token: str, new) -> bool:
    token = token.strip('"')
    return bool(OBJECT_TOKEN.fullmatch(token)) and token.rsplit("/", 1)[-1] in new


def _object(token: str) -> bool:
    return bool(OBJECT_TOKEN.fullmatch(token)) and "." in token.rsplit("/", 1)[-1]


def new_source_statement(statement: str, new, cmake: bool) -> bool:
    """An added Make append, dependency rule or CMake target_sources that names new files only."""
    if not new:
        return False
    if cmake:
        name, _, rest = statement.partition("(")
        args = [a for a in rest[:-1].split(ARGUMENT_SEPARATOR) if a]
        files = [a for a in args[1:] if a not in CMAKE_SCOPES]
        return name == "target_sources" and bool(files) and all(names_new_file(a, new) for a in files)
    if statement.startswith("\t"):
        return False
    match = MAKE_ASSIGNMENT.match(statement)
    if match:
        values = match.group(2).split()
        return (bool(SOURCE_LIST_VARIABLE.search(match.group(1))) and bool(values)
                and all(names_new_file(v, new) for v in values))
    targets, colon, prerequisites = statement.partition(":")
    if not colon or "=" in statement or ";" in statement:
        return False
    # A dependency rule without a recipe: its targets are new objects, its prerequisites objects.
    return (bool(targets.split()) and all(names_new_file(t, new) for t in targets.split())
            and all(_object(p) for p in prerequisites.split()))


def cmake_sources_only(before: str, after: str, new) -> bool:
    """A CMake statement that gains new source files of the candidate, and nothing else."""
    from difflib import SequenceMatcher

    old_name, _, old_rest = before.partition("(")
    name, _, rest = after.partition("(")
    if not new or name != old_name or name not in {"add_executable", "add_library", "target_sources", "set", "list"}:
        return False
    old, candidate = old_rest[:-1].split(ARGUMENT_SEPARATOR), rest[:-1].split(ARGUMENT_SEPARATOR)
    for tag, _, _, j1, j2 in SequenceMatcher(a=old, b=candidate, autojunk=False).get_opcodes():
        if tag != "equal" and not (tag == "insert" and all(names_new_file(a, new) for a in candidate[j1:j2])):
            return False
    return True


# ------------------------------------------------------------------- Python


def interpreter_directory(build: Path, packages: str | None = None) -> Path:
    """python and python3 for the project: the interpreter that runs Forest (numpy, scipy).

    A wrapper, not a link: a virtual environment is found from the path the interpreter
    is started with, so a link would start Python without the environment's packages.
    packages is the folder where the job installed the project's own pip packages.
    """
    folder = build / "forest-bin"
    folder.mkdir(exist_ok=True)
    path = "export PYTHONPATH=" + shlex_quote(packages) + "\n" if packages else ""
    for name in ("python", "python3"):
        wrapper = folder / name
        if not wrapper.is_file():
            wrapper.write_text("#!/bin/sh\n" + path + "exec " + shlex_quote(sys.executable) + ' "$@"\n',
                               encoding="utf8")
            wrapper.chmod(0o755)
    return folder


def shlex_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def python_sources(project: Path) -> dict[str, str]:
    return {path.relative_to(project).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(project.rglob("*.py")) if path.is_file() and not path.is_symlink()}


def verify_python_sources(project: Path, build: Path) -> None:
    """A Python program that rewrites its own modules could hand a later run a result."""
    recorded = build / "python-sources.json"
    if not recorded.is_file():
        raise ValueError("Python sources were not recorded by the protected build")
    if json.loads(recorded.read_text(encoding="utf8")) != python_sources(project):
        raise ValueError("The candidate changed its own Python sources while it ran")


# --------------------------------------------------------------- result files

INLINE_OUTPUT = 1024 * 1024  # Larger result files are compared by digest, exactly.


def clear_outputs(project: Path, names: list[str]) -> None:
    for name in names:
        path = project / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("A result file must be a regular file: " + name)
        path.unlink(missing_ok=True)


def append_outputs(project: Path, names: list[str], log: Path) -> None:
    """Add each result file to the run's output, so the comparison with the original covers it."""
    with log.open("ab") as output:
        for name in names:
            path = project / name
            output.write(b"\n=== forest result file " + name.encode("utf8") + b" ===\n")
            if path.is_symlink() or not path.is_file():
                output.write(b"missing\n")
                continue
            data = path.read_bytes()
            output.write(data if len(data) <= INLINE_OUTPUT else
                         ("sha256 " + hashlib.sha256(data).hexdigest() + " bytes " + str(len(data)) + "\n").encode())


# ------------------------------------------------------------------ the runner

PROTECTED_PARTS = {"test", "tests", "validation"}


def new_file_allowed(rules: dict | None, name: str, original: Path) -> bool:
    """A new source file inside an editable folder, outside tests, that the original lacks."""
    if not rules:
        return False
    path = PurePosixPath(name)
    parent = path.parent.as_posix() if path.parent.as_posix() != "." else ""
    return (path.suffix.lower() in rules["suffixes"] and not (original / name).exists()
            and not any(part.casefold() in PROTECTED_PARTS for part in path.parts)
            and (parent in rules["folders"] or any(name.startswith(tree + "/") for tree in rules["trees"])))



def executable_scripts(project: Path) -> None:
    """A browser upload loses execution rights: a file that starts with #! runs again as ./script."""
    for path in project.rglob("*"):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                if stream.read(2) == b"#!":
                    path.chmod(path.stat().st_mode | 0o111)


def run(phase: str, trusted: Path, worktree: Path, build: Path, evaluation_phase="search"):
    spec = json.loads((trusted / "project.json").read_text(encoding="utf8"))
    project = build / "project"
    python = spec.get("runtime") == "python"
    env = {**execution_environment(dict(os.environ)), "FOREST_PHASE": evaluation_phase, "FOREST_PROJECT": str(project),
           "FOREST_ATTACHMENTS": str(trusted / "attachments")}
    # The engine's own import path never reaches the project's programs.
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(name, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PATH"] = str(interpreter_directory(build, spec.get("python_path"))) + os.pathsep + env.get("PATH", os.defpath)
    if spec.get("mpi"):
        # mpirun starts the processes on this node: inside Slurm's step it would ask Slurm
        # for slots the mission's single task does not have.
        for name in [key for key in env if key.startswith(("SLURM_", "PMI_", "PMIX_"))]:
            env.pop(name)
    if phase in ("build", "tuned-build"):
        project.mkdir(parents=True, exist_ok=False)
        shutil.copytree(trusted / "original", project, dirs_exist_ok=True)
        allowed = set(spec["editable_files"])
        build_files = set(spec.get("build_files", []))
        names = []
        for source in sorted((worktree / "src").rglob("*")):
            if source.is_symlink():
                raise ValueError("Candidate symlink refused")
            if source.is_file():
                names.append(source.relative_to(worktree / "src").as_posix())
        added = [name for name in names if name not in allowed]
        rules = spec.get("new_files")
        for name in added:
            if not new_file_allowed(rules, name, trusted / "original"):
                raise ValueError("Candidate changed an unapproved file: " + name)
        if added and len(added) > rules["max"]:
            raise ValueError(f"Candidate added {len(added)} files; at most {rules['max']} new files are accepted")
        for name in names:
            source = worktree / "src" / name
            if name in build_files:
                folder = PurePosixPath(name).parent.as_posix()
                local = [PurePosixPath(n).relative_to(folder).as_posix() if folder != "." else n
                         for n in added if folder == "." or n.startswith(folder + "/")]
                change = build_changes(name, (trusted / "original" / name).read_text(encoding="utf8", errors="replace"),
                                       source.read_text(encoding="utf8", errors="replace"), local)
                if change is not None:
                    raise ValueError("Candidate changed " + name + " beyond compiler and linker flags: "
                                     + change[:300])
            target = project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        executable_scripts(project)
        command = spec["contract"]["build_command" if phase == "build" else "tuned_build_command"]
    else:
        command = spec["contract"][{"check": "test_command", "benchmark": "benchmark_command",
                                    "holdout": "holdout_benchmark_command"}[phase]]
        if python:
            verify_python_sources(project, build)
    measured = phase in ("benchmark", "holdout")
    outputs = spec.get("output_files", []) if measured else []
    clear_outputs(project, outputs)
    # Each timed run keeps its own output, so the evaluator can compare it with the
    # reference's; the cumulative log remains for diagnosis.
    run_log = build / (phase + "-run.log")
    started = time.perf_counter()
    with run_log.open("wb") as output:
        result = subprocess.run(["bash", "-euc", command], cwd=project, env=env,
                                stdout=output, stderr=subprocess.STDOUT, check=False)
    elapsed = time.perf_counter() - started
    if outputs and not result.returncode:
        append_outputs(project, outputs, run_log)
    with (build / (phase + "-output.log")).open("ab") as history:
        history.write(run_log.read_bytes())
    if result.returncode:
        print((build / (phase + "-output.log")).read_text(errors="replace")[-12000:], file=sys.stderr)
        return 1
    if phase in ("build", "tuned-build"):
        binary = project / spec["binary"]
        if python:
            if not binary.is_file() or binary.is_symlink():
                raise ValueError("The measured Python script is missing from the project: " + spec["binary"])
            (build / "python-sources.json").write_text(json.dumps(python_sources(project)), encoding="utf8")
        elif not binary.is_file() or binary.is_symlink() or binary.read_bytes()[:4] != b"\x7fELF":
            raise ValueError("The benchmark command must name the ELF executable built by this project")
        print(json.dumps({"executable_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}))
    elif phase == "check":
        if python:
            verify_python_sources(project, build)
        # One protected test-command suite. Individual assertions belong to the user's tests.
        print(json.dumps({"correct": True, "cases": 1, "scope": "provided_test_command"}))
    else:
        if python:
            verify_python_sources(project, build)
        print(json.dumps({"seconds": elapsed, "metric": (
            "benchmark_command_wall_seconds" if phase == "benchmark" else "holdout_benchmark_command_wall_seconds")}))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["build", "tuned-build", "check", "benchmark", "holdout"])
    parser.add_argument("trusted", type=Path)
    parser.add_argument("worktree", type=Path)
    parser.add_argument("build", type=Path)
    parser.add_argument("evaluation_phase")
    args = parser.parse_args()
    try:
        sys.exit(run(args.phase, args.trusted, args.worktree, args.build, args.evaluation_phase))
    except ValueError as exc:  # The candidate broke the protected project rules.
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except OSError as exc:  # Storage or tooling failed: not the candidate's fault.
        print(str(exc), file=sys.stderr)
        sys.exit(70)

