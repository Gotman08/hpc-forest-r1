"""Vérification de tanimoto : oracle Python indépendant, sortie exacte."""
from __future__ import annotations

import json
import subprocess
import sys
from fractions import Fraction

# Petites et moyennes tailles, k jusqu'au maximum et jusqu'à n, graines variées.
FULL = [(1, 1, 1, 0), (5, 3, 5, 7), (100, 4, 10, 41), (700, 3, 64, 1000000), (2000, 5, 7, 3)]
CHECKSUM_ONLY = [(3000, 12, 10, 999), (1500, 30, 1, 123)]
INVALID = [[], ["5", "1", "1"], ["0", "1", "1", "1"], ["65537", "1", "1", "1"], ["10", "0", "1", "1"],
           ["10", "1025", "1", "1"], ["10", "1", "0", "1"], ["100", "1", "65", "1"], ["3", "1", "4", "1"],
           ["10", "1", "1", "-1"], ["10", "1", "1", "1000001"], ["10", "1", "1", "1", "partial"],
           ["10", "1", "1", "1", "full", "x"], ["10x", "1", "1", "1"]]
MASK = 0xFFFFFFFF
WORDS = 32


def mix(t, seed):
    x = ((t * 0x9E3779B1) & MASK) ^ ((seed * 0x85EBCA77) & MASK)
    x ^= x >> 16
    x = (x * 0x7FEB352D) & MASK
    x ^= x >> 15
    x = (x * 0x846CA68B) & MASK
    x ^= x >> 16
    return x


def fingerprint(f, seed):
    density = mix(f, seed ^ 0x5BD1E995) % 4
    value = 0
    for w in range(WORDS):
        t = f * WORDS + w
        r = [(mix(6 * t + 2 * k, seed) << 32) | mix(6 * t + 2 * k + 1, seed) for k in range(3)]
        word = [r[0] & r[1] & r[2], r[0] & r[1], r[0], r[0] | r[1]][density]
        value |= word << (64 * w)
    return value


def ones(value):
    return bin(value).count("1")


def expected(n, q, k, seed):
    base = [fingerprint(i, seed) for i in range(n)]
    top = []
    for j in range(q):
        query = fingerprint(n + j, seed)
        hits = []
        for i, item in enumerate(base):
            common, joined = ones(query & item), ones(query | item)
            hits.append((Fraction(common, joined) if joined else Fraction(1), i, common, joined))
        hits.sort(key=lambda h: (-h[0], h[1]))
        top.append([[i, common, joined] for _, i, common, joined in hits[:k]])
    checksum = sum((j * k + r + 1) * (4096 * (row[0] + 1) + row[1])
                   for j, rows in enumerate(top) for r, row in enumerate(rows))
    return top, checksum


def run(binary, args):
    return subprocess.run([binary, *args], capture_output=True, text=True, timeout=120, check=False)


def main():
    binary = sys.argv[1]
    failures = []
    for n, q, k, seed in FULL + CHECKSUM_ONLY:
        full = (n, q, k, seed) in FULL
        result = run(binary, [str(n), str(q), str(k), str(seed)] + (["full"] if full else []))
        try:
            output = json.loads(result.stdout)
            top, checksum = expected(n, q, k, seed)
            ok = (result.returncode == 0 and not result.stderr
                  and [output["n"], output["q"], output["k"], output["checksum"]] == [n, q, k, checksum]
                  and (output["top"] == top if full else set(output) == {"n", "q", "k", "checksum"}))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            failures.append({"n": n, "q": q, "k": k, "seed": seed, "full": full, "returncode": result.returncode})
    for args in INVALID:
        result = run(binary, args)
        if result.returncode != 2 or result.stdout:
            failures.append({"args": args, "returncode": result.returncode})
    print(json.dumps({"correct": not failures, "cases": len(FULL) + len(CHECKSUM_ONLY) + len(INVALID),
                      "failures": failures}))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
