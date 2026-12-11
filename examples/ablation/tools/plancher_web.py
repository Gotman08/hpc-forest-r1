"""Plancher de lancement des tâches de l'étude recherche web, à lancer sur ROMEO avant l'étude.

Pour chaque tâche : compile la référence avec la commande du contrat, passe ses tests, mesure
la commande de mesure ; compile un témoin connu plus rapide et vérifie qu'il rend la même
sortie ; mesure un programme vide lancé de la même façon (le plancher). Sort en erreur si une
tâche ne laisse pas une marge nette au-dessus du plancher : l'étude ne doit pas partir.

Usage : python plancher_web.py <racine du dépôt> <dossier de travail neuf>
"""
from __future__ import annotations

import json
import math
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROUNDS_FLOOR, ROUNDS = 11, 5
# Témoin : (fichier, commande de compilation, commande de mesure, comparaison avec la référence).
CANDIDATES = {
    "crible": ("crible_segments.cpp", "g++ -O2 -std=c++17 {src} -o witness",
               "./witness < data/benchmark.bin", "bytes"),
    "kepler": ("kepler_halley.c", "gcc -O2 -std=c11 {src} -o witness -lm",
               "./witness 8000000 4242", "json-close"),
    "tanimoto": ("tanimoto_popcnt.cpp", "g++ -O2 -std=c++17 {src} -o witness",
                 "./witness 32768 160 10 777", "json-equal"),
}
MINIMUM_REFERENCE = 0.3     # s : la référence doit dominer le lancement.
MINIMUM_REFERENCE_RATIO = 100
MINIMUM_WITNESS_RATIO = 4   # Un programme déjà rapide reste loin du plancher.


def timed(command: str, cwd: Path, rounds: int) -> tuple[float, bytes]:
    times, output = [], b""
    for _ in range(rounds):
        start = time.perf_counter()
        result = subprocess.run(["sh", "-c", command], cwd=cwd, capture_output=True, check=True)
        times.append(time.perf_counter() - start)
        output = result.stdout
    return statistics.median(times), output


def same(kind: str, reference: bytes, witness: bytes) -> bool:
    if kind == "bytes":
        return reference == witness
    a, b = json.loads(reference), json.loads(witness)
    if kind == "json-equal":
        return a == b
    return a.keys() == b.keys() and all(
        math.isclose(a[k], b[k], rel_tol=1e-9, abs_tol=1e-9) for k in a)


def main() -> int:
    root, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    work.mkdir(parents=True)
    spec = json.loads((root / "examples/ablation/spec-recherche-web-deepseek.json").read_text(encoding="utf8"))
    empty = work / "empty"
    empty.mkdir()
    (empty / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf8")
    subprocess.run(["gcc", "-O2", "main.c", "-o", "program"], cwd=empty, check=True)
    floor, _ = timed("./program > /dev/null", empty, ROUNDS_FLOOR)
    print(f"plancher : {floor * 1000:.2f} ms (programme vide, médiane de {ROUNDS_FLOOR})")
    failures = []
    for case in spec["cases"]:
        name = case["name"]
        folder = work / name
        shutil.copytree(root / "examples/ablation" / case["folder"], folder)
        subprocess.run(["sh", "-c", case["build_command"]], cwd=folder, check=True)
        test = subprocess.run(["sh", "-c", case["test_command"]], cwd=folder, capture_output=True, text=True)
        verdict = json.loads(test.stdout or "{}")
        measure = case["benchmark_command"].replace(" > /dev/null", "")
        reference, output = timed(measure, folder, ROUNDS)
        source, build, run, kind = CANDIDATES[name]
        shutil.copy(root / "examples/ablation/tools/floor-candidates-web" / source, folder / source)
        subprocess.run(["sh", "-c", build.format(src=source)], cwd=folder, check=True)
        witness, witness_output = timed(run, folder, ROUNDS)
        agree = same(kind, output, witness_output)
        print(f"{name} : tests {'ok' if test.returncode == 0 and verdict.get('correct') else 'ÉCHEC'}, "
              f"référence {reference * 1000:.1f} ms (x{reference / floor:.0f} du plancher), "
              f"témoin {source} {witness * 1000:.1f} ms (x{reference / witness:.1f} face à la référence, "
              f"x{witness / floor:.1f} du plancher), sortie {'identique' if agree else 'DIFFÉRENTE'}")
        if test.returncode != 0 or not verdict.get("correct"):
            failures.append(name + " : la référence échoue à ses tests " + test.stdout[:300])
        if reference < MINIMUM_REFERENCE or reference / floor < MINIMUM_REFERENCE_RATIO:
            failures.append(name + " : référence trop proche du plancher")
        if witness / floor < MINIMUM_WITNESS_RATIO or not agree:
            failures.append(name + " : témoin trop proche du plancher ou sortie différente")
    print(json.dumps({"floor_ms": floor * 1000, "failures": failures}, ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
