"""Launch floor: the benchmark command timed with an empty program."""
import json
import os
import shutil

import pytest

from hpc_forest.cli import main
from hpc_forest.core import ForestError
from hpc_forest.launch_floor import SCHEMA, binary_from_command, measure, render

pytestmark = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("bash") or not (shutil.which("cc") or shutil.which("gcc")),
    reason="needs bash and a C compiler")

BUILD = "cc -O2 main.c -o program"
BENCHMARK = "./program < data/input.txt > /dev/null"


def project(folder, iterations):
    """A program whose run time follows its iteration count, read like a real task."""
    (folder / "data").mkdir(parents=True)
    (folder / "data/input.txt").write_text("3\n", encoding="utf8")
    (folder / "main.c").write_text(
        "#include <stdio.h>\n"
        "int main(void) { int k; if (scanf(\"%d\", &k) != 1) return 2;\n"
        f"  volatile unsigned long s = 0; for (unsigned long i = 0; i < {iterations}UL * k; ++i) s += i;\n"
        "  printf(\"%lu\\n\", (unsigned long) s); return 0; }\n", encoding="utf8")
    return folder


def test_floor_bounds_reference_and_candidate(tmp_path):
    reference = project(tmp_path / "reference", 20_000_000)
    faster = project(tmp_path / "faster", 10)
    result = measure(reference, build_command=BUILD, benchmark_command=BENCHMARK,
                     candidates={"faster": faster}, rounds=3)
    assert result["schema"] == SCHEMA and result["binary"] == "program"
    floor = result["floor"]["median_seconds"]
    programs = result["programs"]
    assert set(programs) == {"reference", "faster"}
    assert 0 < floor < programs["reference"]["median_seconds"]
    assert result["ceiling_speedup"] == programs["reference"]["remaining_speedup"] > 1
    assert programs["faster"]["floor_share"] > programs["reference"]["floor_share"]
    # A program that does almost nothing is reported as saturated.
    assert any(warning.startswith("faster ") for warning in result["warnings"])
    text = render(result)
    assert "Plancher de lancement" in text and "faster" in text
    # The measured project is left untouched: builds and the empty program live in copies.
    assert not (reference / "program").exists()


def test_build_and_command_failures_are_reported(tmp_path):
    reference = project(tmp_path / "reference", 10)
    with pytest.raises(ForestError, match="Build of reference failed"):
        measure(reference, build_command="false", benchmark_command=BENCHMARK, rounds=3)
    with pytest.raises(ForestError, match="produced no"):
        measure(reference, build_command="true", benchmark_command=BENCHMARK, rounds=3)
    with pytest.raises(ForestError, match="Benchmark of reference failed"):
        measure(reference, build_command=BUILD, benchmark_command="./program < data/missing > /dev/null",
                rounds=3)
    with pytest.raises(ForestError, match="reserved"):
        measure(reference, build_command=BUILD, benchmark_command=BENCHMARK,
                candidates={"floor": reference}, rounds=3)
    with pytest.raises(ForestError, match="rounds"):
        measure(reference, build_command=BUILD, benchmark_command=BENCHMARK, rounds=1)


@pytest.mark.parametrize(("command", "binary"), [
    ("./program < data/benchmark.bin > /dev/null", "program"),
    ("./solution 768 17 1 > /dev/null", "solution"),
    ("build/bin/app --size 3", "build/bin/app"),
])
def test_binary_is_read_from_the_benchmark_command(command, binary):
    assert binary_from_command(command) == binary


@pytest.mark.parametrize("command", ["program < in", "/usr/bin/true", "./../escape", "", "'unbalanced"])
def test_binary_outside_the_project_is_refused(command):
    with pytest.raises(ForestError):
        binary_from_command(command)


def test_cli_writes_json_and_french_summary(tmp_path, capsys):
    reference = project(tmp_path / "reference", 1_000_000)
    candidate = project(tmp_path / "candidate", 10)
    output = tmp_path / "floor.json"
    code = main(["plancher", str(reference), "--build", BUILD, "--benchmark", BENCHMARK,
                 "--candidate", f"candidat={candidate}", "--rounds", "3", "--json", str(output)])
    assert code == 0
    saved = json.loads(output.read_text(encoding="utf8"))
    assert set(saved["programs"]) == {"reference", "candidat"}
    assert "Plafond de la référence" in capsys.readouterr().out
    assert main(["plancher", str(reference), "--build", BUILD, "--benchmark", BENCHMARK,
                 "--candidate", "floor=" + str(candidate)]) == 2

