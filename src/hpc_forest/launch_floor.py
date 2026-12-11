"""Launch floor: the time of the measured command when the program does nothing.

Forest times a whole command: shell, process launch, dynamic loading, then the
computation. A candidate close to this floor cannot gain much more, whatever the
search policy or the knowledge given to the models. A study on a task whose
programs reach the floor cannot tell its arms apart.

The floor replaces the project's executable with an empty C program built by the
local C compiler, then runs the unchanged benchmark command in a copy of the
project. It is a lower bound for C programs; C++ and CUDA programs also load
their runtime libraries. Measurements are interleaved in random order.
"""
from __future__ import annotations

import random
import shlex
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from .core import ForestError

SCHEMA = "hpc-forest-launch-floor-v1"
NOOP_C = "int main(void) { return 0; }\n"
# Below this reference/floor ratio, a good optimization reaches the floor.
LOW_CEILING = 20.0
# A program whose time is at most twice the floor has less than x2 left.
SATURATED_REMAINING = 2.0


def binary_from_command(benchmark_command: str) -> str:
    """The executable a benchmark command launches directly, as the web app requires."""
    try:
        first = shlex.split(benchmark_command)[0]
    except (ValueError, IndexError) as exc:
        raise ForestError("The benchmark command names no executable") from exc
    if not first.startswith("./") and "/" not in first:
        raise ForestError("The benchmark command must launch the project executable directly")
    first = first[2:] if first.startswith("./") else first
    if not first or first.startswith("/") or ".." in Path(first).parts:
        raise ForestError("The executable must be a relative path inside the project")
    return first


def _shell(command: str, cwd: Path, timeout: float, what: str) -> float:
    start = time.perf_counter()
    try:
        result = subprocess.run(["bash", "-euc", command], cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ForestError(f"{what} exceeded {timeout:g} s") from exc
    elapsed = time.perf_counter() - start
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()[-400:]
        raise ForestError(f"{what} failed with exit code {result.returncode}: {detail}")
    return elapsed


def _noop(target: Path, compiler: str, timeout: float) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run([compiler, "-O2", "-x", "c", "-", "-o", str(target)], input=NOOP_C.encode(),
                                capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ForestError(f"Cannot build the empty program with {compiler}") from exc
    if result.returncode or not target.is_file():
        raise ForestError(f"Cannot build the empty program with {compiler}: "
                          + result.stderr.decode(errors="replace").strip()[-400:])


def _summary(times: list[float], floor: float) -> dict:
    median = statistics.median(times)
    return {"median_seconds": median, "min_seconds": min(times), "max_seconds": max(times),
            "floor_share": min(1.0, floor / median), "remaining_speedup": median / floor}


def measure(project: Path, *, build_command: str, benchmark_command: str, binary: str | None = None,
            candidates: dict[str, Path] | None = None, rounds: int = 21, compiler: str | None = None,
            timeout: float = 600.0, seed: int = 7) -> dict:
    """Time the reference, each candidate project and the empty program with the same command."""
    project = Path(project)
    if not project.is_dir():
        raise ForestError(f"Not a project folder: {project}")
    if not 3 <= rounds <= 1000:
        raise ForestError("rounds must be between 3 and 1000")
    binary = binary or binary_from_command(benchmark_command)
    compiler = compiler or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not compiler:
        raise ForestError("No C compiler found for the empty program")
    if {"reference", "floor"} & set(candidates or {}):
        raise ForestError("'reference' and 'floor' are reserved candidate names")
    folders = {"reference": project, **(candidates or {})}
    with tempfile.TemporaryDirectory(prefix="forest-floor-") as scratch:
        copies = {}
        for name, folder in [*folders.items(), ("floor", project)]:
            if not Path(folder).is_dir():
                raise ForestError(f"Not a project folder: {folder}")
            copy = Path(scratch) / f"p{len(copies)}"
            shutil.copytree(folder, copy, symlinks=True)
            copies[name] = copy
        for name, copy in copies.items():
            target = copy / binary
            if name == "floor":
                target.unlink(missing_ok=True)
                _noop(target, compiler, timeout)
            else:
                _shell(build_command, copy, timeout, f"Build of {name}")
                if not target.is_file():
                    raise ForestError(f"Build of {name} produced no {binary}")
        times = {name: [] for name in copies}
        for name, copy in copies.items():  # One unrecorded warm-up checks every command.
            _shell(benchmark_command, copy, timeout, f"Benchmark of {name}")
        rng = random.Random(seed)
        for _ in range(rounds):
            order = list(copies)
            rng.shuffle(order)
            for name in order:
                times[name].append(_shell(benchmark_command, copies[name], timeout, f"Benchmark of {name}"))
    floor = statistics.median(times["floor"])
    programs = {name: _summary(values, floor) for name, values in times.items() if name != "floor"}
    ceiling = programs["reference"]["remaining_speedup"]
    warnings = []
    if ceiling < LOW_CEILING:
        warnings.append(f"La référence ne dure que x{ceiling:.1f} le plancher : une bonne optimisation "
                        "l'atteint, et une étude sur cette tâche ne peut pas départager ses bras.")
    for name, summary in programs.items():
        if name != "reference" and summary["remaining_speedup"] <= SATURATED_REMAINING:
            warnings.append(f"{name} est à x{summary['remaining_speedup']:.2f} du plancher : "
                            "il reste moins de x2 à gagner.")
    return {"schema": SCHEMA, "rounds": rounds, "binary": binary, "compiler": compiler,
            "build_command": build_command, "benchmark_command": benchmark_command,
            "floor": {"median_seconds": floor, "min_seconds": min(times["floor"]),
                      "max_seconds": max(times["floor"])},
            "ceiling_speedup": ceiling, "programs": programs, "warnings": warnings}


def render(result: dict) -> str:
    """French summary for a terminal."""
    floor = result["floor"]["median_seconds"]
    lines = [f"Plancher de lancement (programme vide, même commande) : {floor * 1000:.2f} ms",
             f"Plafond de la référence : x{result['ceiling_speedup']:.1f} si le calcul devenait gratuit",
             "", "Programme | médiane | part du plancher | gain encore possible"]
    for name, item in result["programs"].items():
        lines.append(f"{name} | {item['median_seconds'] * 1000:.2f} ms | {item['floor_share']:.0%} | "
                     f"x{item['remaining_speedup']:.2f}")
    if result["warnings"]:
        lines += ["", *("Attention : " + warning for warning in result["warnings"])]
    return "\n".join(lines)
