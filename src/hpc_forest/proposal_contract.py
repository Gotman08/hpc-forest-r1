"""Transport-independent schema and file validation of one proposed source experiment."""
from __future__ import annotations

from pathlib import Path, PurePosixPath

from .core import CandidateRejected
from .support.sources import MAX_SOURCE_BYTES

SOURCE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "hypothesis": {"type": "string"},
        "transformations": {"type": "array", "items": {"type": "string"}},
        "sources_kept": {"type": "array", "items": {"type": "string"}},
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
        "notes": {"type": "string"},
    },
    "required": ["hypothesis", "transformations", "sources_kept", "files", "notes"],
}


def validate_files(worktree: Path, data: dict, source_ids: list[str]) -> list[tuple[Path, str]]:
    if not isinstance(data, dict) or set(data) != set(SOURCE_SCHEMA["required"]):
        raise CandidateRejected("Local model response does not match the result contract")
    if not isinstance(data["hypothesis"], str) or not isinstance(data["notes"], str):
        raise CandidateRejected("Invalid hypothesis/notes")
    if not isinstance(data["transformations"], list) or not all(
        isinstance(x, str) for x in data["transformations"]
    ):
        raise CandidateRejected("Invalid transformation list")
    kept = data["sources_kept"]
    if (
        not isinstance(kept, list)
        or any(s not in source_ids for s in kept)
        or len(set(kept)) != len(kept)
    ):
        raise CandidateRejected("Unknown or repeated integration source")
    files = data["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 20:
        raise CandidateRejected("Expected one to twenty source files")
    result, seen, total = [], set(), 0
    if (worktree / "src").is_symlink():
        raise CandidateRejected("Source root must not be a symlink")
    src_root = (worktree / "src").resolve()
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "content"}:
            raise CandidateRejected("Invalid source file object")
        name, content = item["path"], item["content"]
        if not isinstance(name, str) or not isinstance(content, str):
            raise CandidateRejected("Source path and content must be text")
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or "\\" in name
            or ":" in name
            or "\0" in name
            or ".." in path.parts
            or len(path.parts) < 2
            or path.parts[0] != "src"
            or any(part.startswith(".") for part in path.parts)
        ):
            raise CandidateRejected("Local model attempted to write outside allowed source paths")
        destination = worktree.joinpath(*path.parts)
        if src_root not in destination.resolve().parents or destination.is_symlink():
            raise CandidateRejected("Source path escapes its worktree")
        if destination.exists() and not destination.is_file():
            raise CandidateRejected("Source destination is not a regular file")
        key = name.casefold()
        if key in seen:
            raise CandidateRejected("Repeated source destination")
        seen.add(key)
        total += len(content.encode("utf-8"))
        if total > MAX_SOURCE_BYTES:
            raise CandidateRejected("Source result exceeds one MiB")
        result.append((destination, content))
    return result
