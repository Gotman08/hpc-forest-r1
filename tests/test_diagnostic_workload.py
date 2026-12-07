"""Benchmark commands with file redirections: shell-free parsing and real collection."""
import json
import os
import shutil
import time

import pytest

from hpc_forest import diagnostic_collectors as collectors
from hpc_forest.config import load_config
from hpc_forest.core import atomic_json, protected_manifest
from hpc_forest.diagnostics import Diagnostics
from hpc_forest.diagnostics_contract import authorize
from hpc_forest.gitops import initialize_source
from hpc_forest.model_policy import EFFORT, MODEL
from hpc_forest.registry import Registry


@pytest.mark.parametrize("command, argv, stdin, stdout, append, stderr", [
    ("./program < data/benchmark.bin > /dev/null", ["./program"], "data/benchmark.bin", "/dev/null", False, []),
    ("./solution 1200 12345 > /dev/null", ["./solution", "1200", "12345"], None, "/dev/null", False, []),
    ("./p <in.bin >out.bin 2>&1", ["./p"], "in.bin", "out.bin", False, ["2>&1"]),
    ("./p 2>/dev/null < 'my file.bin'", ["./p"], "my file.bin", None, False, ["2>/dev/null"]),
    ("./p &> /dev/null", ["./p"], None, "/dev/null", False, ["&>/dev/null"]),
    ("./p >> log.txt", ["./p"], None, "log.txt", True, []),
    ("./p 1>&2", ["./p"], None, None, False, []),
    ("< in ./p a", ["./p", "a"], "in", None, False, []),
    ('./p "a b" c\\ d \'<\'', ["./p", "a b", "c d", "<"], None, None, False, []),
    # A detached digit is an argument, not a descriptor.
    ("./p 2 > x", ["./p", "2"], None, "x", False, []),
    ("./p --size=4", ["./p", "--size=4"], None, None, False, []),
])
def test_parse_workload_keeps_argv_and_file_redirections(command, argv, stdin, stdout, append, stderr):
    assert collectors.parse_workload(command) == {
        "argv": argv, "stdin": stdin, "stdout": stdout, "append": append, "stderr_redirections": stderr}


@pytest.mark.parametrize("command, reason", [
    ("./p | head", "'|'"), ("./p; ls", "';'"), ("./p && q", "'&'"), ("./p &", "'&'"),
    ("./p $X", "'\\$'"), ('./p "$H"', "expansion"), ("./p `x`", "'`'"), ("./p *.bin", "'\\*'"),
    ("./p < a < b", "Several stdin"), ("./p > a > b", "Several stdout"), ("./p << EOF", "<<"),
    ("./p 3> x", "descriptor"), ("./p >&file", "duplication"), ("./p <", "no target"),
    ("A=1 ./p", "Environment"), ("< in", "names no program"), ("", "Empty"), ("./p 'x", "Unclosed"),
    ("./p \\\n x", "continuation"), ("./p\nls", "'\\\\n'"),
])
def test_parse_workload_refuses_shell_programs_with_a_reason(command, reason):
    with pytest.raises(ValueError, match=reason):
        collectors.parse_workload(command)


def capture(collector, streams):
    calls = []
    tools = {name: name for name in collectors.PROBES}
    collectors.collect(collector, {}, ["/w/solution", "4"], "/w/solution", collectors.Path("/out"),
                       lambda argv, name, **kwargs: calls.append((name, kwargs)), tools, streams)
    return dict(calls)


def test_only_commands_that_run_the_workload_receive_its_streams():
    streams = {"stdin": "/w/data.bin", "stdout": os.devnull, "append": False}
    expected = {"stdin": "/w/data.bin", "stdout": os.devnull}
    lprof = capture("maqao-lprof", streams)
    assert lprof["maqao-lprof"] == {"env": None, **expected}
    assert lprof["maqao-lprof-functions"] == lprof["maqao-lprof-loops"] == {"env": None}
    record = capture("perf-record", streams)
    assert record["perf-record"] == {"env": None, **expected}
    assert record["perf-report"] == record["perf-annotate"] == {"env": None}
    for collector in ("runtime", "perf-stat", "hpctoolkit", "ncu"):
        name = {"runtime": "runtime", "perf-stat": "perf-stat", "hpctoolkit": "hpcrun", "ncu": "ncu-profile"}[collector]
        assert capture(collector, streams)[name] == {"env": None, **expected}
    # ONE View keeps the program's output in its own log and prints its report on stdout.
    assert capture("maqao-oneview", streams)["maqao-oneview"] == {"env": None, "stdin": "/w/data.bin"}
    assert capture("maqao-cqa", streams)["maqao-cqa"] == {"env": None}
    assert capture("disassembly", streams)["disassembly"] == {"env": None}
    # Without redirections the executor keeps its historical call.
    assert capture("runtime", None)["runtime"] == {"env": None}


PROGRAM = r"""
#include <stdio.h>
int main(void) {
    unsigned char buffer[64];
    size_t total = 0, count;
    while ((count = fread(buffer, 1, sizeof buffer, stdin)) > 0) total += count;
    if (total != 12) return 2;  /* An empty stdin fails like the v5 programs. */
    printf("read %zu bytes\n", total);
    fprintf(stderr, "workload stderr\n");
    return 0;
}
"""


def app_campaign(tmp_path, benchmark_command):
    """A webapp-style campaign: protected project copy, project protocol and a baseline."""
    root = tmp_path / "campaign"
    root.mkdir()
    source = tmp_path / "input"
    (source / "src").mkdir(parents=True)
    (source / "src/main.c").write_text(PROGRAM)
    commit = initialize_source(source, root / "repo")
    trusted = root / "trusted"
    (trusted / "original/data").mkdir(parents=True)
    (trusted / "original/main.c").write_text(PROGRAM)
    (trusted / "original/data/input.bin").write_bytes(b"0123456789ab")
    contract = {"build_command": "gcc -O2 main.c -o program",
                "test_command": "./program < data/input.bin", "benchmark_command": benchmark_command}
    atomic_json(trusted / "project.json", {"contract": contract, "editable_files": ["main.c"], "binary": "program"})
    shutil.copyfile(collectors.Path(collectors.__file__).with_name("webapp") / "project_protocol.py",
                    trusted / "project_protocol.py")
    config = load_config()
    config.update(backend="codex", forest={"policy": "mother"}, target_id="diagnostic-app-" + tmp_path.name,
                  compiler={}, investigation={"enabled": True, "require_allocation": False})
    config["codex"].update(session_id="b" * 32, transport="codex-mailbox", mailbox_dir=str(root / "mailbox"))
    config["app_protocol"] = {"binary": "program", "editable_files": ["main.c"],
                              "metric": "benchmark_command_wall_seconds"}
    for phase in ("build", "check", "benchmark"):
        config["protocol"][phase] = ["{python}", "{trusted}/project_protocol.py", phase,
                                     "{trusted}", "{worktree}", "{build}", "{phase}"]
    atomic_json(trusted / "config.json", config)
    db = Registry(root / "registry.sqlite3")
    for key, value in {"config": config, "manifest": protected_manifest(trusted), "current_epoch": 1,
                       "protocol_id": "frozen-protocol", "deadline": time.time() + 600}.items():
        db.set(key, value)
    with db.connection:
        db.connection.execute("INSERT INTO epochs VALUES(1,?,'frozen-protocol','baseline-e1',?,NULL)", (commit, time.time()))
        db.connection.execute("INSERT INTO evaluations(experiment_id,epoch,phase,payload,created) VALUES(?,1,'search',?,?)",
            ("baseline-e1", json.dumps({"commit": commit, "correct": True, "score": 0.5,
                                       "mean_seconds": 1.0, "binary_sha256": "official-binary"}), time.time()))
    db.close()
    request = {"nonce": "n" + tmp_path.name[-20:].replace("_", "-"), "session_id": "b" * 32,
               "mission_id": "investigation-test", "meta_role": "mother-investigation",
               "expires_at": time.time() + 300, "model": MODEL, "reasoning_effort": EFFORT}
    authorize(root, request)
    return root, Diagnostics(root, request["diagnostics"], request)


needs_gcc = pytest.mark.skipif(os.name != "posix" or not shutil.which("gcc"),
                               reason="The project protocol builds a native ELF program with GCC")


@needs_gcc
def test_runtime_collects_a_benchmark_that_reads_stdin_and_discards_stdout(tmp_path):
    root, service = app_campaign(tmp_path, "./program < data/input.bin > /dev/null")
    result = service.collect("baseline-e1", "runtime", "Profile the stdin workload", request_key="stdin")
    assert result["status"] == "complete", result
    folder = root / "diagnostics/collections" / result["id"]
    provenance = json.loads((folder / "build-provenance.json").read_text())
    assert provenance["workload_argv"] == [str(folder / "build/project/program")]
    assert provenance["workload_stdin"] == "data/input.bin" and provenance["workload_stdout"] == "/dev/null"
    command = json.loads((folder / "runtime.command.json").read_text())
    assert command["returncode"] == 0
    assert command["stdin"] == str(folder / "build/project/data/input.bin") and command["stdout"] == os.devnull
    # Stdout went to /dev/null; stderr stays in the preserved log.
    assert (folder / "runtime.log").read_text() == "workload stderr\n"


@needs_gcc
def test_stdout_target_is_written_inside_the_diagnostic_copy(tmp_path):
    root, service = app_campaign(tmp_path, "./program < data/input.bin > result.txt 2>&1")
    result = service.collect("baseline-e1", "runtime", "Profile the stdin workload", request_key="file")
    assert result["status"] == "complete", result
    folder = root / "diagnostics/collections" / result["id"]
    assert (folder / "build/project/result.txt").read_text() == "read 12 bytes\n"
    provenance = json.loads((folder / "build-provenance.json").read_text())
    assert provenance["workload_stderr_redirections_not_applied"] == ["2>&1"]
    assert (folder / "runtime.log").read_text() == "workload stderr\n"


@needs_gcc
@pytest.mark.parametrize("command, reason", [
    ("./program < missing.bin", "stdin file is not a regular file"),
    ("./program < data/input.bin > ../escape.txt", "stdout target leaves"),
])
def test_missing_input_or_escaping_output_is_reported_not_guessed(tmp_path, command, reason):
    _, service = app_campaign(tmp_path, command)
    result = service.collect("baseline-e1", "runtime", "Profile the stdin workload", request_key="bad")
    assert result["status"] == "unavailable" and reason in result["error"], result


@needs_gcc
def test_shell_pipeline_refuses_execution_but_not_static_collectors(tmp_path):
    root, service = app_campaign(tmp_path, "./program < data/input.bin | wc -c")
    refused = service.collect("baseline-e1", "runtime", "Profile the piped workload", request_key="pipe")
    assert refused["status"] == "unavailable" and "'|'" in refused["error"], refused
    # Refused before any build: nothing was compiled for it.
    assert not (root / "diagnostics/collections" / refused["id"] / "build").exists()
    if not shutil.which("objdump"):
        pytest.skip("objdump unavailable")
    static = service.collect("baseline-e1", "disassembly", "Read the hot loop", request_key="static")
    assert static["status"] == "complete", static
    folder = root / "diagnostics/collections" / static["id"]
    assert json.loads((folder / "build-provenance.json").read_text())["workload_unsupported"] is True
    assert "<main>" in (folder / "disassembly.log").read_text()

