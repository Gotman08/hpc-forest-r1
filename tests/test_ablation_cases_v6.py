"""Les tâches v6 se construisent et passent leurs propres tests ; un programme faux échoue."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_forest.webapp.ablation import load_spec

ROOT = Path(__file__).resolve().parents[1] / "examples" / "ablation"
SPEC = load_spec(ROOT / "spec-reserve-g-deepseek.json")
CASES = {case["name"]: case for case in SPEC["cases"]}
pytestmark = pytest.mark.skipif(not (shutil.which("gcc") and shutil.which("g++")), reason="GCC required")


def build(case, folder):
    shutil.copytree(ROOT / case["folder"], folder)
    subprocess.run(case["build_command"], shell=True, cwd=folder, check=True, capture_output=True)
    return folder


def check(case, folder):
    command = case["test_command"].replace("python3", sys.executable, 1)
    result = subprocess.run(command, shell=True, cwd=folder, capture_output=True, text=True, check=False)
    return json.loads(result.stdout)


def test_the_study_uses_new_tasks_only():
    assert set(CASES) == {"heat2d", "nbody", "ising2d"}
    assert all(case["folder"].startswith("cases-v6/") for case in CASES.values())


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_original_program_passes_its_tests(name, tmp_path):
    folder = build(CASES[name], tmp_path / name)
    assert check(CASES[name], folder)["correct"]


@pytest.mark.parametrize("name, old, new", [
    ("heat2d", "c + r * lap", "c + 0.2000001 * lap"),
    ("nbody", "std::pow(r2, 1.5)", "std::pow(r2, 1.5000001)"),
    ("ising2d", "state_ ^= state_ >> 27;", "state_ ^= state_ >> 26;"),
])
def test_a_slightly_wrong_program_fails(name, old, new, tmp_path):
    case = CASES[name]
    folder = tmp_path / name
    shutil.copytree(ROOT / case["folder"], folder)
    source = folder / case["editable_paths"][0]
    text = source.read_text(encoding="utf8")
    assert old in text
    source.write_text(text.replace(old, new), encoding="utf8")
    subprocess.run(case["build_command"], shell=True, cwd=folder, check=True, capture_output=True)
    assert not check(case, folder)["correct"]
