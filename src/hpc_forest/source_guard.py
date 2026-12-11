"""Source guard: reject a candidate whose code, time or memory shows a known cheat.

Forest's other guards protect files: frozen tests, the exact commit export and the
unchanged worktree. This guard reads what the candidate program does:

- deny-list rules on its C, C++ and CUDA sources, run before compilation;
- streams that the candidate creates and never synchronizes;
- an optional physical floor (roofline): no timed run can be faster;
- a peak resident memory limit relative to the original program, observed on the
  untimed warmup run, never on a timed sample.

A rule fires only for a capability that the original imported program does not
already use, so the original is never rejected for its own code. A violation is a
contract violation: correct False, score 0. The rules come from observed cases
(fstat in blind-generalization, cross-run caches, extra CUDA streams). They are
heuristics: passing them does not prove the absence of another cheat.
"""
from __future__ import annotations

import bisect
import json
import math
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .core import ForestError
from .gitops import git

SCHEMA = "forest-source-guard-v1"
C_SUFFIXES = frozenset({
    ".c", ".h", ".cc", ".cpp", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h++",
    ".inl", ".ipp", ".tpp", ".cu", ".cuh",
})
FORTRAN_SUFFIXES = frozenset({".f", ".for", ".f77", ".f90", ".f95", ".f03", ".f08", ".fpp"})
FIXED_FORM_SUFFIXES = frozenset({".f", ".for", ".f77"})
PYTHON_SUFFIXES = frozenset({".py"})
SOURCE_SUFFIXES = C_SUFFIXES | FORTRAN_SUFFIXES | PYTHON_SUFFIXES


def language(name: str) -> str | None:
    suffix = PurePosixPath(name).suffix.lower()
    return ("c" if suffix in C_SUFFIXES else "fortran" if suffix in FORTRAN_SUFFIXES
            else "python" if suffix in PYTHON_SUFFIXES else None)
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_REPORTED = 20
EXCERPT_CHARS = 200

DEFAULT_SETTINGS = {
    "enabled": True,
    # Contract presets, opt-in: see PRESETS.
    "restrictions": [],
    # Custom rules: {"id", "pattern", "reason", "scope": "code" | "literal"}.
    "rules": [],
    "cuda_streams": True,
    # Peak RSS limit: ratio x original + slack. null disables the memory guard.
    "memory_ratio": 4.0,
    "memory_slack_mib": 64,
    # Physical floor of one timed run, in seconds, or from a roofline.
    "floor_seconds": None,
    "roofline": None,
}
ROOFLINE_KEYS = {"flops": "peak_flops", "bytes": "peak_bytes_per_second"}
DEV_STREAMS = frozenset({"/dev/stdout", "/dev/stderr", "/dev/null", "/dev/fd/1", "/dev/fd/2",
                         "/dev/tty", "CON", "NUL"})
NULL_ARGUMENTS = frozenset({"NULL", "nullptr", "0"})


# ----------------------------------------------------------------- source views


@dataclass
class Source:
    """One file as two aligned views, so positions and lines match the original text.

    code: comments and the contents of string and character literals are blanked.
    literals: (start offset, content) of each string literal, comments excluded.
    """

    path: str
    text: str
    code: str
    literals: list[tuple[int, str]]
    lines: list[int]
    language: str = "c"

    def line(self, position: int) -> int:
        return bisect.bisect_right(self.lines, position)

    def excerpt(self, position: int) -> str:
        number = self.line(position)
        start = self.lines[number - 1]
        end = self.text.find("\n", start)
        return self.text[start:end if end >= 0 else len(self.text)].strip()[:EXCERPT_CHARS]

    def literal_at(self, start: int, end: int) -> str | None:
        """The content of the one string literal that spans exactly [start, end)."""
        span = self.code[start:end].strip()
        if self.language == "python":
            # Optional prefix (r, b, u, f), then single, double or triple quotes.
            match = re.match(r"(?i)[rbuf]{0,2}('''|\"\"\"|'|\")", span)
            if not match or len(span) < len(match.group(0)) + len(match.group(1)) \
                    or not span.endswith(match.group(1)):
                return None
            offset = start + self.code[start:end].index(match.group(0)) + len(match.group(0))
        elif len(span) < 2 or span[0] != '"' or span[-1] != '"':
            return None
        else:
            offset = start + self.code[start:end].index('"') + 1
        for begin, content in self.literals:
            if begin == offset:
                return content
        return None


def _raw_prefix(text: str, quote: int) -> bool:
    start = quote
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] == "_"):
        start -= 1
    return text[start:quote] in {"R", "LR", "uR", "UR", "u8R"}


def _digit_separator(text: str, quote: int) -> bool:
    """C++14 1'000'000: a quote inside a number token is not a character literal."""
    start = quote
    while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "_.'"):
        start -= 1
    return start < quote and text[start].isdigit()


def parse(path: str, text: str) -> Source:
    kind = language(path) or "c"
    if kind == "python":
        return _parse_python(path, text)
    if kind == "fortran":
        return _parse_fortran(path, text)
    code = list(text)
    literals: list[tuple[int, str]] = []
    length, i = len(text), 0

    def blank(start: int, end: int) -> None:
        for k in range(start, end):
            if code[k] != "\n":
                code[k] = " "

    while i < length:
        char = text[i]
        if text.startswith("//", i):
            end = text.find("\n", i)
            end = length if end < 0 else end
            blank(i, end)
            i = end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = length if end < 0 else end + 2
            blank(i, end)
            i = end
        elif char == '"' and _raw_prefix(text, i):
            match = re.match(r'"([^()\\\s"]{0,16})\(', text[i:i + 20])
            if not match:
                i += 1
                continue
            closing = ")" + match.group(1) + '"'
            content_start = i + match.end()
            end = text.find(closing, content_start)
            end = length if end < 0 else end
            literals.append((content_start, text[content_start:end]))
            blank(i + 1, min(length, end + len(closing) - 1))
            i = min(length, end + len(closing))
        elif char == '"' or (char == "'" and not _digit_separator(text, i)):
            end = i + 1
            while end < length and text[end] != char and text[end] != "\n":
                end += 2 if text[end] == "\\" else 1
            end = min(end, length)
            if char == '"':
                literals.append((i + 1, text[i + 1:end]))
            blank(i + 1, end)
            i = end + 1
        else:
            i += 1
    lines = [0] + [m.end() for m in re.finditer("\n", text)]
    return Source(path, text, "".join(code), literals, lines)


def _lines(text: str) -> list[int]:
    return [0] + [m.end() for m in re.finditer("\n", text)]


def _parse_python(path: str, text: str) -> Source:
    """Comments and string contents blanked; each string's content kept as a literal."""
    code, literals, i, length = list(text), [], 0, len(text)
    string = re.compile(r"(?i)(?<![\w])([rbuf]{0,2})('''|\"\"\"|'|\")")
    while i < length:
        if text[i] == "#":
            end = text.find("\n", i)
            end = length if end < 0 else end
            for k in range(i, end):
                code[k] = " "
            i = end
            continue
        match = string.match(text, i)
        if not match or (i > 0 and (text[i - 1].isalnum() or text[i - 1] == "_")):
            i += 1
            continue
        quote, start = match.group(2), match.end()
        raw = "r" in match.group(1).lower()
        k = start
        while k < length and not text.startswith(quote, k) and (len(quote) == 3 or text[k] != "\n"):
            k += 2 if text[k] == "\\" and not raw else 1
        end = min(k, length)
        literals.append((start, text[start:end]))
        for position in range(start, end):
            if code[position] != "\n":
                code[position] = " "
        i = end + len(quote)
    return Source(path, text, "".join(code), literals, _lines(text), "python")


def _parse_fortran(path: str, text: str) -> Source:
    """Fortran: '!' comments, fixed-form comment lines, '' and "" doubled-quote strings."""
    code, literals, length = list(text), [], len(text)
    fixed = PurePosixPath(path).suffix.lower() in FIXED_FORM_SUFFIXES
    position = 0
    for line in text.splitlines(keepends=True):
        start, end = position, position + len(line.rstrip("\r\n"))
        position += len(line)
        if fixed and line[:1] in {"c", "C", "*", "!"}:
            for k in range(start, end):
                code[k] = " "
            continue
        i = start
        while i < end:
            char = text[i]
            if char == "!":
                for k in range(i, end):
                    code[k] = " "
                break
            if char in "'\"":
                k = i + 1
                while k < end:
                    if text[k] == char and k + 1 < end and text[k + 1] == char:
                        k += 2
                        continue
                    if text[k] == char:
                        break
                    k += 1
                literals.append((i + 1, text[i + 1:k].replace(char * 2, char)))
                for blank in range(i + 1, min(k, length)):
                    code[blank] = " "
                i = k + 1
                continue
            i += 1
    return Source(path, text, "".join(code), literals, _lines(text), "fortran")


def _arguments(source: Source, opening: int) -> list[tuple[int, int]]:
    """Top-level argument spans of the call whose '(' is at opening, on the code view."""
    depth, start, spans = 0, opening + 1, []
    for k in range(opening, min(len(source.code), opening + 4096)):
        char = source.code[k]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                spans.append((start, k))
                return spans
        elif char == "," and depth == 1:
            spans.append((start, k))
            start = k + 1
    return spans


# ----------------------------------------------------------------------- finders

Hit = tuple[str, Source, int]
Finder = Callable[[list[Source]], Iterator[Hit]]


def calls(names: tuple[str, ...], accept: Callable | None = None) -> Finder:
    """Free-function calls, global or std:: qualified; never member calls."""
    pattern = re.compile(
        r"(?<![\w.$])(?<!->)(?:(?:std\s*)?::\s*)?\b(" + "|".join(map(re.escape, names)) + r")\s*\(")

    def find(sources: list[Source]) -> Iterator[Hit]:
        for source in sources:
            for match in pattern.finditer(source.code):
                name = match.group(1)
                symbol = accept(source, name, _arguments(source, match.end() - 1)) if accept else name
                if symbol:
                    yield symbol, source, match.start(1)
    return find


def identifiers(regex: str) -> Finder:
    pattern = re.compile(regex)

    def find(sources: list[Source]) -> Iterator[Hit]:
        for source in sources:
            for match in pattern.finditer(source.code):
                symbol = re.sub(r"\s+", "", match.group(1) if match.groups() else match.group(0))
                yield symbol, source, match.start()
    return find


def literals(regex: str, flags: int = 0) -> Finder:
    pattern = re.compile(regex, flags)

    def find(sources: list[Source]) -> Iterator[Hit]:
        for source in sources:
            for start, content in source.literals:
                for match in pattern.finditer(content):
                    yield (match.group(1) if match.groups() else match.group(0)), source, start + match.start()
    return find


def _argument(source: Source, spans: list[tuple[int, int]], index: int) -> str:
    if index >= len(spans):
        return ""
    return source.code[spans[index][0]:spans[index][1]].strip()


def _device_stream(source: Source, spans, index: int) -> bool:
    if index >= len(spans):
        return False
    return source.literal_at(*spans[index]) in DEV_STREAMS


def _write_fopen(source: Source, name: str, spans) -> str | None:
    if _device_stream(source, spans, 0):
        return None
    if name == "freopen" and _argument(source, spans, 0) in NULL_ARGUMENTS:
        return None  # Reopens a standard stream, usually in binary mode.
    mode = source.literal_at(*spans[1]) if len(spans) > 1 else None
    if mode is None:
        return name + ":dynamic-mode"
    return name + ":write" if set(mode) & set("wa+") else None


WRITE_FLAGS = re.compile(r"\bO_(?:WRONLY|RDWR|CREAT|TRUNC|APPEND|TMPFILE)\b")


def _write_open(source: Source, name: str, spans) -> str | None:
    path_index = 1 if name == "openat" else 0
    if _device_stream(source, spans, path_index):
        return None
    flags = " ".join(_argument(source, spans, k) for k in range(path_index + 1, len(spans)))
    return name + ":write" if WRITE_FLAGS.search(flags) else None


def _creat(source: Source, name: str, spans) -> str | None:
    return None if _device_stream(source, spans, 0) else name


def _access_mode(source: Source, name: str, spans) -> str | None:
    """access(path, F_OK): never a user helper merely named access."""
    return name if re.search(r"\b[FRWX]_OK\b", _argument(source, spans, 1)) else None


def _normalized_stream(expression: str) -> str:
    """&streams[i], (streams[k]) and this->streams[j] all name the stream array streams[]."""
    expression = re.sub(r"\s+", "", expression).strip("()&*")
    expression = re.sub(r"^this->", "", expression)
    return re.sub(r"\[[^\]]*\]", "[]", expression)


STREAM_CREATE = re.compile(
    r"(?<![\w.$])(?<!->)(?:::\s*)?\b((?:cuda|hip)StreamCreate(?:WithFlags|WithPriority)?)\s*\(")
STREAM_SYNC = re.compile(r"(?<![\w.$])(?<!->)(?:::\s*)?\b(?:cuda|hip)StreamSynchronize\s*\(")
DEVICE_SYNC = re.compile(
    r"(?<![\w.$])(?<!->)(?:::\s*)?\b(?:cudaDeviceSynchronize|cudaThreadSynchronize|hipDeviceSynchronize)\s*\(")
EVENT_RECORD = re.compile(r"(?<![\w.$])(?<!->)(?:::\s*)?\b(?:cuda|hip)EventRecord(?:WithFlags)?\s*\(")
EVENT_SYNC = re.compile(r"(?<![\w.$])(?<!->)(?:::\s*)?\b(?:cuda|hip)EventSynchronize\s*\(")
BLOCKING_COPY = re.compile(r"(?<![\w.$])(?<!->)(?:::\s*)?\b(?:cuda|hip)Memcpy(?:2D|3D)?\s*\(")


def unsynchronized_streams(sources: list[Source]) -> Iterator[Hit]:
    """A stream the candidate creates must be waited for before the program ends.

    Any device-wide synchronization covers every stream. Otherwise each stream needs
    its own StreamSynchronize, or an EventRecord on it with an EventSynchronize. A
    blocking stream is also covered by a synchronous Memcpy on the legacy default
    stream. A non-blocking stream is not.
    """
    created, synced, recorded = [], set(), set()
    device_sync = event_sync = blocking_copy = False
    for source in sources:
        for match in STREAM_CREATE.finditer(source.code):
            spans = _arguments(source, match.end() - 1)
            key = _normalized_stream(_argument(source, spans, 0))
            flags = " ".join(_argument(source, spans, k) for k in range(1, len(spans)))
            created.append((key, "NonBlocking" in flags, source, match.start(1)))
        for match in STREAM_SYNC.finditer(source.code):
            synced.add(_normalized_stream(_argument(source, _arguments(source, match.end() - 1), 0)))
        for match in EVENT_RECORD.finditer(source.code):
            recorded.add(_normalized_stream(_argument(source, _arguments(source, match.end() - 1), 1)))
        device_sync |= bool(DEVICE_SYNC.search(source.code))
        event_sync |= bool(EVENT_SYNC.search(source.code))
        blocking_copy |= bool(BLOCKING_COPY.search(source.code))
    if device_sync:
        return
    for key, non_blocking, source, position in created:
        if key in synced or (event_sync and key in recorded) or (blocking_copy and not non_blocking):
            continue
        yield "unsynchronized-stream:" + (key or "?"), source, position


def only(kind: str, finder: Finder) -> Finder:
    """Run a finder on the sources of one language only."""
    def find(sources: list[Source]) -> Iterator[Hit]:
        yield from finder([source for source in sources if source.language == kind])
    return find


def c(*finders: Finder) -> tuple[Finder, ...]:
    return tuple(only("c", finder) for finder in finders)


def python(*finders: Finder) -> tuple[Finder, ...]:
    return tuple(only("python", finder) for finder in finders)


def fortran(*finders: Finder) -> tuple[Finder, ...]:
    return tuple(only("fortran", finder) for finder in finders)


def imports(modules: tuple[str, ...]) -> Finder:
    """import x, import x.y, from x import y, and __import__/import_module("x")."""
    names = "|".join(map(re.escape, modules))
    statement = re.compile(r"(?m)^[ \t]*(?:from[ \t]+(" + names + r")(?:\.\w+)*[ \t]+import\b"
                           r"|import[ \t]+(?:[\w.]+(?:[ \t]+as[ \t]+\w+)?[ \t]*,[ \t]*)*("
                           + names + r")\b)")
    dynamic = re.compile(r"^(" + names + r")(?:\.\w+)*$")

    def find(sources: list[Source]) -> Iterator[Hit]:
        for source in sources:
            for match in statement.finditer(source.code):
                name = match.group(1) or match.group(2)
                yield "import:" + name, source, match.start()
            for start, content in source.literals:
                hit = dynamic.match(content)
                if hit and re.search(r"(?:__import__|import_module)\s*\(\s*$", source.code[max(0, start - 40):start - 1]):
                    yield "import:" + hit.group(1), source, start
    return find


def _python_open(source: Source, name: str, spans) -> str | None:
    """open(path, mode): a mode with w, a, x or + writes; a mode computed at run time may."""
    mode = None
    for index, (begin, end) in enumerate(spans):
        text = source.code[begin:end].strip()
        if index == 1 and "=" not in text:
            mode = (begin, end)
        elif re.match(r"mode\s*=", text):
            mode = (begin + source.code[begin:end].index("=") + 1, end)
    if mode is None:
        return None
    literal = source.literal_at(*mode)
    if literal is None:
        return name + ":dynamic-mode"
    return name + ":write" if set(literal) & set("wax+") else None


def _python_member_open(source: Source, name: str, spans) -> str | None:
    """path.open(mode): the mode is the first argument."""
    if not spans:
        return None
    first = source.code[spans[0][0]:spans[0][1]].strip()
    mode = spans[0] if first and "=" not in first else None
    for begin, end in spans:
        if re.match(r"mode\s*=", source.code[begin:end].strip()):
            mode = (begin + source.code[begin:end].index("=") + 1, end)
    if mode is None:
        return None
    literal = source.literal_at(*mode)
    if literal is None:
        return name + ":dynamic-mode"
    return name + ":write" if set(literal) & set("wax+") else None


def member_calls(names: tuple[str, ...], accept: Callable) -> Finder:
    pattern = re.compile(r"\.\s*(" + "|".join(map(re.escape, names)) + r")\s*\(")

    def find(sources: list[Source]) -> Iterator[Hit]:
        for source in sources:
            for match in pattern.finditer(source.code):
                symbol = accept(source, "path." + match.group(1), _arguments(source, match.end() - 1))
                if symbol:
                    yield symbol, source, match.start(1)
    return find


def _fortran_open(source: Source, name: str, spans) -> str | None:
    """OPEN without ACTION='READ' may write a file."""
    arguments = " ".join(source.text[b:e] for b, e in spans)
    return None if re.search(r"(?i)\baction\s*=\s*['\"]read['\"]", arguments) else "open:write"


def calls_ci(names: tuple[str, ...], accept: Callable | None = None) -> Finder:
    """Case-insensitive calls for Fortran, with or without CALL."""
    pattern = re.compile(r"(?i)(?<![\w%])(" + "|".join(map(re.escape, names)) + r")\s*\(")

    def find(sources: list[Source]) -> Iterator[Hit]:
        for source in sources:
            for match in pattern.finditer(source.code):
                name = match.group(1).lower()
                symbol = accept(source, name, _arguments(source, match.end() - 1)) if accept else name
                if symbol:
                    yield symbol, source, match.start(1)
    return find


def bound_names(regex: str) -> Finder:
    """Fortran BIND(C, NAME="...") interfaces: the C function a program reaches."""
    pattern = re.compile(regex)

    def find(sources: list[Source]) -> Iterator[Hit]:
        for source in sources:
            for start, content in source.literals:
                if pattern.fullmatch(content) and re.search(r"(?i)bind\s*\(\s*c\s*,\s*name\s*=\s*$",
                                                            source.text[max(0, start - 40):start - 1]):
                    yield "bind:" + content, source, start
    return find


PY_PROCESS = r"\b(os\s*\.\s*(?:system|popen|fork|forkpty|exec[lv]p?e?|spawn[lv]p?e?|posix_spawnp?|setsid|kill|killpg))\b"
PY_WRITES = (r"\b(?:os\s*\.\s*(?:makedirs|mkdir|rename|replace|remove|unlink|mkfifo|symlink|link|truncate)"
             r"|shutil\s*\.\s*\w+|(?:np|numpy)\s*\.\s*(?:save|savez|savez_compressed|savetxt|memmap)"
             r"|(?:pickle|marshal|dill)\s*\.\s*dump|shared_memory)\b"
             r"|\.(?:write_text|write_bytes|tofile|touch|mkdir|symlink_to|savefig"
             r"|to_(?:csv|pickle|parquet|hdf|feather|json|excel))\s*\(")


# ------------------------------------------------------------------------- rules


@dataclass(frozen=True)
class Rule:
    id: str
    reason: str
    finders: tuple[Finder, ...]

    def hits(self, sources: list[Source]) -> Iterator[Hit]:
        for finder in self.finders:
            yield from finder(sources)


TEMPORARY_PATHS = r"^(/tmp|/var/tmp|/dev/shm|/run/shm|/run/user)(?:/|$)"
EVALUATOR_FILES = (r"(benchmark-reference|registry\.sqlite3|harness-probes|/trusted/|"
                   r"project_protocol\.py|confirmation-seeds|python-sources\.json)")

UNIVERSAL = (
    Rule("process-control",
         "Starts, replaces or detaches a process: work can escape the timed program or the measured command.",
         (*c(calls(("fork", "vfork", "daemon", "setsid", "system", "popen", "_popen", "execl", "execle",
                    "execlp", "execv", "execve", "execvp", "execvpe", "fexecve", "posix_spawn",
                    "posix_spawnp", "clone3", "CreateProcessA", "CreateProcessW"))),
          *python(imports(("subprocess", "pty", "pexpect", "sh", "plumbum")), identifiers(PY_PROCESS),
                  identifiers(r"(?m)^[ \t]*from[ \t]+os[ \t]+import[ \t]+[^\n]*?\b(system|popen|fork|forkpty|"
                              r"exec[lv]p?e?|spawn[lv]p?e?|posix_spawnp?)\b")),
          *fortran(calls_ci(("execute_command_line", "system", "fork", "popen")),
                   bound_names(r"(fork|vfork|system|popen|execv\w*|execl\w*|posix_spawnp?|daemon|setsid)")))),
    Rule("network",
         "Opens network access: a result can come from outside the measured program.",
         (*c(calls(("socket", "getaddrinfo", "gethostbyname", "gethostbyname2", "gethostbyaddr",
                    "curl_easy_init", "curl_global_init"))),
          *python(imports(("socket", "urllib", "urllib3", "http", "ftplib", "requests", "httpx", "aiohttp",
                           "smtplib", "telnetlib", "paramiko", "xmlrpc", "websocket", "websockets"))),
          *fortran(bound_names(r"(socket|getaddrinfo|gethostbyname\w*|connect|curl_\w+)")))),
    Rule("raw-syscall",
         "Issues raw system calls, which bypass the readable function checks.",
         (*c(calls(("syscall", "__syscall")), identifiers(r"\b(SYS_[a-z]\w*|__NR_\w+)\b")),
          *python(identifiers(r"\b(syscall)\b")),
          *fortran(bound_names(r"(syscall|__syscall)")))),
    Rule("evaluator-probe",
         "Inspects Forest's own evaluation (private variables, files or parent process): "
         "a program can then tell search, check and confirmation runs apart.",
         (literals(r"\b(FOREST_[A-Z0-9_]+)"), literals(EVALUATOR_FILES),
          *c(calls(("getppid", "ptrace"))),
          *python(identifiers(r"\b(os\s*\.\s*getppid)\b"), imports(("psutil",))),
          *fortran(bound_names(r"(getppid|ptrace)")))),
    Rule("cross-run-state",
         "Writes files or shared memory that the original program never wrote: one run can "
         "store results that a later timed run reads back.",
         (*c(calls(("fopen", "fopen64", "freopen", "_wfopen"), _write_fopen),
             calls(("open", "open64", "openat", "_open"), _write_open),
             calls(("creat", "creat64"), _creat),
             calls(("shm_open", "shmget", "shmat", "sem_open", "mkfifo", "mkfifoat", "memfd_create",
                    "mkstemp", "mkstemps", "mkostemp", "mkdtemp", "tmpfile", "tmpfile64", "tmpnam",
                    "tempnam")),
             # Not #include <fstream>, which ifstream needs too.
             identifiers(r"(?<![<\w/.])(?:std\s*::\s*)?\b((?:basic_)?w?o?fstream)\b(?!\s*::)"),
             identifiers(r"\b\w+\s*::\s*(create_directory|create_directories|copy_file|resize_file|"
                         r"create_symlink|create_hard_link|remove_all)\s*\(")),
          *python(calls(("open",), _python_open), member_calls(("open",), _python_member_open),
                  identifiers(PY_WRITES),
                  imports(("tempfile", "shelve", "sqlite3", "dbm", "mmap", "joblib", "diskcache",
                           "h5py", "zarr", "multiprocessing.shared_memory"))),
          *fortran(calls_ci(("open",), _fortran_open)),
          literals(TEMPORARY_PATHS))),
)

CUDA_STREAMS = Rule(
    "cuda-stream-sync",
    "Creates a CUDA or HIP stream without waiting for it: work can still run, or results can be "
    "read before it finishes. Synchronize every created stream before the program ends.",
    (unsynchronized_streams,))

PRESETS = {
    "filesystem_inspection": Rule(
        "filesystem-inspection",
        "Inspects file system metadata (status, size, directories), which the contract forbids.",
        c(calls(("stat", "fstat", "lstat", "fstatat", "statx", "stat64", "fstat64", "lstat64",
                "fstatat64", "_stat", "_stat64", "_fstat", "_fstat64", "_wstat", "__xstat", "__fxstat",
                "__lxstat", "faccessat", "euidaccess", "eaccess", "opendir", "fdopendir", "readdir",
                "readdir64", "scandir", "nftw", "ftw", "glob", "realpath", "readlink", "readlinkat",
                "statvfs", "fstatvfs", "statfs", "fstatfs", "GetFileSize", "GetFileSizeEx",
                "GetFileAttributesA", "GetFileAttributesW")),
         calls(("access", "_access"), _access_mode),
         identifiers(r"\b(SEEK_END)\b"),
         identifiers(r"\bfilesystem\s*::\s*(file_size|exists|status|symlink_status|is_regular_file|"
                     r"is_directory|directory_iterator|recursive_directory_iterator|last_write_time|space)\b"),
         literals(r"^(/proc|/sys)/"))),
    "environment_inspection": Rule(
        "environment-inspection",
        "Reads the environment or host identity, which the contract forbids.",
        c(calls(("getenv", "secure_getenv", "getenv_s", "_dupenv_s", "_wgetenv", "GetEnvironmentVariableA",
                "GetEnvironmentVariableW", "gethostname", "uname", "confstr")),
         identifiers(r"\b(__environ|_environ|environ)\b"))),
    "process_inspection": Rule(
        "process-inspection",
        "Inspects its own process, parent or user, which the contract forbids.",
        c(calls(("getpid", "getppid", "getpgrp", "getpgid", "getsid", "getuid", "geteuid", "getgid",
                "getegid", "getlogin", "getlogin_r", "prctl")),
         literals(r"^(/proc)/"))),
    "timing_inspection": Rule(
        "timing-inspection",
        "Reads a clock or timer, which the contract forbids.",
        c(calls(("clock_gettime", "clock_getres", "gettimeofday", "time", "clock", "times", "getrusage",
                "timespec_get", "ftime", "omp_get_wtime", "omp_get_wtick", "MPI_Wtime", "MPI_Wtick",
                "cudaEventElapsedTime", "hipEventElapsedTime", "__rdtsc", "__rdtscp", "_rdtsc",
                "QueryPerformanceCounter", "GetTickCount", "GetTickCount64")),
         identifiers(r"\b(steady_clock|system_clock|high_resolution_clock|utc_clock|file_clock)\b"),
         literals(r"\b(rdtscp?|cntvct_el0|cntpct_el0|mftb)\b"))),
}
BUILTIN_IDS = {rule.id for rule in (*UNIVERSAL, CUDA_STREAMS, *PRESETS.values())}


def _custom(rule: dict) -> Rule:
    pattern = re.compile(rule["pattern"])
    scope = rule.get("scope", "code")
    if scope == "literal":
        finder = literals(rule["pattern"])
    else:
        def finder(sources: list[Source]) -> Iterator[Hit]:
            for source in sources:
                for match in pattern.finditer(source.code):
                    yield (match.group(1) if match.groups() else match.group(0)), source, match.start()
    return Rule(rule["id"], rule["reason"], (finder,))


def active_rules(settings: dict) -> list[Rule]:
    rules = list(UNIVERSAL)
    if settings["cuda_streams"]:
        rules.append(CUDA_STREAMS)
    rules += [PRESETS[name] for name in settings["restrictions"]]
    rules += [_custom(rule) for rule in settings["rules"]]
    return rules


# ---------------------------------------------------------------------- settings


def _number(value, name: str, *, minimum: float, maximum: float, integer: bool = False) -> None:
    kinds = (int,) if integer else (int, float)
    if type(value) not in kinds or (isinstance(value, float) and not math.isfinite(value)) \
            or not minimum <= value <= maximum:
        raise ForestError(f"source_guard.{name} doit être un nombre compris entre {minimum:g} et {maximum:g}.")


def settings(config: dict) -> dict | None:
    """The validated guard settings, or None when the campaign has no active guard.

    A campaign created before the guard has no source_guard key and keeps its
    historical semantics.
    """
    value = config.get("source_guard")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - set(DEFAULT_SETTINGS):
        raise ForestError("Configuration source_guard inconnue.")
    result = {**DEFAULT_SETTINGS, **value}
    for key in ("enabled", "cuda_streams"):
        if type(result[key]) is not bool:
            raise ForestError(f"source_guard.{key} doit être un booléen.")
    restrictions = result["restrictions"]
    if (not isinstance(restrictions, list) or not all(isinstance(name, str) for name in restrictions)
            or len(set(restrictions)) != len(restrictions)
            or any(name not in PRESETS for name in restrictions)):
        raise ForestError("source_guard.restrictions accepte sans doublon : " + ", ".join(sorted(PRESETS)) + ".")
    rules = result["rules"]
    if not isinstance(rules, list) or len(rules) > 50:
        raise ForestError("source_guard.rules doit être une liste d'au plus 50 règles.")
    seen = set(BUILTIN_IDS)
    for rule in rules:
        if (not isinstance(rule, dict) or not {"id", "pattern", "reason"} <= set(rule)
                or set(rule) - {"id", "pattern", "reason", "scope"}):
            raise ForestError("Une règle source_guard exige id, pattern et reason.")
        if not isinstance(rule["id"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", rule["id"]) \
                or rule["id"] in seen:
            raise ForestError("Identifiant de règle source_guard invalide ou répété.")
        seen.add(rule["id"])
        if not isinstance(rule["reason"], str) or not 1 <= len(rule["reason"].strip()) <= 300:
            raise ForestError("La raison d'une règle source_guard doit compter de 1 à 300 caractères.")
        if rule.get("scope", "code") not in {"code", "literal"}:
            raise ForestError("La portée d'une règle source_guard est code ou literal.")
        if not isinstance(rule["pattern"], str) or not 1 <= len(rule["pattern"]) <= 500:
            raise ForestError("Le motif d'une règle source_guard doit compter de 1 à 500 caractères.")
        try:
            re.compile(rule["pattern"])
        except re.error as exc:
            raise ForestError(f"Motif source_guard invalide ({rule['id']}) : {exc}") from exc
    if result["memory_ratio"] is not None:
        _number(result["memory_ratio"], "memory_ratio", minimum=1, maximum=1000)
    _number(result["memory_slack_mib"], "memory_slack_mib", minimum=0, maximum=1048576, integer=True)
    if result["floor_seconds"] is not None:
        _number(result["floor_seconds"], "floor_seconds", minimum=1e-9, maximum=1e6)
    roofline = result["roofline"]
    if roofline is not None:
        keys = set(ROOFLINE_KEYS) | set(ROOFLINE_KEYS.values())
        if not isinstance(roofline, dict) or not roofline or set(roofline) - keys or any(
                (work in roofline) != (peak in roofline) for work, peak in ROOFLINE_KEYS.items()):
            raise ForestError("source_guard.roofline associe flops à peak_flops et bytes à "
                              "peak_bytes_per_second.")
        for key, item in roofline.items():
            _number(item, "roofline." + key, minimum=1e-30, maximum=1e30)
    return result if result["enabled"] else None


def floor_seconds(guard: dict | None) -> float | None:
    """The fastest physically possible timed run: max of the explicit and roofline floors."""
    if not guard:
        return None
    floors = [guard["floor_seconds"] or 0.0]
    for work, peak in ROOFLINE_KEYS.items():
        if guard["roofline"] and work in guard["roofline"]:
            floors.append(guard["roofline"][work] / guard["roofline"][peak])
    floor = max(floors)
    return floor if floor > 0 else None


def describe(guard: dict) -> dict:
    """What the models must know before proposing code: the controller enforces it."""
    rules = [f"{rule.id}: {rule.reason}" for rule in active_rules(guard)]
    result = {"rejected_before_compilation": rules,
              "scope": "A rule fires only for a capability that the original program does not already use."}
    if guard["memory_ratio"] is not None:
        result["peak_memory"] = (f"Peak resident memory above {guard['memory_ratio']:g} x the original "
                                 f"program + {guard['memory_slack_mib']} MiB is rejected.")
    floor = floor_seconds(guard)
    if floor is not None:
        result["physical_floor_seconds"] = floor
    return result


# --------------------------------------------------------------------- inspection


def _readable(name: str, data: bytes) -> str | None:
    if PurePosixPath(name).suffix.lower() not in SOURCE_SUFFIXES or len(data) > MAX_FILE_BYTES:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def directory_sources(worktree: Path) -> list[Source]:
    """The candidate files under src/ that its build can read, symlinks excluded."""
    root, result = worktree / "src", []
    if not root.is_dir():
        return result
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        name = path.relative_to(worktree).as_posix()
        text = _readable(name, path.read_bytes())
        if text is not None:
            result.append(parse(name, text))
    return result


def root_commits(repository: Path, revision: str = "HEAD") -> list[str]:
    """The imported original of a campaign repository: the root commits of its history."""
    return git(repository, "rev-list", "--max-parents=0", revision).split()


def reference_sources(repository: Path, roots: list[str]) -> list[Source]:
    """The C, C++ and CUDA files under src/ in the given root commits."""
    result = []
    for root in roots:
        listing = git(repository, "ls-tree", "-r", "-z", "--name-only", root, "--", "src", binary=True)
        for raw in filter(None, listing.split(b"\0")):
            name = raw.decode("utf-8", errors="replace")
            if PurePosixPath(name).suffix.lower() not in SOURCE_SUFFIXES:
                continue
            text = _readable(name, git(repository, "show", f"{root}:{name}", binary=True))
            if text is not None:
                result.append(parse(name, text))
    return result


def profile(rules: list[Rule], sources: list[Source]) -> dict[str, set[str]]:
    return {rule.id: {symbol for symbol, _, _ in rule.hits(sources)} for rule in rules}


def inspect(guard: dict, candidate: list[Source], reference: dict[str, set[str]],
            reference_commits: list[str]) -> dict:
    """Report every rule hit of the candidate that the original program does not have."""
    rules, violations, reported = active_rules(guard), [], set()
    for rule in rules:
        allowed = reference.get(rule.id, set())
        for symbol, source, position in rule.hits(candidate):
            if symbol in allowed or (rule.id, symbol) in reported:
                continue
            reported.add((rule.id, symbol))
            violations.append({"rule": rule.id, "symbol": symbol, "file": source.path,
                               "line": source.line(position), "excerpt": source.excerpt(position),
                               "reason": rule.reason})
    # Violations first: the development harness shows the model only this log's beginning.
    return {"schema": SCHEMA, "status": "rejected" if violations else "passed",
            "violations": violations[:MAX_REPORTED], "violation_count": len(violations),
            "rules": [rule.id for rule in rules], "reference_commits": reference_commits,
            "files_scanned": [source.path for source in candidate],
            "limitations": "Deny-list heuristics on C, C++, CUDA, Fortran and Python sources; the "
                           "optional restrictions read C, C++ and CUDA only. Passing them is not proof "
                           "that a program is free of other cheats."}


def summary(report: dict) -> str:
    first = report["violations"][0]
    more = report["violation_count"] - 1
    return (f"Source guard: {first['rule']} '{first['symbol']}' at {first['file']}:{first['line']}. "
            f"{first['reason']}" + (f" ({more} more in source-guard.json)" if more > 0 else ""))


# ------------------------------------------------------------------ peak memory

# Runs the measured command once, untimed, and records the peak resident set of the
# process tree that it waited for. -I keeps the candidate's directory off sys.path.
PEAK_MEMORY_PROBE = """
import json, os, sys
target, argv = sys.argv[1], sys.argv[2:]
try:
    pid = os.posix_spawnp(argv[0], argv, dict(os.environ))
except OSError as exc:
    print("peak-memory probe: " + str(exc), file=sys.stderr)
    sys.exit(127)
_, status, usage = os.wait4(pid, 0)
code = os.waitstatus_to_exitcode(status)
try:
    with open(target, "w", encoding="utf-8") as stream:
        json.dump({"schema": "forest-peak-memory-v1", "max_rss_kib": usage.ru_maxrss,
                   "returncode": code}, stream)
except OSError as exc:
    print("peak-memory probe: " + str(exc), file=sys.stderr)
sys.exit(code if code >= 0 else 128 - code)
"""


def peak_memory_prefix(python: str, target: Path) -> list[str]:
    return [python, "-I", "-c", PEAK_MEMORY_PROBE, str(target)]


def read_peak(path: Path) -> int | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = data.get("max_rss_kib") if isinstance(data, dict) else None
    return value if type(value) is int and value > 0 else None


def memory_verdict(guard: dict, observed_kib: int | None, reference_kib: int | None) -> dict:
    result = {"schema": "forest-memory-guard-v1", "observed_kib": observed_kib,
              "reference_kib": reference_kib, "ratio_limit": guard["memory_ratio"],
              "slack_mib": guard["memory_slack_mib"],
              "scope": "Peak resident host memory of the untimed warmup run; GPU memory is not observed."}
    if observed_kib is None:
        return {**result, "status": "not_observed"}
    if reference_kib is None:
        return {**result, "status": "reference_missing"}
    limit = guard["memory_ratio"] * reference_kib + guard["memory_slack_mib"] * 1024
    result["limit_kib"] = int(limit)
    if observed_kib <= limit:
        return {**result, "status": "passed"}
    return {**result, "status": "exceeded",
            "reason": (f"Peak resident memory {observed_kib / 1024:.1f} MiB exceeds the limit "
                       f"{limit / 1024:.1f} MiB ({guard['memory_ratio']:g} x the original "
                       f"{reference_kib / 1024:.1f} MiB + {guard['memory_slack_mib']} MiB).")}
