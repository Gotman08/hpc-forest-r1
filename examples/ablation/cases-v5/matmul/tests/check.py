"""Vérification du produit de matrices : oracle Python indépendant, sortie exacte."""
from __future__ import annotations

import json
import subprocess
import sys

# Tailles impaires et non multiples des tuiles usuelles, graines variées.
FULL = [(1, 0), (2, 5), (3, 7), (17, 19), (33, 23), (61, 3), (100, 41), (129, 1000000)]
CHECKSUM_ONLY = [(64, 7), (96, 999)]
INVALID = [[], ["5"], ["0", "1"], ["2049", "1"], ["5", "-1"], ["5", "1000001"], ["5", "17", "partial"],
           ["5", "17", "full", "x"]]
MASK = 0xFFFFFFFF


def mix(t, seed):
    x = ((t * 0x9E3779B1) & MASK) ^ ((seed * 0x85EBCA77) & MASK)
    x ^= x >> 16
    x = (x * 0x7FEB352D) & MASK
    x ^= x >> 15
    x = (x * 0x846CA68B) & MASK
    x ^= x >> 16
    return x


def expected(n, seed):
    a = [[mix(i * n + j, seed) % 13 - 6 for j in range(n)] for i in range(n)]
    b = [[mix(i * n + j, (seed + 1000003) & MASK) % 17 - 8 for j in range(n)] for i in range(n)]
    bt = list(zip(*b))
    return [sum(x * y for x, y in zip(row, col)) for row in a for col in bt]


def checksum(matrix):
    return sum(v * v * (1 + t % 7) for t, v in enumerate(matrix))


def run(binary, args):
    return subprocess.run([binary, *args], capture_output=True, text=True, timeout=60, check=False)


def main():
    binary = sys.argv[1]
    failures = []
    for n, seed in FULL + CHECKSUM_ONLY:
        full = (n, seed) in FULL
        result = run(binary, [str(n), str(seed)] + (["full"] if full else []))
        try:
            output = json.loads(result.stdout)
            oracle = expected(n, seed)
            ok = (result.returncode == 0 and not result.stderr and output["n"] == n
                  and output["checksum"] == checksum(oracle)
                  and (output["matrix"] == oracle if full else set(output) == {"n", "checksum"}))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            failures.append({"n": n, "seed": seed, "full": full, "returncode": result.returncode})
    for args in INVALID:
        result = run(binary, args)
        if result.returncode != 2 or result.stdout:
            failures.append({"args": args, "returncode": result.returncode})
    print(json.dumps({"correct": not failures, "cases": len(FULL) + len(CHECKSUM_ONLY) + len(INVALID),
                      "failures": failures}))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
