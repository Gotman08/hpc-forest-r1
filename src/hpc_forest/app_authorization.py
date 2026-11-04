"""Application mission authorization of a native worker, checked against its frozen launch."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .core import InfrastructureError, file_digest
from .model_policy import generator_pool, require_identity


def validate_authorization(path: Path, gate: dict, required: set[str]) -> dict:
    require_identity({"model": gate.get("next_model"), "reasoning_effort": gate.get("reasoning_effort")})
    parent = path.parent.resolve()
    if (not re.fullmatch(r"forest-app-[0-9a-f]{32}", parent.name)
            or parent.name != "forest-app-" + str(gate.get("mission_id"))
            or required != {gate.get("mission_id")} or not re.fullmatch(r"[0-9a-f]{32}", gate.get("session_id", ""))
            or type(gate.get("expires_at")) not in {int, float} or gate["expires_at"] <= time.time()
            or gate.get("manifest_sha256") != file_digest(parent / "launch.json")):
        raise InfrastructureError("Invalid or expired application mission authorization")
    manifest = json.loads((parent / "launch.json").read_text(encoding="utf8"))
    if any(gate.get(g) != manifest.get(m) for g, m in (
            ("mission_id", "id"), ("session_id", "session_id"), ("next_model", "model"),
            ("reasoning_effort", "effort"))):
        raise InfrastructureError("Application authorization differs from its frozen mission")
    if gate.get("dsh_romeo") != manifest.get("dsh_romeo"):
        raise InfrastructureError("dsh-romeo connection differs from its frozen mission")
    if generator_pool({"model": gate["next_model"], "reasoning_effort": gate["reasoning_effort"],
                       "generator_pool": gate.get("generator_pool", [])}) != generator_pool({
            "model": manifest["model"], "reasoning_effort": manifest["effort"],
            "generator_pool": manifest.get("generator_pool", [])}):
        raise InfrastructureError("Application authorization changed its generator pool")
    return gate
