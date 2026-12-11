"""Vérification de crible : sorties exactes octet pour octet, codes d'erreur compris."""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
from pathlib import Path


def check(binary, spec, *, timeout=60):
    failures = []
    for row in spec["fixtures"]:
        try:
            result = subprocess.run([str(binary), *row.get("args", [])],
                                    input=base64.b64decode(row["input"]), capture_output=True,
                                    timeout=timeout, check=False)
            expected = base64.b64decode(row["output"])
            if result.returncode != row["returncode"] or result.stdout != expected or result.stderr:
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
