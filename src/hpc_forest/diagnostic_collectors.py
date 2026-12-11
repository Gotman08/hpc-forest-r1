"""Extensible, shell-free profiler plans for an already authorized workload.

Adapters describe native evidence, never a speedup or an official score. New
adapters must implement discovery, typed options, bounded collection and units.
"""
from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Collector:
    tools: tuple[str, ...]
    platforms: tuple[str, ...]
    scope: str
    units: str
    limitations: str
    reference: str


COLLECTORS = {
    "runtime": Collector((), (), "Whole fixed workload", "seconds (wall clock)",
        "Diagnostic elapsed time includes launch and instrumentation overhead; not an official sample.", ""),
    "perf-stat": Collector(("perf",), ("Linux",), "Local process and inherited children",
        "Native event units; enabled/running percentage accompanies multiplexed counters",
        "PMU permissions and architecture constrain events. Remote MPI ranks are not local children.",
        "https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/tools/perf/Documentation/perf-stat.txt"),
    "perf-record": Collector(("perf",), ("Linux",), "Sampled local stacks, symbols and annotated instructions",
        "Samples and event periods; report percentages are not elapsed seconds",
        "Unwinding, debug symbols, sampling skid and lost samples limit line attribution.",
        "https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git/tree/tools/perf/Documentation/perf-record.txt"),
    "hpctoolkit": Collector(("hpcrun", "hpcstruct", "hpcprof"), ("Linux",),
        "Calling contexts, threads and MPI ranks; CPU/GPU events selected from hpcrun -L",
        "Native HPCToolkit event units and sampling periods",
        "OMPT, MPI and GPU support depend on this build/runtime. Database needs HPCViewer for graphical exploration.",
        "https://hpctoolkit.org/documentation.html"),
    "nsys": Collector(("nsys",), ("Linux",), "CPU/GPU timeline, CUDA API, transfers, synchronization, MPI/NVTX",
        "Native trace timestamps and statistics units (typically ns); percentages use report-specific denominators",
        "Tracing perturbs timing; CPU sampling disabled by default. Multi-rank output is per rank.",
        "https://docs.nvidia.com/nsight-systems/UserGuide/index.html"),
    "ncu": Collector(("ncu",), ("Linux",), "Selected NVIDIA CUDA kernels, source/SASS and device metrics",
        "Metric-specific units emitted by ncu; retain metric name, unit and replay context",
        "Requires counter permission and supported GPU. Replay/cache control perturb execution; no end-to-end timing.",
        "https://docs.nvidia.com/nsight-compute/NsightComputeCli/index.html"),
    "compiler": Collector((), ("Linux", "Darwin"), "Intercepted compiler invocations, optimization reports and intermediate files",
        "Compiler remarks, not time measurements",
        "PATH wrappers cannot intercept absolute compiler paths or cached objects. CUDA-kernel diagnostics also capture dynamic NVRTC output without changing its options. Coverage is explicit; remarks are not causal proof.",
        "https://gcc.gnu.org/onlinedocs/gcc/Developer-Options.html"),
    "disassembly": Collector(("objdump",), (), "Binary machine instructions, symbols, source and line mapping",
        "Addresses/instructions, not dynamic costs",
        "CUDA-kernel diagnostics use cuobjdump on captured NVRTC CUBIN, not the host launcher. Source mapping requires debug information; optimized code can map ambiguously.",
        "https://sourceware.org/binutils/docs/binutils/objdump.html"),
    "scorep": Collector(("scorep", "scorep-info"), ("Linux",), "Instrumented MPI/OpenMP/hybrid profile or trace",
        "Native CUBE/OTF2 units and event definitions",
        "Requires diagnostic rebuild via intercepted compilers and matching MPI/OpenMP adapters; overhead can be large.",
        "https://perftools.pages.jsc.fz-juelich.de/cicd/scorep/tags/latest/html/scoreptools.html"),
    "scalasca": Collector(("scorep", "scorep-info", "scalasca"), ("Linux",),
        "Score-P trace analysis of MPI/OpenMP waits and communication",
        "Native CUBE/OTF2 units; distinguish wait-state attribution from causation",
        "Requires a compatible instrumented MPI build and existing allocation; never submits another job.",
        "https://www.scalasca.org/software/scalasca-2.x/documentation.html"),
    "maqao-lprof": Collector(("maqao",), ("Linux",),
        "Sampled functions and loops of the local process tree, with MAQAO loop IDs",
        "Native LProf units: sample counts, time percentages and seconds as printed by MAQAO",
        "Sampling at sampling_rate (default high, 1000 Hz): a sub-second run still gives few samples; "
        "MAQAO warns when it collected too few. Kernel samples need perf_event_paranoid <= 1 (ROMEO nodes "
        "report 2): MAQAO then warns and samples user code only. Debug symbols limit attribution. "
        "Loop IDs feed maqao-cqa on the same commit. MPI launchers are not adapted.",
        "https://www.maqao.org/documentation.html"),
    "maqao-cqa": Collector(("maqao",), ("Linux",),
        "Static code quality analysis of loops or function bodies in the diagnostic binary",
        "Static cycle estimates per iteration, vectorization ratios and bottleneck hints from the CPU model",
        "No execution: estimates assume L1 hits and the modeled microarchitecture. Not a timing.",
        "https://www.maqao.org/documentation.html"),
    "maqao-oneview": Collector(("maqao",), ("Linux",),
        "ONE View level 1 report: LProf profile, CQA of hot loops and global metrics",
        "Native ONE View text report units; percentages use MAQAO's denominators",
        "Runs the workload under LProf at sampling_rate (default high); requires a direct executable workload. "
        "The text report is maqao-oneview.log; the program's own output is in maqao-oneview/logs/run_0/lprof.log. "
        "CQA estimates are static. MPI launchers are not adapted.",
        "https://www.maqao.org/documentation.html"),
}

PROBES = {
    "perf": ("--version",), "hpcrun": ("--version",), "hpcstruct": ("--version",),
    "hpcprof": ("--version",), "nsys": ("--version",), "ncu": ("--version",),
    "objdump": ("--version",), "scorep": ("--version",), "scorep-info": ("config-summary",),
    "cuobjdump": ("--version",), "nvdisasm": ("--version",),
    "scalasca": ("--version",), "maqao": ("--version",), "nvidia-smi": ("--query-gpu=name,driver_version,compute_cap", "--format=csv"),
}
DETAIL_PROBES = {
    "perf": ("list", "--raw-dump"), "hpcrun": ("-L",),
    "nsys": ("status", "--environment"), "ncu": ("--query-metrics",),
    "scorep-info": ("config-summary",),
}


# LProf rates (samples per second): lowest 10, low 50, medium 200 (MAQAO's
# default), high 1000, highest 2000. Forest workloads run for seconds, where
# medium gave 57 samples on a 0.3 s ROMEO run and high 287 (2026-12-07).
MAQAO_SAMPLING_RATES = ("lowest", "low", "medium", "high", "highest")
MAQAO_DEFAULT_SAMPLING_RATE = "high"


def options_for(collector, options):
    if collector not in COLLECTORS:
        raise ValueError("Unknown collector")
    options = options or {}
    keys = {"perf-stat": {"events"}, "perf-record": {"event", "frequency", "symbol"},
            "hpctoolkit": {"events", "trace"}, "nsys": {"trace"},
            "ncu": {"kernel", "metrics", "launch_count", "launch_skip"},
            "scorep": {"trace"}, "scalasca": set(), "maqao-cqa": {"function", "loops"},
            "maqao-lprof": {"sampling_rate"}, "maqao-oneview": {"sampling_rate"}}.get(collector, set())
    if not isinstance(options, dict) or set(options) - keys:
        raise ValueError("Unknown collector options")
    for key in {"events", "metrics"} & options.keys():
        if (not isinstance(options[key], list) or not 1 <= len(options[key]) <= 16
                or any(not isinstance(s, str) or not re.fullmatch(r"[A-Za-z0-9_.:=/-]{1,160}", s)
                       or s.startswith("-") for s in options[key])):
            raise ValueError("Invalid event/metric names")
    for key in {"event", "symbol", "kernel"} & options.keys():
        if (not isinstance(options[key], str) or not 1 <= len(options[key]) <= 240
                or options[key].startswith("-") or any(ord(c) < 32 for c in options[key])):
            raise ValueError("Invalid collector filter")
    if "function" in options and (not isinstance(options["function"], str)
            or not re.fullmatch(r"[A-Za-z0-9_.*+?^$()\[\]|:<>~-]{1,200}", options["function"])
            or options["function"].startswith("-")):
        raise ValueError("Invalid MAQAO function pattern")
    if "loops" in options and (not isinstance(options["loops"], list) or not 1 <= len(options["loops"]) <= 32
                               or any(type(n) is not int or not 0 <= n <= 10**7 for n in options["loops"])):
        raise ValueError("Invalid MAQAO loop IDs")
    if {"function", "loops"} <= options.keys():
        raise ValueError("Choose MAQAO loops or a function pattern, not both")
    if "sampling_rate" in options and options["sampling_rate"] not in MAQAO_SAMPLING_RATES:
        raise ValueError("Invalid MAQAO sampling_rate: " + "/".join(MAQAO_SAMPLING_RATES))
    for key, lo, hi in (("frequency", 1, 1000), ("launch_count", 1, 20), ("launch_skip", 0, 100000)):
        if key in options and (type(options[key]) is not int or not lo <= options[key] <= hi):
            raise ValueError("Invalid collector limit")
    if "trace" in options:
        if collector == "nsys":
            if (not isinstance(options["trace"], list) or not options["trace"]
                    or any(t not in {"cuda", "nvtx", "osrt", "mpi", "openmp"} for t in options["trace"])):
                raise ValueError("Unsupported Nsight trace domain")
        elif type(options["trace"]) is not bool:
            raise ValueError("trace must be boolean")
    return options


# Unquoted characters that make bash do more than run one program.
_SHELL_ACTIVE = set("|&;()$`*?[]{}~!#\n\r")
# Collectors that read the diagnostic binary without running the workload.
STATIC_COLLECTORS = {"compiler", "disassembly", "maqao-cqa"}


def parse_workload(text):
    """Split a benchmark command into argv and its file redirections, without a shell.

    Supported: words with quotes and backslashes, one stdin file (`< file`),
    one stdout target (`> file`, `>> file`, `1> file`, `&> file`, `>&2`) and
    stderr redirections (`2> file`, `2>&1`). The workload reads the stdin file
    and writes stdout to the target. Stderr always stays in the preserved log:
    the profiler shares it with the workload and reports there. Anything else
    (pipes, lists, expansions, globs, here-documents, other descriptors) needs
    a dedicated adapter and is refused.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty benchmark command")
    tokens = []  # ("word", text) or ("op", operator, descriptor or None)
    word, quoted, started, index = [], False, False, 0

    def finish():
        nonlocal word, quoted, started
        if started:
            tokens.append(("word", "".join(word)))
        word, quoted, started = [], False, False

    while index < len(text):
        char = text[index]
        if char in " \t":
            finish()
            index += 1
        elif char == "'":
            end = text.find("'", index + 1)
            if end < 0:
                raise ValueError("Unclosed single quote in the benchmark command")
            word.append(text[index + 1:end])
            quoted = started = True
            index = end + 1
        elif char == '"':
            index += 1
            while True:
                if index >= len(text):
                    raise ValueError("Unclosed double quote in the benchmark command")
                inner = text[index]
                if inner == '"':
                    break
                if inner in "$`!":
                    raise ValueError("Shell expansion in the benchmark command needs a dedicated adapter")
                if inner == "\\" and index + 1 < len(text) and text[index + 1] in '"\\$`':
                    word.append(text[index + 1])
                    index += 2
                    continue
                word.append(inner)
                index += 1
            quoted = started = True
            index += 1
        elif char == "\\":
            if index + 1 >= len(text) or text[index + 1] in "\n\r":
                raise ValueError("Line continuation in the benchmark command needs a dedicated adapter")
            word.append(text[index + 1])
            quoted = started = True
            index += 2
        elif char in "<>" or (char == "&" and text[index + 1:index + 2] == ">"):
            descriptor = None
            if started and not quoted and "".join(word).isdigit():
                descriptor = int("".join(word))
                word, started = [], False
            finish()
            operator = next(op for op in ("&>>", "&>", ">>", ">&", ">|", ">", "<<", "<&", "<>", "<")
                            if text.startswith(op, index))
            tokens.append(("op", operator, descriptor))
            index += len(operator)
        elif char in _SHELL_ACTIVE:
            raise ValueError(f"Shell syntax {char!r} in the benchmark command needs a dedicated adapter")
        else:
            word.append(char)
            started = True
            index += 1
    finish()

    argv, stdin, stdout, append, stderr = [], None, None, False, []
    position = 0
    while position < len(tokens):
        token = tokens[position]
        if token[0] == "word":
            argv.append(token[1])
            position += 1
            continue
        _, operator, descriptor = token
        if position + 1 >= len(tokens) or tokens[position + 1][0] != "word":
            raise ValueError(f"Redirection {operator} has no target in the benchmark command")
        target = tokens[position + 1][1]
        position += 2
        if operator in {"<<", "<&", "<>", ">|"}:
            raise ValueError(f"Redirection {operator} in the benchmark command needs a dedicated adapter")
        if not target:
            raise ValueError("Empty redirection target in the benchmark command")
        if operator.startswith("&"):
            if descriptor is not None:
                raise ValueError("Unsupported descriptor redirection in the benchmark command")
            stderr.append(operator + target)
            descriptor, operator = 1, operator[1:]
        descriptor = (0 if operator == "<" else 1) if descriptor is None else descriptor
        if operator == ">&":
            if (descriptor, target) == (2, "1"):
                stderr.append("2>&1")
            elif (descriptor, target) == (1, "2"):
                if stdout is not None:
                    raise ValueError("Several stdout redirections in the benchmark command")
                stdout = ""  # The workload's stdout joins stderr in the preserved log.
            else:
                raise ValueError("Unsupported descriptor duplication in the benchmark command")
        elif descriptor == 0 and operator == "<":
            if stdin is not None:
                raise ValueError("Several stdin redirections in the benchmark command")
            stdin = target
        elif descriptor == 1 and operator in {">", ">>"}:
            if stdout is not None:
                raise ValueError("Several stdout redirections in the benchmark command")
            stdout, append = target, operator == ">>"
        elif descriptor == 2 and operator in {">", ">>"}:
            stderr.append("2" + operator + target)
        else:
            raise ValueError("Unsupported redirection descriptor in the benchmark command")
    if not argv:
        raise ValueError("The benchmark command names no program")
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argv[0], re.S):
        raise ValueError("Environment assignments in the benchmark command need a dedicated adapter")
    return {"argv": argv, "stdin": stdin, "stdout": stdout or None, "append": append,
            "stderr_redirections": stderr}


def launch_parts(workload):
    """Separate a recognized MPI launcher from its rank command, including scripts.

    A program/bundle path occurring as an argument is not a command boundary.
    Unknown launcher syntax needs an adapter rather than guessed instrumentation.
    """
    launchers = {"srun", "mpirun", "mpiexec", "mpiexec.hydra", "orterun"}
    if not workload:
        raise ValueError("Empty diagnostic workload")
    if Path(workload[0]).name not in launchers:
        if any(Path(arg).name in launchers for arg in workload[1:]):
            raise ValueError("Wrapped MPI launcher requires an explicit workload adapter")
        return [], workload
    if ":" in workload:
        raise ValueError("MPMD launcher requires an explicit workload adapter")
    valued = {"-n", "-np", "--np", "--ntasks", "-N", "--nodes", "-c", "--cpus-per-task",
              "--ntasks-per-node", "--gpus-per-task", "--gpus-per-node", "--cpu-bind", "--gpu-bind",
              "--mpi", "--map-by", "--bind-to", "--rank-by", "--host", "-host", "--hostfile",
              "-hostfile", "--machinefile", "-machinefile", "--wdir", "-wdir", "--chdir", "-D",
              "--export", "-x", "--kill-on-bad-exit"}
    flags = {"--overcommit", "--exclusive", "--overlap", "--unbuffered", "--label", "-l",
             "--tag-output", "--timestamp-output", "--report-bindings", "--oversubscribe",
             "--use-hwthread-cpus", "--allow-run-as-root"}
    index = 1
    while index < len(workload):
        arg = workload[index]
        if arg == "--":
            index += 1
            break
        if not arg.startswith("-"):
            break
        option, equal, value = arg.partition("=")
        if option in flags and not equal:
            index += 1
        elif option in valued and equal and value:
            index += 1
        elif option in valued and not equal and index + 1 < len(workload):
            index += 2
        elif re.fullmatch(r"-(?:np|n|N|c)\d+", arg):
            index += 1
        else:
            raise ValueError("Unsupported MPI launcher option; an explicit workload adapter is required")
    if index >= len(workload):
        raise ValueError("MPI launcher has no rank command")
    return workload[:index], workload[index:]


def collect(collector, options, workload, binary, output, run, tools, streams=None):
    """Run typed commands using an injected bounded executor. No arbitrary CLI flags.

    streams holds the workload's stdin file and stdout target from its
    benchmark command. Only commands that run the workload receive them; the
    profiler wrapping it shares them, as it would under the shell.
    """
    options = options_for(collector, options)
    app = list(workload)
    # Instrument the whole wrapper, or each rank after a recognized MPI launcher.
    launcher, rank = launch_parts(app) if collector in {"hpctoolkit", "nsys", "ncu"} else ([], app)
    redirections = {key: value for key, value in (streams or {}).items() if value}
    def command(name, args, *, env=None, workload=False, stdout=True):
        extra = redirections if workload else {}
        if not stdout:
            # The profiler writes the program's output elsewhere and its report on stdout.
            extra = {key: value for key, value in extra.items() if key not in {"stdout", "append"}}
        return run([tools.get(args[0], args[0]), *map(str, args[1:])], name, env=env, **extra)
    def per_rank(prefix):
        return [*launcher, *prefix, *rank]
    if collector == "runtime":
        command("runtime", app, workload=True)
    elif collector == "perf-stat":
        command("perf-stat", ["perf", "stat", "-x", ";", "-o", output / "counters.csv",
                              "-e", ",".join(options.get("events", ["task-clock", "cycles", "instructions"])), "--", *app],
                workload=True)
    elif collector == "perf-record":
        command("perf-record", ["perf", "record", "-o", output / "perf.data", "-g", "--call-graph", "dwarf",
                                "-F", options.get("frequency", 99), "-e", options.get("event", "cpu-clock"), "--", *app],
                workload=True)
        command("perf-report", ["perf", "report", "--stdio", "--header", "-i", output / "perf.data"])
        args = ["perf", "annotate", "--stdio", "-i", output / "perf.data"]
        if options.get("symbol"):
            args += ["--symbol", options["symbol"]]
        command("perf-annotate", args)
    elif collector == "hpctoolkit":
        measurement = output / "hpctoolkit-measurements"
        prefix = [tools["hpcrun"], "-o", str(measurement)]
        for event in options.get("events", ["CPUTIME"]):
            prefix += ["-e", event]
        if options.get("trace"):
            prefix.append("-t")
        command("hpcrun", per_rank(prefix), workload=True)
        command("hpcstruct", ["hpcstruct", "-j", "1", measurement])
        command("hpcprof", ["hpcprof", "-o", output / "hpctoolkit-database", measurement])
    elif collector == "nsys":
        report = output / ("timeline-%q{SLURM_PROCID}-%p" if launcher else "timeline")
        command("nsys-profile", per_rank([tools["nsys"], "profile", "--sample=none", "--cpuctxsw=none",
            "--trace=" + ",".join(options.get("trace", ["cuda", "nvtx", "osrt"])),
            "--force-overwrite=false", "--output=" + str(report)]), workload=True)
        for number, path in enumerate(sorted(output.glob("*.nsys-rep"))):
            command(f"nsys-stats-{number}", ["nsys", "stats", "--format", "csv", path])
            # stats exports SQLite beside the report. Retain it for structured
            # timeline reads; don't flatten correlations into a single top-N list.
            if not path.with_suffix(".sqlite").exists():
                command(f"nsys-export-{number}", ["nsys", "export", "--type", "sqlite",
                    "--output", path.with_suffix(".sqlite"), path])
        if not list(output.glob("*.nsys-rep")):
            raise ValueError("Nsight Systems produced no report")
    elif collector == "ncu":
        if launcher:
            raise ValueError("Concurrent MPI kernel replay is not enabled; requires a separately authorized rank workload")
        prefix = ["ncu", "--target-processes", "all", "--clock-control", "none", "--cache-control", "none",
                  "--launch-count", options.get("launch_count", 1), "--launch-skip", options.get("launch_skip", 0),
                  "--export", output / "kernels", "--import-source", "yes"]
        if options.get("kernel"):
            prefix += ["--kernel-name", options["kernel"]]
        prefix += ["--metrics", ",".join(options["metrics"])] if options.get("metrics") else ["--set", "basic"]
        command("ncu-profile", [*prefix, *app], workload=True)
        command("ncu-metrics", ["ncu", "--import", output / "kernels.ncu-rep", "--page", "raw", "--csv"])
        command("ncu-source", ["ncu", "--import", output / "kernels.ncu-rep", "--page", "source", "--print-source", "cuda,sass"])
    elif collector == "disassembly":
        command("disassembly", ["objdump", "-d", "-S", "-l", "-C", binary])
        command("binary-headers", ["objdump", "-p", binary])
    elif collector in {"scorep", "scalasca"}:
        env = {"SCOREP_EXPERIMENT_DIRECTORY": str(output / "scorep-measurement"),
               "SCOREP_ENABLE_PROFILING": "true", "SCOREP_ENABLE_TRACING":
                   "true" if options.get("trace") or collector == "scalasca" else "false",
               "SCOREP_TOTAL_MEMORY": "32M"}
        if collector == "scalasca":
            command("scalasca", ["scalasca", "-analyze", "-t", "-e", output / "scorep-measurement", *app], env=env,
                    workload=True)
        else:
            command("scorep-measurement", app, env=env, workload=True)
    elif collector.startswith("maqao-"):
        maqao(collector, options, app, binary, output, command)
    elif collector != "compiler":
        raise ValueError("Collector has no implementation")


def maqao(collector, options, app, binary, output, command):
    """MAQAO adapters: LProf, CQA and ONE View on the diagnostic binary.

    Text reports go to the preserved logs. MPI launchers need a dedicated
    adapter (--mpi-command), so they are refused rather than guessed.
    """
    if collector != "maqao-cqa":
        launcher, _ = launch_parts(app)
        if launcher:
            raise ValueError("MAQAO MPI profiling requires an explicit workload adapter")
    rate = options.get("sampling_rate", MAQAO_DEFAULT_SAMPLING_RATE)
    if collector == "maqao-lprof":
        experiment = output / "maqao-lprof"
        command("maqao-lprof", ["maqao", "lprof", "-xp=" + str(experiment), "--sampling-rate=" + rate,
                                "--", *app], workload=True)
        command("maqao-lprof-functions", ["maqao", "lprof", "-xp=" + str(experiment), "-df"])
        command("maqao-lprof-loops", ["maqao", "lprof", "-xp=" + str(experiment), "-dl"])
    elif collector == "maqao-cqa":
        if options.get("loops"):
            selection = "-loop=" + ",".join(map(str, options["loops"]))
        else:
            selection = "-fct-loops=" + options.get("function", ".*")
        command("maqao-cqa", ["maqao", "cqa", binary, selection])
    else:
        # ONE View analyses the first command word: a wrapper would profile the wrong binary.
        if Path(app[0]).resolve() != Path(binary).resolve():
            raise ValueError("MAQAO ONE View requires the diagnostic binary as the direct workload; use maqao-lprof")
        # ONE View sends the program's output to <xp>/logs/run_0/lprof.log and prints
        # its text report on stdout. The benchmark's stdout target (often /dev/null)
        # would discard that report: only stdin is given to it (ROMEO, 2026-12-07).
        command("maqao-oneview", ["maqao", "oneview", "-R1", "--output-format=text",
                                  "-xp=" + str(output / "maqao-oneview"), "--lprof-params=sampling-rate=" + rate,
                                  "--", *app], workload=True, stdout=False)


def perf_counters(path):
    """Keep unsupported/not-counted values null, with their literal reason and units."""
    result = []
    if not path.exists():
        return result
    for row in csv.reader(io.StringIO(path.read_text(errors="replace")), delimiter=";"):
        if len(row) < 3 or row[0].startswith("#"):
            continue
        try:
            number = float(row[0].strip())
            number = number if math.isfinite(number) else None
        except ValueError:
            number = None
        result.append({"value": number, "unit": row[1].strip(), "event": row[2].strip(),
                       "unavailable_reason": row[0].strip() if number is None else None,
                       "runtime_ns": row[3].strip() if len(row) > 3 else None,
                       "running_percent": row[4].strip() if len(row) > 4 else None,
                       "raw_fields": row})
    return result
