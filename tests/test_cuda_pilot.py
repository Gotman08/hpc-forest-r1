"""The CUDA pilot's evaluator times search and confirmation with CUDA events; no GPU is used."""
import json
import math
import runpy
import shutil
import sys
import time
from importlib.resources import files
from pathlib import Path

import pytest

from hpc_forest import evaluator, node_harness
from hpc_forest.controller import Controller, create_workspace
from hpc_forest.core import InfrastructureError, Outcome, file_digest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/cuda_nbody"
# The fields of a protocol.py benchmark report that CudaEvaluator checks.
REPORT = {"correct": True, "cases": 3, "metric": "geomean_cuda_event_seconds",
          "warmup_launches": 10, "timed_launches_per_size": 100,
          "details": [{"n": n, "ok": True, "latency_ms": ms}
                      for n, ms in ((4096, 1.0), (8192, 2.0), (16384, 4.0))]}
REPORT["seconds"] = math.exp(sum(math.log(r["latency_ms"] / 1000) for r in REPORT["details"]) / 3)


@pytest.fixture
def pilot(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLE))
    # The pilot replaces this global for its whole process; restore it after the test.
    monkeypatch.setattr(evaluator, "Evaluator", evaluator.Evaluator)
    yield runpy.run_path(str(EXAMPLE / "pilot.py"))
    sys.modules.pop("cuda_evaluator", None)


def test_pilot_measures_search_and_confirmation_with_cuda_events(
        pilot, tmp_path, config, need_compiler):
    validation = tmp_path / "validation"
    shutil.copytree(Path(str(files("hpc_forest") / "assets" / "validation")), validation)
    (validation / "gpu-report.json").write_text(json.dumps(REPORT), encoding="utf8")
    # Protocol 1, as in the prepared CUDA settings; the benchmark replays a CUDA-event report.
    del config["protocol"]["version"]
    config["protocol"]["benchmark"] = [
        "{python}", "-c", "import sys; print(open(sys.argv[1]).read())", "{trusted}/gpu-report.json"]
    config["target_id"] = "cuda-pilot-test"
    pilot["use_cuda_evaluator"](config)
    root = create_workspace(tmp_path / "campaign", config, validation=validation)
    cuda = pilot["CudaEvaluator"]
    with Controller(root) as controller:
        controller.run(max_batches=0)
        assert type(controller.evaluator) is cuda
        search = controller.db.evaluations("search", 1)[0]["outcome"]
        assert search["correct"] is True and search["times"] == [REPORT["seconds"]] * 2
        controller.confirm()
        confirmation = controller.db.evaluations("confirmation", 1)[0]["outcome"]
        assert confirmation["correct"] is True
        assert confirmation["times"] == [REPORT["seconds"]] * 2
    # The node harness builds its development checker with the same factory.
    assert type(node_harness.create_evaluator(root, config, {}, "")) is cuda


def test_pilot_fails_closed_when_the_factory_would_bypass_the_cuda_evaluator(pilot, config):
    config["target_id"] = "cuda-pilot-test"
    config["app_protocol"] = {"binary": "program"}  # The factory then returns ProjectEvaluator.
    with pytest.raises(InfrastructureError, match="would not measure CUDA events"):
        pilot["use_cuda_evaluator"](config)


def test_gpu_sample_cut_by_the_campaign_deadline_keeps_an_absent_score(pilot, tmp_path, config):
    bundle = tmp_path / "bundle"
    bundle.write_bytes(b"candidate")
    config["target_id"] = "cuda-pilot-test"
    # The campaign deadline, not the protocol timeout, stops this GPU measurement.
    config["protocol"].update(
        timeout_seconds=60, benchmark=[sys.executable, "-c", "import time; time.sleep(60)"])
    outcome = Outcome("pending", correct=True, binary_sha256=file_digest(bundle), times=[0.5])
    variables = {"binary": str(bundle), "build": str(tmp_path), "worktree": str(tmp_path)}
    cuda = pilot["CudaEvaluator"](tmp_path / "campaign", config, {}, "p", time.time() + 2)
    cuda._sample((outcome, variables, tmp_path / "logs"), 1)
    assert (outcome.status, outcome.correct, outcome.score, outcome.times) == (
        "cancelled_budget", None, None, [])
