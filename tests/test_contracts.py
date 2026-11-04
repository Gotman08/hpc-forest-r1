"""Regression checks for generic I/O plumbing; no contest problem solutions."""

import ast
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from hpc_forest import contracts as c


def case(name="sample", value=None):
    return {
        "name": name,
        "argv": [],
        "stdin": value or {"text": "abc\n"},
        "files": [],
        "capture_files": [],
    }


def contract():
    sample = case()
    return {
        "language": "c",
        "source_files": ["echo.c"],
        "compiler_flags": ["-O2"],
        "comparison": {
            "mode": "auto",
            "abs_tol": 0,
            "rel_tol": 0,
            "basis_quote": "",
            "binary_format": "",
        },
        "search_cases": [sample, case("same-input")],
        "confirmation_cases": [sample],
        "benchmark_case": sample,
    }


def official(tmp_path):
    root = tmp_path / "official"
    root.mkdir()
    (root / "echo.c").write_text("/* synthetic fixture, not a benchmark */")
    (root / "echo.h").write_text("/* synthetic header */")
    return root


def test_binary_bytes_roundtrip_and_mismatch():
    data = b"\x00\xff\xfe\x80\x01"
    assert c.unblob(c.blob(data)) == data
    assert c.equal_output({"stdout": c.blob(data)}, {"stdout": c.blob(data)}, {"mode": "auto"})
    assert not c.equal_output(
        {"stdout": c.blob(data)}, {"stdout": c.blob(data[:-1])}, {"mode": "auto"}
    )


def test_corrupt_expected_blob_is_infrastructure_failure():
    value = c.blob(b"original")
    value["base64"] = c.blob(b"wrong")["base64"]
    with pytest.raises(RuntimeError):
        c.unblob(value)


def test_timed_out_sanitizer_cannot_silently_validate_a_candidate(tmp_path):
    (tmp_path / "stdin.data").write_bytes(b"")
    stalled = {"name": "bounded probe", "files": [], "stdin": "stdin.data",
               "argv": ["-c", "import time; time.sleep(60)"]}
    # Protocol 2: the candidate's own stalled program is its fault (exit 1, score 0),
    # never an infrastructure failure (exit 70) that would stop the search.
    with pytest.raises(c.ContractError, match="correctness remains unverified") as caught:
        c.probe_sanitizer(sys.executable, stalled, timeout=0.02, resources=tmp_path)
    assert caught.value.diagnostic["code"] == "sanitizer_timeout"


def test_verify_checks_a_timed_output_with_the_contract_comparison(tmp_path):
    if not shutil.which("gcc"):
        pytest.skip("gcc is unavailable")
    root = official(tmp_path)
    (root / "echo.c").write_text(
        "#include <stdio.h>\nint main(void){int c;while((c=getchar())!=EOF)putchar(c);return 0;}\n"
    )
    trusted = Path(c.prepare(contract(), root, tmp_path / "prepared", probe_timeout=5)["validation"])
    tool = [sys.executable, str(trusted / "contract_tool.py"), "verify"]
    good, wrong = tmp_path / "good.out", tmp_path / "wrong.out"
    good.write_bytes(b"abc\n")
    wrong.write_bytes(b"abd\n")
    assert subprocess.run([*tool, str(good), str(tmp_path)], capture_output=True).returncode == 0
    result = subprocess.run([*tool, str(wrong), str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 1 and json.loads(result.stdout)["correct"] is False


def test_confirmation_outputs_are_recomputed_never_stored(tmp_path):
    if not shutil.which("gcc"):
        pytest.skip("gcc is unavailable")
    root = official(tmp_path)
    (root / "echo.c").write_text(
        "#include <stdio.h>\nint main(void){int c;while((c=getchar())!=EOF)putchar(c);return 0;}\n"
    )
    hidden = {**contract(), "confirmation_cases": [case("held-out", {"text": "held out\n"})]}
    trusted = Path(c.prepare(hidden, root, tmp_path / "prepared", probe_timeout=5)["validation"])
    resolved = json.loads((trusted / "contract.json").read_text(encoding="utf-8"))
    assert "expected" not in resolved["confirmation"][0]
    assert all("expected" in item for item in resolved["search"])
    reference = trusted / resolved["reference_binary"]
    tool = [sys.executable, str(trusted / "contract_tool.py"), "check"]
    assert subprocess.run([*tool, str(reference), "confirmation"], capture_output=True).returncode == 0
    wrong = tmp_path / ("wrong" + reference.suffix)
    source = tmp_path / "wrong.c"
    source.write_text('#include <stdio.h>\nint main(void){puts("different");return 0;}\n')
    subprocess.run(["gcc", str(source), "-o", str(wrong)], check=True)
    assert subprocess.run([*tool, str(wrong), "confirmation"], capture_output=True).returncode == 1


def test_text_and_numeric_binary_comparison():
    options = {"mode": "text", "abs_tol": 1e-6, "rel_tol": 0}
    assert c.compare_bytes(b"1.0000000\nlabel", b"1.0000001 label\n", options)
    assert not c.compare_bytes(b"1 label", b"1 other", options)
    options.update(mode="binary_numeric", binary_format="<f")
    expected = struct.pack("<ff", 1.0, 2.0)
    assert c.compare_bytes(expected, struct.pack("<ff", 1.0000001, 2.0), options)
    assert not c.compare_bytes(expected, struct.pack("<ff", 9.0, 2.0), options)
    assert not c.compare_bytes(expected, expected[:-1], options)


def test_existing_header_is_not_reported_missing(tmp_path):
    root = official(tmp_path)
    config = contract()
    config["source_files"].append("echo.h")
    units, warnings = c.validate_contract(config, root)
    assert units == ["echo.c"]
    assert warnings[0]["code"] == "header_is_include"


def test_missing_input_identifies_field_and_available_files(tmp_path):
    root = official(tmp_path)
    config = contract()
    config["search_cases"][0]["stdin"] = {"official_file": "invented.in"}
    with pytest.raises(c.ContractError) as error:
        c.validate_contract(config, root)
    assert error.value.diagnostic["code"] == "missing_input"
    assert error.value.diagnostic["value"] == "invented.in"
    assert "echo.c" in error.value.diagnostic["available_files"]


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/absolute", "a\\b", "."])
def test_paths_stay_inside_experiment(name):
    with pytest.raises(c.ContractError):
        c.relative(name)


def test_tolerance_needs_official_quote_and_padding_cannot_hide_values(tmp_path):
    root = official(tmp_path)
    config = contract()
    config["comparison"]["abs_tol"] = 1e-5
    with pytest.raises(c.ContractError, match="unsupported_tolerance"):
        c.validate_contract(config, root)
    config["comparison"].update(abs_tol=0, mode="binary_numeric", binary_format="<4x")
    with pytest.raises(c.ContractError, match="binary_format"):
        c.validate_contract(config, root)


def test_model_generator_can_emit_binary_and_fixture_paths_are_portable(tmp_path):
    resources = tmp_path / "validation"
    sample = case(value={"python": "import sys\nsys.stdout.buffer.write(bytes([0,255,128,10]))\n"})
    resolved = c.materialize(sample, tmp_path, resources / "fixtures/sample", resources)
    assert not Path(resolved["stdin"]).is_absolute()
    assert (resources / resolved["stdin"]).read_bytes() == b"\x00\xff\x80\n"


def test_shared_cases_do_not_block_and_binary_checker_rejects_wrong_program(tmp_path):
    gcc = shutil.which("gcc")
    if not gcc:
        pytest.skip("gcc is unavailable")
    root = official(tmp_path)
    # Pure byte-copy fixture exercises the I/O adapter, not a contest algorithm.
    (root / "echo.c").write_text(
        "#include <stdio.h>\nint main(void){int c;while((c=getchar())!=EOF)putchar(c);return 0;}\n"
    )
    config = contract()
    sample = case(value={"python": "import sys\nsys.stdout.buffer.write(bytes([255,0,128,42]))\n"})
    config.update(
        search_cases=[sample, {**sample, "name": "duplicate"}],
        confirmation_cases=[sample],
        benchmark_case=sample,
    )
    receipt = c.prepare(config, root, tmp_path / "prepared", probe_timeout=5)
    trusted = Path(receipt["validation"])
    frozen = json.loads((trusted / "contract.json").read_text())
    assert receipt["search_cases"] == 1
    assert receipt["coverage"]["independent_input_sets"] is False
    assert any(w["code"] == "duplicate_case_collapsed" for w in receipt["warnings"])
    binary = tmp_path / "prepared/reference-build/solution"
    if sys.platform == "win32":
        binary = binary.with_suffix(".exe") if binary.with_suffix(".exe").exists() else binary
    result = subprocess.run(
        [sys.executable, str(trusted / "contract_tool.py"), "check", str(binary), "search"],
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["correct"] is True
    wrong = tmp_path / "wrong.c"
    wrong.write_text('#include <stdio.h>\nint main(void){puts("WRONG");return 0;}\n')
    bad = tmp_path / "bad"
    subprocess.run([gcc, str(wrong), "-o", str(bad)], check=True)
    bad = (
        bad.with_suffix(".exe")
        if sys.platform == "win32" and bad.with_suffix(".exe").exists()
        else bad
    )
    result = subprocess.run(
        [sys.executable, str(trusted / "contract_tool.py"), "check", str(bad), "search"],
        capture_output=True,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["correct"] is False
    assert all(
        frozen["search"][0]["expected"][key]["base64"] for key in frozen["search"][0]["expected"]
    )


@pytest.mark.parametrize("language,compiler,filename", [("c", "gcc", "echo.c"), ("c++", "g++", "echo.cpp")])
def test_frozen_build_rejects_uninitialized_openmp_reduction(
    tmp_path, monkeypatch, language, compiler, filename
):
    if not shutil.which(compiler):
        pytest.skip(f"{compiler} is unavailable")
    monkeypatch.setenv("OMP_NUM_THREADS", "2")
    root = tmp_path / "official"
    root.mkdir()
    # A counter fixture exercises compiler diagnostics, not any contest algorithm.
    program = (
        "#include <stdio.h>\nint main(void) { int counter = 0;\n"
        "#pragma omp parallel for reduction(+:counter)\n"
        "for (int i=0; i<4; ++i) counter += 1;\n"
        'printf("%d\\n", counter); return counter != 4; }\n'
    )
    (root / filename).write_text(program)
    config = contract()
    config.update(
        language=language,
        source_files=[filename],
        compiler_flags=[
            "-O3", "-fopenmp", "-Werror=uninitialized", "-Werror=maybe-uninitialized"
        ],
    )
    receipt = c.prepare(config, root, tmp_path / "prepared", probe_timeout=5)
    trusted = Path(receipt["validation"])
    candidate = tmp_path / "candidate"
    (candidate / "src").mkdir(parents=True)
    (candidate / "src" / filename).write_text(program.replace("counter = 0", "counter"))
    result = subprocess.run(
        [sys.executable, str(trusted / "contract_tool.py"), "build", str(candidate), str(tmp_path / "build")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    diagnostic = json.loads(result.stderr)["diagnostic"]
    assert diagnostic["code"] == "compilation_failed"
    assert "uninitialized" in diagnostic["stderr"]
    assert not (tmp_path / "build/solution").exists()


def test_mismatch_diagnostic_reports_index_counts_and_nan_without_leaking_oracle():
    exp = {"stdout": c.blob(b"10 20 30.5 40\n")}
    act_val = {"stdout": c.blob(b"10 20 99.0 40\n")}
    diag = c.mismatch_diagnostic(exp, act_val, {"mode": "text"})
    assert diag["kind"] == "token_value_mismatch"
    assert diag["expected_tokens"] == 4 and diag["actual_tokens"] == 4
    assert diag["first_mismatch_token"] == 2
    assert diag["non_finite_actual"] is False
    assert "30.5" not in json.dumps(diag)

    act_nan = {"stdout": c.blob(b"10 nan 30.5\n")}
    diag_nan = c.mismatch_diagnostic(exp, act_nan, {"mode": "text"})
    assert diag_nan["kind"] == "token_count_mismatch"
    assert diag_nan["first_mismatch_token"] == 1
    assert diag_nan["non_finite_actual"] is True

    diag_empty = c.mismatch_diagnostic(exp, {"stdout": c.blob(b"")}, {"mode": "auto"})
    assert diag_empty["kind"] == "empty_output" and diag_empty["actual_bytes"] == 0

    bin_cmp = {"mode": "binary_numeric", "binary_format": "<ff"}
    exp_bin = {"stdout": c.blob(struct.pack("<ffff", 1.0, 2.0, 3.0, 4.0))}
    act_bin = {"stdout": c.blob(struct.pack("<ffff", 1.0, 2.0, 3.0, float("nan")))}
    diag_bin = c.mismatch_diagnostic(exp_bin, act_bin, bin_cmp)
    assert diag_bin["kind"] == "numeric_record_mismatch"
    assert diag_bin["first_mismatch_record"] == 1 and diag_bin["first_mismatch_field"] == 1
    assert diag_bin["non_finite_actual"] is True


def test_sanitizer_probe_rejects_undefined_behavior_on_smallest_search_case(tmp_path):
    if not shutil.which("gcc"):
        pytest.skip("gcc is unavailable")
    root = official(tmp_path)
    (root / "echo.c").write_text(
        "#include <stdio.h>\nint main(void){int c;while((c=getchar())!=EOF)putchar(c);return 0;}\n"
    )
    receipt = c.prepare(contract(), root, tmp_path / "prepared", probe_timeout=5)
    trusted = Path(receipt["validation"])
    candidate = tmp_path / "candidate"
    (candidate / "src").mkdir(parents=True)
    # Candidate outputs the exact expected characters but triggers signed overflow / OOB UB.
    (candidate / "src/echo.c").write_text(
        "#include <stdio.h>\n"
        "int main(void){\n"
        "  volatile int x = 0x7fffffff;\n"
        "  volatile int y = x + 1;\n"
        "  (void)y;\n"
        "  int c; while((c=getchar())!=EOF) putchar(c);\n"
        "  return 0;\n"
        "}\n"
    )
    build_dir = tmp_path / "build"
    build_res = subprocess.run(
        [sys.executable, str(trusted / "contract_tool.py"), "build", str(candidate), str(build_dir)],
        capture_output=True,
        text=True,
    )
    assert build_res.returncode == 0, build_res.stderr
    assert c.sanitizer_executable_path(build_dir).is_file()
    check_res = subprocess.run(
        [
            sys.executable,
            str(trusted / "contract_tool.py"),
            "check",
            str(c.executable_path(build_dir)),
            "search",
        ],
        capture_output=True,
        text=True,
    )
    assert check_res.returncode == 1
    assert json.loads(check_res.stderr)["diagnostic"]["code"] == "sanitizer_failed"


def python_case(resources, script, capture_files=(), files=()):
    """A Python program stands in for a compiled candidate, so no compiler is needed."""
    (resources / "stdin.data").write_bytes(b"input\n")
    return {"name": "python case", "argv": ["-c", script], "stdin": "stdin.data", "stdin_bytes": 6,
            "input_fingerprint": "0" * 64, "files": list(files), "capture_files": list(capture_files)}


def staged_asset(resources):
    (resources / "assets").mkdir()
    (resources / "assets/table.bin").write_bytes(b"\x00\x01")
    return [{"source": "assets/table.bin", "target": "data/table.bin"}]


def test_execute_stages_assets_pins_threads_and_captures_outputs_in_order(tmp_path, monkeypatch):
    monkeypatch.setenv("OMP_NUM_THREADS", "64")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.delenv("ASAN_OPTIONS", raising=False)
    monkeypatch.setenv("FOREST_LATE", "seen")  # Set after import: the environment is read per call.
    script = ("import os, sys; open('result.bin', 'wb').write(open('data/table.bin', 'rb').read()); "
              "sys.stdout.buffer.write(sys.stdin.buffer.read() + repr([os.environ.get(k) for k in "
              "('OMP_NUM_THREADS', 'OMP_DYNAMIC', 'CUDA_VISIBLE_DEVICES', 'ASAN_OPTIONS', "
              "'FOREST_LATE')]).encode())")
    case = python_case(tmp_path, script, ["result.bin"], staged_asset(tmp_path))
    outputs, seconds = c.execute(sys.executable, case, 30, tmp_path)
    assert list(outputs) == ["stdout", "result.bin"] and seconds > 0
    assert outputs["stdout"] == c.blob(b"input\n['4', 'FALSE', '', None, 'seen']")
    assert outputs["result.bin"] == c.blob(b"\x00\x01")


@pytest.mark.parametrize("script,output", [
    ("pass", "result.bin"),
    ("import sys; sys.stdout.buffer.write(b'four')", "stdout"),
    ("open('result.bin', 'wb').write(b'four')", "result.bin"),
])
def test_execute_rejects_a_missing_or_oversized_contracted_output(tmp_path, monkeypatch, script, output):
    monkeypatch.setattr(c, "MAX_OUTPUT", 3)
    with pytest.raises(c.ContractError) as caught:
        c.execute(sys.executable, python_case(tmp_path, script, ["result.bin"]), 30, tmp_path)
    assert caught.value.diagnostic == {"code": "output_size_or_missing", "field": "python case",
                                       "message": "Missing or oversized contracted output", "output": output}


def test_sanitizer_probe_stages_assets_and_adds_sanitizer_options(tmp_path, monkeypatch):
    monkeypatch.setenv("OMP_NUM_THREADS", "64")
    monkeypatch.setenv("FOREST_LATE", "seen")
    script = ("import os, sys; sys.stderr.write(repr([open('data/table.bin', 'rb').read(), "
              "*[os.environ.get(k) for k in ('OMP_NUM_THREADS', 'OMP_DYNAMIC', 'CUDA_VISIBLE_DEVICES', "
              "'ASAN_OPTIONS', 'UBSAN_OPTIONS', 'FOREST_LATE')]])); sys.exit(1)")
    case = python_case(tmp_path, script, files=staged_asset(tmp_path))
    with pytest.raises(c.ContractError) as caught:
        c.probe_sanitizer(sys.executable, case, timeout=30, resources=tmp_path)
    assert caught.value.diagnostic["code"] == "sanitizer_failed"
    assert ast.literal_eval(caught.value.diagnostic["stderr"]) == [
        b"\x00\x01", "4", "FALSE", "", "detect_leaks=0:abort_on_error=1:halt_on_error=1",
        "print_stacktrace=1:halt_on_error=1", "seen"]


def test_build_source_derives_its_three_compilations_from_one_argv(tmp_path, monkeypatch):
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, b"", b"")
    monkeypatch.setattr(c.shutil, "which", lambda name: "/toolchain/" + name)
    monkeypatch.setattr(c.subprocess, "run", run)
    src, build = tmp_path / "src", tmp_path / "build"
    config = {**contract(), "source_files": ["echo.c", "lib/util.c"], "compiler_flags": ["-O2", "-lm"]}
    report = c.build_source(src, build, config)
    base = ["/toolchain/gcc", "-I", str(src), str(src / "echo.c"), str(src / "lib/util.c"), "-O2", "-lm"]
    probes = [] if os.name == "nt" else [["-g1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]]
    probes.append(["-g1", "-fsanitize=undefined", "-fsanitize=bounds", "-fsanitize-undefined-trap-on-error"])
    assert calls == [
        ([*base, "-o", str(c.executable_path(build))], {"capture_output": True, "timeout": 90}),
        ([*base, "-S", "-o", os.devnull, "-fopt-info-vec-optimized", "-fopt-info-vec-missed"],
         {"capture_output": True, "timeout": 30}),
        *[([*base, *flags, "-o", str(c.sanitizer_executable_path(build))],
           {"capture_output": True, "timeout": 60}) for flags in probes],
    ]
    assert report == {"built": True, "compiler_stderr": "", "vectorization": [], "sanitizer_probe": None}


def test_verify_rejects_a_missing_or_oversized_capture_file(tmp_path):
    if not shutil.which("gcc"):
        pytest.skip("gcc is unavailable")
    root = official(tmp_path)
    (root / "echo.c").write_text(
        '#include <stdio.h>\nint main(void){FILE *f = fopen("result.bin", "wb"); int c;\n'
        "while ((c = getchar()) != EOF) { putchar(c); fputc(c, f); }\nreturn fclose(f);}\n"
    )
    sample = {**case(), "capture_files": ["result.bin"]}
    config = {**contract(), "search_cases": [sample], "confirmation_cases": [sample], "benchmark_case": sample}
    trusted = Path(c.prepare(config, root, tmp_path / "prepared", probe_timeout=5)["validation"])
    tool = [sys.executable, str(trusted / "contract_tool.py"), "verify"]
    output, build = tmp_path / "timed.out", tmp_path / "build"
    output.write_bytes(b"abc\n")
    build.mkdir()
    (build / "result.bin").write_bytes(b"abc\n")
    assert subprocess.run([*tool, str(output), str(build)], capture_output=True).returncode == 0
    for size in (None, c.MAX_OUTPUT + 1):
        (build / "result.bin").unlink(missing_ok=True)
        if size:
            with (build / "result.bin").open("wb") as stream:
                stream.truncate(size)
        result = subprocess.run([*tool, str(output), str(build)], capture_output=True, text=True)
        assert result.returncode == 1
        assert json.loads(result.stderr)["diagnostic"] == {
            "code": "output_size_or_missing", "field": "sample",
            "message": "Missing or oversized contracted output", "output": "result.bin"}
