"""Codex mailbox wire format: protocol name, canonical JSON bytes and their digest."""
from __future__ import annotations

import hashlib
import json

PROTOCOL = "hpc-forest-codex-mailbox-v1"


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()
