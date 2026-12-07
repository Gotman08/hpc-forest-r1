"""Adaptateurs MAQAO : commandes typées capturées, sans exécuter MAQAO."""
from pathlib import Path

import pytest

from hpc_forest import diagnostic_collectors as collectors
from hpc_forest.diagnostics_mcp import INSTRUCTIONS


def capture(collector, options, workload, binary, output):
    calls = []
    tools = {name: name for name in collectors.PROBES}
    collectors.collect(collector, options, workload, binary, output,
                       lambda argv, name, **kwargs: calls.append((argv, name)), tools)
    return calls


def test_maqao_collectors_are_registered_and_probed():
    for name in ("maqao-lprof", "maqao-cqa", "maqao-oneview"):
        assert collectors.COLLECTORS[name].tools == ("maqao",)
        assert collectors.COLLECTORS[name].platforms == ("Linux",)
    assert collectors.PROBES["maqao"] == ("--version",)
    assert "maqao-oneview" in INSTRUCTIONS and "maqao-cqa" in INSTRUCTIONS


def test_lprof_profiles_the_workload_then_lists_functions_and_loops(tmp_path):
    binary = tmp_path / "solution"
    calls = capture("maqao-lprof", {}, [str(binary), "input"], binary, tmp_path)
    experiment = "-xp=" + str(tmp_path / "maqao-lprof")
    assert calls[0] == (["maqao", "lprof", experiment, "--", str(binary), "input"], "maqao-lprof")
    assert calls[1][0][-1] == "-df" and calls[2][0][-1] == "-dl"
    # Un protocole enveloppé reste profilable par LProf.
    wrapped = ["python", "protocol.py", "benchmark", str(binary), "search"]
    assert capture("maqao-lprof", {}, wrapped, binary, tmp_path)[0][0][-5:] == wrapped


def test_cqa_selects_loop_ids_or_a_function_pattern(tmp_path):
    binary = tmp_path / "solution"
    assert capture("maqao-cqa", {"loops": [12, 40]}, [str(binary)], binary, tmp_path)[0][0] == [
        "maqao", "cqa", str(binary), "-loop=12,40"]
    assert capture("maqao-cqa", {"function": "^kernel_.*"}, [str(binary)], binary, tmp_path)[0][0][-1] == (
        "-fct-loops=^kernel_.*")
    assert capture("maqao-cqa", {}, [str(binary)], binary, tmp_path)[0][0][-1] == "-fct-loops=.*"
    for options in ({"loops": []}, {"loops": ["1"]}, {"loops": [True]}, {"function": "-o"},
                    {"function": "a b"}, {"function": "x", "loops": [1]}, {"command": "rm"}):
        with pytest.raises(ValueError):
            collectors.options_for("maqao-cqa", options)
    for name in ("maqao-lprof", "maqao-oneview"):
        with pytest.raises(ValueError):
            collectors.options_for(name, {"events": ["cycles"]})


def test_oneview_needs_the_direct_binary_and_mpi_is_refused(tmp_path):
    binary = tmp_path / "solution"
    calls = capture("maqao-oneview", {}, [str(binary), "input"], binary, tmp_path)
    assert calls[0][0][:5] == ["maqao", "oneview", "-R1", "--output-format=text",
                               "-xp=" + str(tmp_path / "maqao-oneview")]
    assert calls[0][0][-3:] == ["--", str(binary), "input"]
    with pytest.raises(ValueError, match="direct workload"):
        capture("maqao-oneview", {}, ["python", "protocol.py", str(binary)], binary, tmp_path)
    for name in ("maqao-lprof", "maqao-oneview"):
        with pytest.raises(ValueError, match="MPI"):
            capture(name, {}, ["srun", "-n", "2", str(binary)], binary, tmp_path)


def test_survey_includes_oneview_within_the_default_collection_ceiling():
    source = Path(collectors.__file__).with_name("diagnostics.py").read_text(encoding="utf8")
    order = source.split("order = (", 1)[1].split(")", 1)[0]
    assert '"maqao-oneview"' in order and '"maqao-lprof"' not in order
    assert order.count('"') // 2 <= 12
