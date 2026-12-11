"""Écrit l'entrée de mesure et les tests publics de la tâche crible (étude recherche web).

Les deux autres tâches de l'étude (kepler, tanimoto) tirent leurs données d'un hachage :
elles n'ont pas de fichier d'entrée. Les sorties attendues viennent d'un oracle Python
indépendant du programme de référence.

Usage : python make_inputs_web.py <dossier cases-web>
Le générateur reste hors des dossiers de tâche : les modèles ne le voient pas.
"""
from __future__ import annotations

import base64
import itertools
import json
import math
import random
import struct
import sys
from pathlib import Path

SEED = 20261211
TOP = 10**12
SPAN = 1 << 24
_BASE: list[int] = []


def base_primes(limit: int) -> list[int]:
    global _BASE
    if not _BASE or _BASE[-1] < limit:
        size = max(limit, 1_000_000) + 1
        sieve = bytearray([1]) * size
        sieve[0:2] = b"\0\0"
        for p in range(2, math.isqrt(size - 1) + 1):
            if sieve[p]:
                sieve[p * p::p] = bytes(len(range(p * p, size, p)))
        _BASE = list(itertools.compress(range(size), sieve))
    return _BASE


def primes_between(lo: int, hi: int) -> list[int]:
    root = math.isqrt(hi)
    segment = bytearray([1]) * (hi - lo + 1)
    for p in base_primes(root):
        if p > root:
            break
        start = max(p * p, -(-lo // p) * p)
        if start <= hi:
            segment[start - lo::p] = bytes(len(range(start - lo, hi - lo + 1, p)))
    return [lo + i for i in itertools.compress(range(len(segment)), segment)]


def answer(lo: int, hi: int) -> bytes:
    primes = primes_between(lo, hi)
    gap = max((b - a for a, b in zip(primes, primes[1:], strict=False)), default=0)
    return struct.pack("<QQQ", len(primes), gap, sum(primes) % (1 << 64))


def batch(queries: list[tuple[int, int]]) -> bytes:
    return struct.pack("<I", len(queries)) + b"".join(struct.pack("<QQ", lo, hi) for lo, hi in queries)


def benchmark(rng: random.Random) -> bytes:
    queries = []
    for index in range(32):
        span = rng.randrange(SPAN // 4, SPAN)
        if index % 4 == 0:  # Petits nombres : beaucoup de premiers.
            lo = rng.randrange(2, 10**9)
        elif index % 4 == 1:  # Près du plafond du contrat.
            lo = TOP - span + 1 - rng.randrange(10**6)
        else:
            lo = rng.randrange(10**9, TOP - SPAN)
        queries.append((lo, lo + span - 1))
    return batch(queries)


def fixtures(rng: random.Random) -> list[dict]:
    def valid(label, queries):
        output = struct.pack("<I", len(queries)) + b"".join(answer(lo, hi) for lo, hi in queries)
        return {"label": label, "input": base64.b64encode(batch(queries)).decode(),
                "output": base64.b64encode(output).decode(), "returncode": 0}

    def invalid(label, data, args=None):
        row = {"label": label, "input": base64.b64encode(data).decode(), "output": "", "returncode": 2}
        if args:
            row["args"] = args
        return row

    rows = [valid("empty-batch", []),
            valid("smallest", [(2, 2), (2, 3), (3, 3), (4, 4), (24, 28), (2, 100), (89, 97)]),
            valid("top-of-domain", [(TOP, TOP), (TOP - 1000, TOP), (TOP - 50000, TOP)]),
            valid("widest-low", [(2, SPAN + 1)]),
            valid("widest-high", [(TOP - SPAN + 1, TOP)])]
    for index in range(4):
        queries = []
        for _ in range(rng.choice([1, 5, 17])):
            lo = rng.randrange(2, TOP - 100000) if rng.random() < 0.8 else rng.randrange(2, 10**6)
            queries.append((lo, lo + rng.randrange(0, 100000)))
        rows.append(valid(f"random-{index}", queries))
    rows.append(valid("full-batch", [(lo, lo + rng.randrange(0, 3000))
                                     for lo in (rng.randrange(2, TOP - 3000) for _ in range(64))]))
    good = batch([(10, 20)])
    rows += [invalid("no-count", b""), invalid("short-count", b"\1\0"),
             invalid("too-many", struct.pack("<I", 65) + b"".join(struct.pack("<QQ", 10, 20) for _ in range(65))),
             invalid("truncated", good[:-3]), invalid("trailing", good + b"\0"),
             invalid("lo-one", batch([(1, 20)])), invalid("lo-zero", batch([(0, 20)])),
             invalid("reversed", batch([(20, 10)])), invalid("above-top", batch([(TOP - 5, TOP + 1)])),
             invalid("span-limit", batch([(100, 100 + SPAN)])),
             invalid("second-query-bad", batch([(10, 20), (5, 4)])),
             invalid("argument", good, ["x"])]
    return rows


def main() -> int:
    root = Path(sys.argv[1]) / "crible"
    data = benchmark(random.Random(f"{SEED}-crible-benchmark"))
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "benchmark.bin").write_bytes(data)
    public = {"case": "crible", "fixtures": fixtures(random.Random(f"{SEED}-crible-public"))}
    (root / "tests" / "public.json").write_text(json.dumps(public, indent=2) + "\n", encoding="utf8")
    print(f"{root / 'data' / 'benchmark.bin'}: {len(data)} octets, {len(public['fixtures'])} tests publics")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
