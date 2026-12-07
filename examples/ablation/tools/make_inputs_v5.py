"""Écrit les entrées de mesure agrandies de l'étude v5 (byte_distance, graph_distances).

Les contrats ne changent pas : seules les données de mesure grandissent, jusqu'aux limites
des contrats. En v4, les programmes livrés passaient de 41 à 76 % de leur temps à lancer un
processus : aucune politique ne pouvait plus rien y gagner. Les tailles visent une référence
de plusieurs centaines de millisecondes et un meilleur programme connu loin du plancher.

Usage : python make_inputs_v5.py <dossier cases-v5>
Le générateur reste hors des dossiers de tâche : les modèles ne le voient pas.
"""
from __future__ import annotations

import random
import struct
import sys
from pathlib import Path

SEED = 20261207
CASES = 64  # Maximum des deux contrats.


def _mutate(rng: random.Random, text: list[int], rate: float, alphabet: int) -> list[int]:
    out = []
    for value in text:
        roll = rng.random()
        if roll < rate / 3:
            continue  # Suppression.
        if roll < 2 * rate / 3:
            out.append(rng.randrange(alphabet))  # Insertion avant le caractère.
            out.append(value)
        elif roll < rate:
            out.append(rng.randrange(alphabet))  # Substitution.
        else:
            out.append(value)
    return out[:4096]


def byte_distance(rng: random.Random) -> bytes:
    chunks = [struct.pack("<I", CASES)]
    for index in range(CASES):
        n, m = rng.randint(3584, 4096), rng.randint(3584, 4096)
        kind = index % 4
        if kind == 0:  # Octets quelconques, zéro compris.
            a = [rng.randrange(256) for _ in range(n)]
            b = [rng.randrange(256) for _ in range(m)]
        elif kind == 1:  # Petit alphabet : beaucoup d'égalités.
            a = [rng.choice(b"ACGT") for _ in range(n)]
            b = [rng.choice(b"ACGT") for _ in range(m)]
        elif kind == 2:  # Deux versions proches d'un même texte.
            a = [rng.randrange(20) for _ in range(n)]
            b = _mutate(rng, a, 0.15, 20)
        else:  # Motif répété avec du bruit.
            motif = [rng.randrange(256) for _ in range(rng.randint(7, 50))]
            a = _mutate(rng, (motif * (n // len(motif) + 1))[:n], 0.05, 256)
            b = _mutate(rng, a, 0.05, 256)
        chunks.append(struct.pack("<II", len(a), len(b)) + bytes(a) + bytes(b))
    return b"".join(chunks)


def graph_distances(rng: random.Random) -> bytes:
    chunks = [struct.pack("<I", CASES)]
    n = 2048  # Maximum du contrat : la référence balaie n sommets à chaque pas.
    for index in range(CASES):
        m, s = rng.randint(6144, 10240), rng.randrange(n)
        kind = index % 4
        edges = []
        if kind == 0:  # Aléatoire, poids sur tout u32.
            edges = [(rng.randrange(n), rng.randrange(n), rng.randrange(1 << 32)) for _ in range(m)]
        elif kind == 1:  # Aléatoire, petits poids : beaucoup d'égalités et de zéros.
            edges = [(rng.randrange(n), rng.randrange(n), rng.randrange(10)) for _ in range(m)]
        elif kind == 2:  # Couches : longs chemins, plus quelques raccourcis.
            for _ in range(m):
                u = rng.randrange(n)
                v = (u + rng.randint(1, 8)) % n if rng.random() < 0.9 else rng.randrange(n)
                edges.append((u, v, rng.randint(1, 1000)))
        else:  # Un quart des sommets injoignables, doublons et boucles.
            reach = sorted(rng.sample(range(n), 3 * n // 4))
            if s not in reach:
                reach[0] = s
            while len(edges) < m:
                u, v = rng.choice(reach), rng.choice(reach)
                weight = rng.randrange(1 << 20)
                edges.append((u, v, weight))
                if rng.random() < 0.05 and len(edges) < m:
                    edges.append((u, v, weight + 1))  # Doublon plus lourd.
                if rng.random() < 0.02 and len(edges) < m:
                    edges.append((u, u, rng.randrange(1 << 20)))  # Boucle.
        chunks.append(struct.pack("<III", n, len(edges), s))
        chunks.append(b"".join(struct.pack("<III", u, v, w) for u, v, w in edges))
    return b"".join(chunks)


def main() -> int:
    root = Path(sys.argv[1])
    for name, build in (("byte_distance", byte_distance), ("graph_distances", graph_distances)):
        data = build(random.Random(f"{SEED}-{name}"))
        target = root / name / "data" / "benchmark.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        print(f"{target}: {len(data)} octets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
