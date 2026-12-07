"""Vérification du produit de matrices : oracle Python indépendant, sortie complète exacte."""
from __future__ import annotations

import json
import subprocess
import sys

# Tailles impaires et non multiples des tuiles usuelles, plus des répétitions.
CASES = [(1, 0, 1), (2, 5, 2), (3, 7, 1), (17, 19, 2), (33, 23, 1), (61, 3, 1), (100, 41, 2), (129, 11, 1)]
INVALID = [[], ["0"], ["2049"], ["5", "-1"], ["5", "17", "0"], ["5", "17", "1", "partial"], ["5", "17", "1", "full", "x"]]


def expected(n, seed):
    a = [[(i * 17 + j * 3 + seed) % 13 - 6 for j in range(n)] for i in range(n)]
    b = [[(i * 5 + j * 11 + seed * 2) % 17 - 8 for j in range(n)] for i in range(n)]
    bt = list(zip(*b))
    return [sum(x * y for x, y in zip(row, col)) for row in a for col in bt]


def main():
    binary = sys.argv[1]
    failures = []
    for n, seed, repeats in CASES:
        result = subprocess.run([binary, str(n), str(seed), str(repeats), "full"],
                                capture_output=True, text=True, timeout=60, check=False)
        try:
            output = json.loads(result.stdout)
            oracle = expected(n, seed)
            ok = (result.returncode == 0 and not result.stderr and output["n"] == n
                  and output["matrix"] == oracle
                  and output["checksum"] == sum(x * (1 + i % 7) for i, x in enumerate(oracle)))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            failures.append({"n": n, "seed": seed, "repeats": repeats, "returncode": result.returncode})
    for args in INVALID:
        result = subprocess.run([binary, *args], capture_output=True, text=True, timeout=60, check=False)
        if result.returncode != 2 or result.stdout:
            failures.append({"args": args, "returncode": result.returncode})
    print(json.dumps({"correct": not failures, "cases": len(CASES) + len(INVALID), "failures": failures}))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
