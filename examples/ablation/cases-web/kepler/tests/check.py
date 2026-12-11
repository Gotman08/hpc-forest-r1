"""Vérification de kepler : oracle Python indépendant (dichotomie), tolérance du contrat."""
from __future__ import annotations

import json
import math
import subprocess
import sys

PI = 3.14159265358979323846
TWO_PI = 2.0 * PI
# Petites et moyennes tailles, graines variées ; les plus grandes sans l'option full.
FULL = [(1, 0), (2, 5), (7, 1000000), (100, 41), (1000, 3), (2500, 999)]
SUMS_ONLY = [(20000, 7), (12345, 123456)]
INVALID = [[], ["5"], ["0", "1"], ["8388609", "1"], ["5", "-1"], ["5", "1000001"], ["5", "17", "partial"],
           ["5", "17", "full", "x"], ["5x", "1"], ["", "1"]]
MASK = 0xFFFFFFFF
TOLERANCE = 1e-9


def mix(t, seed):
    x = ((t * 0x9E3779B1) & MASK) ^ ((seed * 0x85EBCA77) & MASK)
    x ^= x >> 16
    x = (x * 0x7FEB352D) & MASK
    x ^= x >> 15
    x = (x * 0x846CA68B) & MASK
    x ^= x >> 16
    return x


def orbit(i, seed):
    mean = 2.0 * PI * (mix(2 * i, seed) / 4294967296.0)
    eccentricity = 0.99 * (mix(2 * i + 1, seed) / 4294967296.0)
    low, high = 0.0, TWO_PI  # E - e sin E - M croît strictement sur [0, 2 pi].
    for _ in range(64):
        middle = 0.5 * (low + high)
        if middle - eccentricity * math.sin(middle) - mean < 0.0:
            low = middle
        else:
            high = middle
    anomaly = 0.5 * (low + high)
    true = 2.0 * math.atan2(math.sqrt(1.0 + eccentricity) * math.sin(anomaly / 2.0),
                            math.sqrt(1.0 - eccentricity) * math.cos(anomaly / 2.0))
    return anomaly, true


def close(actual, expected, *, angle=False):
    if not isinstance(actual, (int, float)) or isinstance(actual, bool) or not math.isfinite(actual):
        return False
    gap = abs(actual - expected)
    if angle:  # 0 et 2 pi désignent le même angle.
        gap = min(gap, abs(gap - TWO_PI))
    return gap <= TOLERANCE * max(1.0, abs(expected))


def run(binary, args):
    return subprocess.run([binary, *args], capture_output=True, text=True, timeout=120, check=False)


def main():
    binary = sys.argv[1]
    failures = []
    for n, seed in FULL + SUMS_ONLY:
        full = (n, seed) in FULL
        result = run(binary, [str(n), str(seed)] + (["full"] if full else []))
        try:
            output = json.loads(result.stdout)
            oracle = [orbit(i, seed) for i in range(n)]
            sums = {"sum_E": sum(e for e, _ in oracle), "sum_nu": sum(v for _, v in oracle),
                    "weighted": sum((e + v) * (1 + i % 7) for i, (e, v) in enumerate(oracle))}
            keys = {"n", *sums} | ({"E", "nu"} if full else set())
            ok = (result.returncode == 0 and not result.stderr and set(output) == keys and output["n"] == n
                  and all(close(output[key], value) for key, value in sums.items()))
            if ok and full:
                ok = (len(output["E"]) == n and len(output["nu"]) == n
                      and all(close(a, e, angle=True) for a, (e, _) in zip(output["E"], oracle))
                      and all(close(a, v, angle=True) for a, (_, v) in zip(output["nu"], oracle)))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            failures.append({"n": n, "seed": seed, "full": full, "returncode": result.returncode})
    for args in INVALID:
        result = run(binary, args)
        if result.returncode != 2 or result.stdout:
            failures.append({"args": args, "returncode": result.returncode})
    print(json.dumps({"correct": not failures, "cases": len(FULL) + len(SUMS_ONLY) + len(INVALID),
                      "failures": failures}))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
