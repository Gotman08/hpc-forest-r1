"""A job's temporary files stay off the node's system disk; the target lock stays shared."""
from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from hpc_forest.core import target_lock_path
from hpc_forest.diagnostics_contract import target_lock
from hpc_forest.evaluator import Evaluator
from hpc_forest.execution_validation import requirements
from hpc_forest.webapp.execution import job_arguments

needs_node = pytest.mark.skipif(os.name != "posix" or not os.path.isdir("/dev/shm"),
                                reason="Needs bash and /dev/shm")
VALIDATED = requirements({"cpus_per_task": 4, "required_threads": 4, "sockets_per_node": 2,
                          "parallelism": "gnu_openmp_required"})
MODES = pytest.mark.parametrize("validation", [None, VALIDATED], ids=["batch", "srun"])
# Stands for the profile's Python: it extracts nothing, then behaves as the remote runner.
RUNTIME = """#!/bin/bash
[ "$1" = -c ] && exit 0
echo "$TMPDIR" > "$OBSERVED"
stat -c %a "$TMPDIR" >> "$OBSERVED"
touch "$TMPDIR/left-behind"
[ -z "${HOLD:-}" ] || exec sleep "$HOLD"
exit "${RUNNER_EXIT:-0}"
"""


def job_command(base, runtime="/usr/bin/python3", validation=None):
    settings = {"base_dir": str(base), "codex_home": "/project/codex",
                "profiles": {"cpu": {"python": str(runtime)}}}
    launch = {"target": "cpu", "allocation_seconds": 600, "execution_validation": validation}
    bundle = hashlib.sha256(b"bundle").hexdigest()
    return job_arguments({"id": "fixture"}, settings, launch, bundle)["command"]


@pytest.fixture
def job(tmp_path):
    runtime = tmp_path / "python"
    runtime.write_text(RUNTIME, encoding="utf8")
    runtime.chmod(0o755)
    base = tmp_path / "base"
    base.mkdir()
    (base / "forest-app-fixture.zip").write_bytes(b"bundle")
    job_id = "test-" + uuid.uuid4().hex
    folder = Path("/dev/shm/forest-" + job_id)
    observed = tmp_path / "observed"

    def argv(validation=None):
        command = job_command(base, runtime, validation)
        return shlex.split(command) if validation else ["bash", "-c", command]

    yield SimpleNamespace(argv=argv, folder=folder, observed=observed,
                          environment={**os.environ, "SLURM_JOB_ID": job_id, "OBSERVED": str(observed)})
    shutil.rmtree(folder, ignore_errors=True)


@MODES
def test_job_moves_its_temporary_files_before_any_work(validation):
    command = job_command("/project/test", validation=validation)
    program = shlex.split(command)[2] if validation else command
    assert program.splitlines()[:5] == [
        "set -eu", "umask 077", 'export TMPDIR="/dev/shm/forest-$SLURM_JOB_ID"',
        'mkdir -m 700 "$TMPDIR"', "trap 'rm -rf -- \"$TMPDIR\"' EXIT"]


@needs_node
@MODES
@pytest.mark.parametrize("code", [0, 3])
def test_job_keeps_temporary_files_private_and_removes_them_on_exit(job, validation, code):
    result = subprocess.run(job.argv(validation), env={**job.environment, "RUNNER_EXIT": str(code)},
                            capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == code, result.stderr
    assert job.observed.read_text(encoding="utf8").split() == [str(job.folder), "700"]
    assert not job.folder.exists()


@needs_node
@MODES
def test_cancelled_job_removes_its_temporary_files(job, validation):
    process = subprocess.Popen(job.argv(validation), env={**job.environment, "HOLD": "120"},
                               start_new_session=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while not (job.folder / "left-behind").exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(.02)
        os.killpg(process.pid, signal.SIGTERM)  # Slurm signals every process of the job.
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
    assert not job.folder.exists()


@pytest.mark.skipif(os.name != "posix", reason="Only POSIX has one /tmp for every job")
def test_target_lock_does_not_follow_a_jobs_private_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)
    assert tempfile.gettempdir() == str(tmp_path)
    assert target_lock_path("local:node").parent == Path("/tmp/hpc-forest-locks")


def test_evaluations_and_diagnostics_meet_on_one_target_lock(tmp_path):
    config = {"protocol": {}, "target_id": "local:node"}
    evaluator = Evaluator(tmp_path, config, {}, "protocol", None)
    assert evaluator.lock_path == target_lock(config) == target_lock_path("local:node")
