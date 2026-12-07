"""Fixture checker; no oracle algorithm or optimization advice is sent to Forest."""
from __future__ import annotations

import argparse
import base64
import json
import math
import struct
import subprocess
from pathlib import Path


def same(case, actual, expected):
    if case != "sparse_product" or not expected:
        return actual == expected
    if len(actual) != len(expected) or len(actual) < 4 or actual[:4] != expected[:4]:
        return False
    count = struct.unpack_from("<I", expected)[0]
    at = 4
    for _ in range(count):
        if actual[at:at+4] != expected[at:at+4]:
            return False
        rows = struct.unpack_from("<I", expected, at)[0]
        at += 4
        for _ in range(rows):
            a, e = struct.unpack_from("<d", actual, at)[0], struct.unpack_from("<d", expected, at)[0]
            if not math.isfinite(a) or abs(a-e) > 1e-8 + 1e-10 * abs(e):
                return False
            at += 8
    return at == len(expected)


def check(binary, spec, *, timeout=30):
    failures = []
    for row in spec["fixtures"]:
        try:
            result = subprocess.run([str(binary), *row.get("args", [])],
                                    input=base64.b64decode(row["input"]), capture_output=True,
                                    timeout=timeout, check=False)
            expected = base64.b64decode(row["output"])
            if result.returncode != row["returncode"] or not same(spec["case"], result.stdout, expected) or result.stderr:
                failures.append({"label": row["label"], "returncode": result.returncode,
                                 "expected_returncode": row["returncode"], "output_bytes": len(result.stdout),
                                 "expected_bytes": len(expected), "stderr": result.stderr.decode(errors="replace")[:1200]})
        except (OSError, subprocess.TimeoutExpired) as exc:
            failures.append({"label": row["label"], "error": type(exc).__name__})
    return {"correct": not failures, "cases": len(spec["fixtures"]), "failures": failures}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("fixtures", type=Path)
    args = parser.parse_args()
    spec = json.loads(args.fixtures.read_text())
    result = check(args.binary.resolve(), spec)
    print(json.dumps(result))
    return 0 if result["correct"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
