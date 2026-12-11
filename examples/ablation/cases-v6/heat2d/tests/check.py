"""Vérification de l'équation de la chaleur 2D : oracle Python indépendant, tolérance relative 1e-10."""
from __future__ import annotations

import json
import subprocess
import sys

FULL = [(3, 0, 0), (3, 4, 9), (4, 1, 5), (7, 3, 11), (12, 9, 1000000), (17, 25, 42), (31, 6, 7)]
SUMMARY = [(64, 40, 3), (101, 12, 999)]
INVALID = [[], ["5"], ["5", "1"], ["2", "1", "1"], ["4097", "1", "1"], ["5", "-1", "1"], ["5", "10001", "1"],
           ["5", "1", "-1"], ["5", "1", "1000001"], ["5", "1", "1", "partial"], ["5", "1", "1", "full", "x"],
           ["5x", "1", "1"], ["5", "1.5", "1"], ["", "1", "1"]]
MASK = 0xFFFFFFFF
TOLERANCE = 1e-10


def mix(t, seed):
    x = ((t * 0x9E3779B1) & MASK) ^ ((seed * 0x85EBCA77) & MASK)
    x ^= x >> 16
    x = (x * 0x7FEB352D) & MASK
    x ^= x >> 15
    x = (x * 0x846CA68B) & MASK
    x ^= x >> 16
    return x


def expected(n, steps, seed):
    u = [[mix(i * n + j, seed) % 1001 / 1000.0 for j in range(n)] for i in range(n)]
    for _ in range(steps):
        nxt = [row[:] for row in u]
        for i in range(1, n - 1):
            for j in range(1, n - 1):
                c = u[i][j]
                nxt[i][j] = c + 0.2 * (u[i - 1][j] + u[i + 1][j] + u[i][j - 1] + u[i][j + 1] - 4.0 * c)
        u = nxt
    flat = [v for row in u for v in row]
    return {"sum": sum(flat), "sumsq": sum(v * v for v in flat), "center": u[n // 2][n // 2]}, flat


def close(value, reference):
    return isinstance(value, (int, float)) and abs(value - reference) <= TOLERANCE * max(1.0, abs(reference))


def run(binary, args):
    return subprocess.run([binary, *args], capture_output=True, text=True, timeout=60, check=False)


def main():
    binary = sys.argv[1]
    failures = []
    for n, steps, seed in FULL + SUMMARY:
        full = (n, steps, seed) in FULL
        result = run(binary, [str(n), str(steps), str(seed)] + (["full"] if full else []))
        try:
            output = json.loads(result.stdout)
            summary, field = expected(n, steps, seed)
            keys = {"n", "steps", "sum", "sumsq", "center"} | ({"field"} if full else set())
            ok = (result.returncode == 0 and not result.stderr and set(output) == keys
                  and output["n"] == n and output["steps"] == steps
                  and all(close(output[k], v) for k, v in summary.items())
                  and (not full or (len(output["field"]) == n * n
                                    and all(close(a, b) for a, b in zip(output["field"], field)))))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            failures.append({"n": n, "steps": steps, "seed": seed, "full": full, "returncode": result.returncode})
    for args in INVALID:
        result = run(binary, args)
        if result.returncode != 2 or result.stdout:
            failures.append({"args": args, "returncode": result.returncode})
    print(json.dumps({"correct": not failures, "cases": len(FULL) + len(SUMMARY) + len(INVALID),
                      "failures": failures}))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
