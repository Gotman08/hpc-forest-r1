"""Vérification du problème à N corps : oracle Python indépendant, tolérance relative 1e-9."""
from __future__ import annotations

import json
import math
import subprocess
import sys

FULL = [(2, 0, 0), (2, 3, 5), (3, 1, 1000000), (7, 4, 11), (16, 6, 42), (33, 3, 7)]
SUMMARY = [(80, 4, 3), (121, 2, 999)]
INVALID = [[], ["5"], ["5", "1"], ["1", "1", "1"], ["20001", "1", "1"], ["5", "-1", "1"], ["5", "1001", "1"],
           ["5", "1", "-1"], ["5", "1", "1000001"], ["5", "1", "1", "partial"], ["5", "1", "1", "full", "x"],
           ["5x", "1", "1"], ["5", "1.5", "1"], ["", "1", "1"]]
MASK = 0xFFFFFFFF
TOLERANCE = 1e-9
SOFT, DT = 0.01, 0.001


def mix(t, seed):
    x = ((t * 0x9E3779B1) & MASK) ^ ((seed * 0x85EBCA77) & MASK)
    x ^= x >> 16
    x = (x * 0x7FEB352D) & MASK
    x ^= x >> 15
    x = (x * 0x846CA68B) & MASK
    x ^= x >> 16
    return x


def accelerations(pos, mass):
    n = len(pos)
    acc = [[0.0, 0.0, 0.0] for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i != j:
                d = [pos[j][k] - pos[i][k] for k in range(3)]
                scale = mass[j] / (d[0] * d[0] + d[1] * d[1] + d[2] * d[2] + SOFT) ** 1.5
                for k in range(3):
                    acc[i][k] += d[k] * scale
    return acc


def energy(pos, vel, mass):
    n = len(pos)
    kinetic = sum(0.5 * mass[i] * sum(v * v for v in vel[i]) for i in range(n))
    potential = 0.0
    for i in range(n):
        for j in range(i + 1, n):
            d2 = sum((pos[j][k] - pos[i][k]) ** 2 for k in range(3))
            potential -= mass[i] * mass[j] / math.sqrt(d2 + SOFT)
    return kinetic + potential


def expected(n, steps, seed):
    pos = [[mix(3 * i + k, seed) % 2000001 / 1e6 - 1.0 for k in range(3)] for i in range(n)]
    vel = [[mix(3 * i + k, (seed + 7) & MASK) % 2001 / 1e4 - 0.1 for k in range(3)] for i in range(n)]
    mass = [1.0 + mix(i, (seed + 13) & MASK) % 100 / 100.0 for i in range(n)]
    initial = energy(pos, vel, mass)
    acc = accelerations(pos, mass)
    for _ in range(steps):
        for i in range(n):
            for k in range(3):
                vel[i][k] += 0.5 * DT * acc[i][k]
                pos[i][k] += DT * vel[i][k]
        acc = accelerations(pos, mass)
        for i in range(n):
            for k in range(3):
                vel[i][k] += 0.5 * DT * acc[i][k]
    summary = {"initial_energy": initial, "energy": energy(pos, vel, mass),
               "spread": sum(abs(c) for p in pos for c in p)}
    momentum = [sum(mass[i] * vel[i][k] for i in range(n)) for k in range(3)]
    state = [c for i in range(n) for c in (*pos[i], *vel[i])]
    return summary, momentum, state


def close(value, reference):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and abs(value - reference) <= TOLERANCE * max(1.0, abs(reference)))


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
            summary, momentum, state = expected(n, steps, seed)
            keys = {"n", "steps", "initial_energy", "energy", "momentum", "spread"} | ({"state"} if full else set())
            ok = (result.returncode == 0 and not result.stderr and set(output) == keys
                  and output["n"] == n and output["steps"] == steps
                  and all(close(output[k], v) for k, v in summary.items())
                  and len(output["momentum"]) == 3 and all(close(a, b) for a, b in zip(output["momentum"], momentum))
                  and (not full or (len(output["state"]) == 6 * n
                                    and all(close(a, b) for a, b in zip(output["state"], state)))))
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
