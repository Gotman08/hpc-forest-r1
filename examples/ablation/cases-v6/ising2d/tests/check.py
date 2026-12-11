"""Vérification du modèle d'Ising 2D : oracle Python indépendant, sortie exacte."""
from __future__ import annotations

import json
import math
import subprocess
import sys

FULL = [(2, 0, 440, 0), (2, 5, 1, 3), (3, 4, 2000, 5), (5, 7, 440, 1000000), (8, 6, 300, 11), (13, 5, 700, 42),
        (16, 3, 440, 7)]
SUMMARY = [(40, 8, 440, 3), (64, 3, 1200, 999)]
INVALID = [[], ["5", "1", "440"], ["1", "1", "440", "1"], ["4097", "1", "440", "1"], ["5", "-1", "440", "1"],
           ["5", "10001", "440", "1"], ["5", "1", "0", "1"], ["5", "1", "2001", "1"], ["5", "1", "440", "-1"],
           ["5", "1", "440", "1000001"], ["5", "1", "440", "1", "partial"], ["5", "1", "440", "1", "full", "x"],
           ["5x", "1", "440", "1"], ["5", "1", "0.44", "1"], ["", "1", "440", "1"]]
MASK, MASK64 = 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF


def mix(t, seed):
    x = ((t * 0x9E3779B1) & MASK) ^ ((seed * 0x85EBCA77) & MASK)
    x ^= x >> 16
    x = (x * 0x7FEB352D) & MASK
    x ^= x >> 15
    x = (x * 0x846CA68B) & MASK
    x ^= x >> 16
    return x


def expected(size, sweeps, beta_milli, seed):
    state = (seed * 0x9E3779B97F4A7C15 + 1) & MASK64

    def uniform():
        nonlocal state
        state ^= state >> 12
        state ^= (state << 25) & MASK64
        state ^= state >> 27
        return (((state * 0x2545F4914F6CDD1D) & MASK64) >> 11) * 2.0 ** -53

    s = [[1 if mix(i * size + j, seed) & 1 else -1 for j in range(size)] for i in range(size)]

    def energy():
        return -sum(s[i][j] * (s[(i + 1) % size][j] + s[i][(j + 1) % size]) for i in range(size) for j in range(size))

    beta = beta_milli / 1000.0
    accepted, lowest, msum = 0, energy(), 0
    for _ in range(sweeps):
        for i in range(size):
            for j in range(size):
                delta = 2 * s[i][j] * (s[i - 1][j] + s[(i + 1) % size][j] + s[i][j - 1] + s[i][(j + 1) % size])
                draw = uniform()
                if delta <= 0 or draw < math.exp(-beta * delta):
                    s[i][j] = -s[i][j]
                    accepted += 1
        lowest = min(lowest, energy())
        msum += sum(map(sum, s))
    return ({"size": size, "sweeps": sweeps, "accepted": accepted, "magnetization": sum(map(sum, s)),
             "energy": energy(), "lowest_energy": lowest, "magnetization_sum": msum},
            "".join("+" if v > 0 else "-" for row in s for v in row))


def run(binary, args):
    return subprocess.run([binary, *args], capture_output=True, text=True, timeout=60, check=False)


def main():
    binary = sys.argv[1]
    failures = []
    for case in FULL + SUMMARY:
        full = case in FULL
        result = run(binary, [str(v) for v in case] + (["full"] if full else []))
        try:
            output = json.loads(result.stdout)
            summary, spins = expected(*case)
            ok = (result.returncode == 0 and not result.stderr
                  and output == ({**summary, "spins": spins} if full else summary))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            failures.append({"case": case, "full": full, "returncode": result.returncode})
    for args in INVALID:
        result = run(binary, args)
        if result.returncode != 2 or result.stdout:
            failures.append({"args": args, "returncode": result.returncode})
    print(json.dumps({"correct": not failures, "cases": len(FULL) + len(SUMMARY) + len(INVALID),
                      "failures": failures}))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
