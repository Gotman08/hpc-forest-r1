"""One-way source proposals through an owned mailbox; evaluation stays on ROMEO."""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

from . import diagnostics_contract
from .backends import NO_INTEGRATION_SOURCES, Generated, deadline_not_started
from .codex_conversation import ASSEMBLY_META_ROLES, next_turn, verify_receipt
from .core import CandidateRejected, InfrastructureError, Mission, atomic_json
from .forest import persistent_mother
from .integration_contract import selection_messages
from .mailbox_wire import PROTOCOL, json_bytes, sha256
from .model_policy import (
    EFFORT,
    MODEL,
    generator_pool,
    mission_identity,
    require_identity,
    require_request_identity,
)
from .registry import Registry
from .source_request import apply_proposal, proposal_messages
from .support.budgets import (
    FINISH_STARTED,
    NATIVE_TOKEN_CEILING,
    OBSERVE_TOKENS,
    adaptive,
    expired,
    generation_deadline,
    time_left,
    unlimited_tokens,
)

MAX_REQUEST_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
HEARTBEAT_GRACE_SECONDS = 180
# Windows can briefly deny reads while an atomic rename closes its handle.
# Persistent denial still fails; no permissions or content checks are relaxed.
_FILE_READ_RETRY_DELAYS = (0.02, 0.05, 0.1, 0.2) if os.name == "nt" else ()
# Historical budgeted campaigns used this accounting reservation. New requests
# have no application ceiling and never present this estimate as a real bound.
TOKEN_CEILING = NATIVE_TOKEN_CEILING
# DeepSeek can end its final message with the closing tags of its own tool-call
# template (observed on ROMEO: "</｜DSML｜ parameter>", "</｜DSML｜ invoke>",
# "</｜DSML｜ calls>"). They are template residue, not content.
_DSML_CLOSERS = re.compile(
    r"(?:\s*</[｜|]DSML[｜|]\s*(?:parameter|invoke|function_calls|tool_calls|calls)\s*>)+\s*\Z")
# DeepSeek can also abandon a last member: a comma and a lone opening quote just
# before the final brace (ROMEO, job 852120: a complete Mother investigation that
# ended in `decision.","}`). A member without a name holds no content.
_ABANDONED_MEMBER = re.compile(r',\s*"\s*\}\s*\Z')
# Amazon Ergo can abandon a member in the middle of an object: a comma, a lone
# opening quote, then the next real member (ROMEO, job 852275: a complete Mother
# investigation with `caller.","<LF>  "hypotheses": ...`). Only a lone quote
# followed by whitespace and a quoted name with its colon is dropped.
_ABANDONED_KEY = re.compile(r'(,\s*)"(\s+)(?="[^"\\\r\n]{1,200}"\s*:)')
# Ergo can also drop the separator and opening quote of the next member after a
# closed array or object (ROMEO, job 852277: `...\n"}]notes": "This is ...`).
# Only a bare name right after `]` or `}` and followed by `":` gets them back.
_MISSING_SEPARATOR = re.compile(r'([\]}])(\s*)([A-Za-z_][A-Za-z0-9_]{0,63})"(?=\s*:)')
# Amazon Ergo can also close its object once too often (ROMEO, job 852277: a
# complete code proposal ending in `}]}}`). Only closing brackets and braces
# with no opener after a whole document are dropped.
_SURPLUS_CLOSERS = re.compile(r"[\s\]}]+\Z")
# Amazon Ergo can also answer twice: a whole object, a Markdown rule on its own
# line, then a rewritten copy of the same object, left without its closing brace
# and followed by another rule (ROMEO, job 852912_18: a complete Mother
# investigation, then `<LF><LF>---<LF><LF>{"observations": ..., "next_measurements":
# "..."<LF>---`). The copy is dropped only after a lone `---`, `***` or `___`
# line, and only when it holds the same member names, closed or with just its
# final brace missing. The first answer is kept.
_ANSWER_RULE = re.compile(r"[ \t]*\r?\n\s*(?:-{3,}|\*{3,}|_{3,})[ \t]*\r?\n\s*")
_FINAL_RULE = re.compile(r"\s*\r?\n[ \t]*(?:-{3,}|\*{3,}|_{3,})\s*\Z")


def _without_end_residue(text: str) -> list[str]:
    """A dsh-romeo answer without its residue, least changed first; empty when there is none."""
    closers = _DSML_CLOSERS.search(text)
    body = text[:closers.start()] if closers is not None else text
    if not body.strip():
        return []
    bases = [body]
    abandoned = _ABANDONED_MEMBER.search(body)
    if abandoned is not None:
        bases.append(body[:abandoned.start()] + "}")
    repaired = []
    for base in bases:
        keyed = _ABANDONED_KEY.sub(r"\1\2", base)
        repaired += [keyed, _MISSING_SEPARATOR.sub(r'\1,\2"\3"', keyed)]
    candidates = []
    for candidate in [*bases, *repaired]:
        if candidate != text and candidate not in candidates:
            candidates.append(candidate)
    for candidate in [body, *candidates]:
        for whole in (_without_surplus_closers(candidate), _without_repeated_answer(candidate)):
            if whole is not None and whole not in candidates:
                candidates.append(whole)
    return candidates


def _without_surplus_closers(text: str) -> str | None:
    """One whole JSON document followed only by unmatched closers, without them."""
    try:
        value, end = json.JSONDecoder(strict=False).raw_decode(text)
    except json.JSONDecodeError:
        return None
    rest = text[end:]
    if not isinstance(value, dict) or not rest.strip() or _SURPLUS_CLOSERS.fullmatch(rest) is None:
        return None
    return text[:end]


def _without_repeated_answer(text: str) -> str | None:
    """The first of two whole objects with the same member names split by a Markdown rule."""
    decoder = json.JSONDecoder(strict=False)
    try:
        first, end = decoder.raw_decode(text)
    except json.JSONDecodeError:
        return None
    rule = _ANSWER_RULE.match(text, end)
    if not isinstance(first, dict) or rule is None:
        return None
    copy = text[rule.end():]
    final = _FINAL_RULE.search(copy)
    if final is not None:
        copy = copy[:final.start()]
    for closed in (copy, copy + "}"):
        try:
            second, after = decoder.raw_decode(closed)
        except json.JSONDecodeError:
            continue
        if isinstance(second, dict) and set(second) == set(first) and not closed[after:].strip():
            return text[:end]
    return None


def unavailable_usage(request: dict) -> dict:
    observe_only = request.get("token_policy") == OBSERVE_TOKENS
    return {"tokens": None if observe_only else TOKEN_CEILING,
            "token_accounting": "unknown" if observe_only else "upper_bound",
            "exact_tokens": None, "llm_calls": 1}


def settle_response(db, slot: str, request: dict, response: dict,
                    config: dict) -> tuple[dict, bool]:
    """Charge a Mother call's exact usage within the ceiling, else its unavailable usage."""
    usage = response.get("usage") or {}
    tokens = usage.get("tokens")
    exact = (usage.get("token_accounting") == "exact" and type(tokens) is int and tokens >= 0
             and (unlimited_tokens(config) or tokens <= TOKEN_CEILING))
    missing = unavailable_usage(request)
    charged = tokens if exact else missing["tokens"]
    db.settle_tokens(slot, charged, upper_bound=not exact and charged is not None,
                     observed_tokens=usage.get("observed_tokens", 0))
    return usage, exact


def settle_unavailable(db, slot: str, request: dict) -> dict:
    """Charge a Mother call that never answered with its unavailable usage, and return it."""
    missing = unavailable_usage(request)
    db.settle_tokens(slot, missing["tokens"],
                     upper_bound=missing["token_accounting"] == "upper_bound")
    return missing


# DeepSeek can also leave a comma before its final brace, then add one line of
# prose after the object (ROMEO, ablation v5 mission 852306_3: a complete Mother
# investigation ending in `yet.",<LF>}<LF>No shell, compiler, target, protocol
# or source was changed; no official score or correctness decision is claimed.`).
# Only one line without brackets or braces, on its own line after the object, is
# dropped. A comma right before the final brace holds no content.
_CLOSING_REMARK = re.compile(r"\}[ \t]*\r?\n\s*[^\s{}\[\]][^\r\n{}\[\]]*\s*\Z")
_DANGLING_COMMA = re.compile(r",(\s*\}\s*)\Z")


def _without_closing_remark(text: str) -> list[str]:
    """DeepSeek's object without its closing remark line, then without a comma before its final brace."""
    if not text.startswith("{"):
        return []
    remark = _CLOSING_REMARK.search(text)
    body = text if remark is None else text[:remark.start() + 1]
    candidates = [] if remark is None else [body]
    dangling = _DANGLING_COMMA.search(body)
    if dangling is not None:
        candidates.append(body[:dangling.start()] + dangling.group(1))
    return candidates


def bounded_json(path: Path, maximum: int = MAX_RESPONSE_BYTES, *, allow_json_fence: bool = False) -> dict:
    """Read a bounded object; only native model output may opt into one JSON fence."""
    for attempt in range(len(_FILE_READ_RETRY_DELAYS) + 1):
        if path.is_symlink() or not path.is_file():
            raise InfrastructureError("Mailbox entry is not a regular file")
        try:
            with path.open("rb") as stream:
                raw = stream.read(maximum + 1)
            break
        except PermissionError:
            if attempt == len(_FILE_READ_RETRY_DELAYS):
                raise
            time.sleep(_FILE_READ_RETRY_DELAYS[attempt])
    if len(raw) > maximum:
        raise InfrastructureError("Mailbox entry exceeds its size limit")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        if not allow_json_fence:
            raise
        # Keep the complete response and its original bytes as evidence. Accept
        # only a single enclosing JSON block, never extracted fragments. The only
        # prose dropped is one closing remark line after the object.
        text = raw.decode("utf-8").strip()
        # DeepSeek can leave raw newlines inside JSON strings (ROMEO, job 852103:
        # "remarks.<LF><LF>DERIVED COSTS"). strict=False admits control characters
        # inside strings only; the structure stays fully checked.
        try:
            data = json.loads(text, strict=False)
        except json.JSONDecodeError:
            fenced = re.fullmatch(r"```json[ \t]*\r?\n([\s\S]*)\r?\n```", text)
            if fenced is not None:
                data = json.loads(fenced.group(1), strict=False)
            else:
                # Only template residue is repaired: tool-template closers at
                # the end, an abandoned last member or member start, a missing
                # member separator, surplus closers, a repeated answer after a
                # Markdown rule. What remains must still be
                # one whole JSON object, checked against its schema afterwards.
                candidates = _without_end_residue(text)
                # Then a closing remark line and a comma before the final brace.
                candidates += _without_closing_remark(text)
                if not candidates:
                    raise
                for candidate in candidates[:-1]:
                    try:
                        data = json.loads(candidate, strict=False)
                        break
                    except json.JSONDecodeError:
                        continue
                else:
                    data = json.loads(candidates[-1], strict=False)
    if not isinstance(data, dict):
        raise InfrastructureError("Mailbox JSON must be an object")
    return data


def owner_identity(session_id: str, *, model: str, effort: str) -> dict:
    """What the controller and the worker check in OWNER.json; worker-ready.json starts with it."""
    return {"protocol": PROTOCOL, "session_id": session_id, "model": model,
            "reasoning_effort": effort}


def initialize_channel(root: Path, session_id: str, owner: str, *, model=MODEL, effort=EFFORT, generators=None) -> dict:
    selected = {"model": model, "reasoning_effort": effort, "generator_pool": generators or []}
    pool = generator_pool(selected)
    if not re.fullmatch(r"[0-9a-f]{32}", session_id):
        raise InfrastructureError("An explicit random channel session is required")
    root.mkdir(parents=True, exist_ok=False)
    for name in ["requests", "responses", "logs"]:
        (root / name).mkdir()
    marker = {"protocol": PROTOCOL, "session_id": session_id, "owner": owner,
              "model": model, "reasoning_effort": effort}
    if generators:
        marker["generator_pool"] = pool
    atomic_json(root / "OWNER.json", marker)
    return marker


def check_channel(root: Path, session_id: str, *, model=MODEL, effort=EFFORT, generators=None) -> dict:
    if root.is_symlink():
        raise InfrastructureError("Channel root must not be a symlink")
    marker = bounded_json(root / "OWNER.json", 4096)
    if any(marker.get(k) != v
           for k, v in owner_identity(session_id, model=model, effort=effort).items()):
        raise InfrastructureError("Mailbox ownership/model contract changed")
    expected = generator_pool({"model": model, "reasoning_effort": effort, "generator_pool": generators or []})
    if generator_pool(marker) != expected:
        raise InfrastructureError("Mailbox generator pool changed")
    return marker


def make_request(mission: Mission, context: dict, config: dict) -> dict:
    settings = config["codex"]
    selected = mission_identity(config, mission)
    if not unlimited_tokens(config) and config["budget"]["mission_tokens"] < TOKEN_CEILING:
        raise InfrastructureError("Insufficient conservative Codex token reservation")
    if context.get("assembly_selection"):
        rendered = selection_messages(context, config)
    else:
        rendered = proposal_messages(Path(mission.worktree), mission, context, skills=config.get("skills"))
    request = {
        "protocol": PROTOCOL, "kind": "source-proposal", "nonce": uuid.uuid4().hex,
        "session_id": settings["session_id"], **selected,
        "mission_id": mission.id, "integration_source_ids": mission.sources,
        "expires_at": generation_deadline(context, config["budget"]["generation_seconds"]),
        "token_ceiling": None if unlimited_tokens(config) else TOKEN_CEILING, **rendered,
    }
    if mission.generator:
        request.update(budget_phase="search", generator_selection={
            "identity": selected, "role": mission.role, "action": mission.search_action})
    if unlimited_tokens(config):
        request["token_policy"] = OBSERVE_TOKENS
    if adaptive(config):
        request["archive_request_after_response"] = True
    if context.get("deadline_policy") == FINISH_STARTED:
        request.update(deadline_policy=FINISH_STARTED, budget_phase=context.get("budget_phase", "search"))
    if persistent_mother(config) and mission.role == "G":
        if not context.get("mother_assembly") or mission.budget_phase != "postprocess":
            raise InfrastructureError("G must be assembled by the original Mother after research closes")
        request["conversation"] = next_turn(context["mother_conversation"])
        request["meta_role"] = "mother-final-assembly"
        if not context.get("assembly_selection"):
            request["messages"][0]["content"] += (
                " You are the SAME Mother continuing your original conversation after your N research trees. "
                "Research is permanently closed. Assemble the code yourself from their returned source "
                "programs and measurements. Do not create, launch, restart, replace or request any research "
                "tree or other model. Return the source proposal schema for G, never a decomposition or "
                "guidance-only response. The controller measures your proposal and independently confirms final G."
            )
        if context.get("assembly_selection"):
            request["meta_role"] = "mother-memory-selection"
        if context.get("integration_pair"):
            request["messages"][0]["content"] += (
                " This is one step of a pairwise reduction. Assemble only the supplied input programs. "
                "The controller measures each intermediate result and preserves the better input "
                "when that result regresses. Continue in this same conversation; its history is "
                "managed by the native Codex CLI, including automatic compaction. "
                "Do not attempt to compact, restart or replace your conversation yourself."
            )
        if context.get("integration_graft"):
            request["messages"][0]["content"] += (
                " This is one step of a greedy improvement of the fastest correct measured program. "
                "Your current source is exactly integration_graft.base; the supplied sources hold its "
                "complete files and those of integration_graft.candidate. Make a targeted change of "
                "this base that integrates only that one candidate program or idea, adapting its "
                "transformations, and keep the rest of the base unless the integration requires a "
                "change. Without a candidate, make one targeted improvement of the base itself. "
                "The controller measures the result as a new program and keeps it as the next base "
                "only when it is correct and a fresh interleaved measurement against this base bounds "
                "its gain as integration_graft.acceptance states; otherwise the base stays unchanged. "
                "Prefer one change whose gain can exceed measurement noise. Continue in this same conversation; its history "
                "is managed by the native Codex CLI, including automatic compaction. "
                "Do not attempt to compact, restart or replace your conversation yourself."
            )
    return request


def publish_request(channel: Path, request: dict) -> str:
    require_identity(request)
    nonce = request["nonce"]
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise InfrastructureError("Invalid request nonce")
    raw = json_bytes(request)
    if len(raw) > MAX_REQUEST_BYTES:
        raise InfrastructureError("Source context exceeds the mailbox limit")
    path = channel / "requests" / f"{nonce}.request.json"
    if path.exists():
        raise InfrastructureError("Refusing to reuse a request nonce")
    # Same-filesystem rename makes the completed request visible at once.
    temporary = path.with_suffix(".writing")
    temporary.write_bytes(raw)
    temporary.replace(path)
    return sha256(raw)


def response_envelope(request: dict, request_sha256: str, **values) -> dict:
    return {"protocol": PROTOCOL, "nonce": request["nonce"],
            "session_id": request["session_id"], "request_sha256": request_sha256,
            "model": request["model"], "reasoning_effort": request["reasoning_effort"], **values}


def publish_response(channel: Path, response: dict) -> None:
    """Local transport implementation used by tests and the transport smoke only."""
    nonce = response["nonce"]
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise InfrastructureError("Invalid response nonce")
    raw = json_bytes(response)
    (channel / "responses" / f"{nonce}.response.json").write_bytes(raw)
    atomic_json(channel / "responses" / f"{nonce}.ready.json",
                {"sha256": sha256(raw), "bytes": len(raw)})


def wait_response(channel: Path, request: dict, request_sha256: str, poll_seconds=0.25) -> dict:
    nonce = request["nonce"]
    ready_path = channel / "responses" / f"{nonce}.ready.json"
    last_heartbeat, last_alive = None, time.monotonic()
    while not expired(request["expires_at"]):
        if ready_path.exists():
            ready = bounded_json(ready_path, 4096)
            path = channel / "responses" / f"{nonce}.response.json"
            response = bounded_json(path)
            raw = path.read_bytes()
            if ready.get("sha256") != sha256(raw) or ready.get("bytes") != len(raw):
                raise InfrastructureError("Response transfer is incomplete or changed")
            expected = response_envelope(request, request_sha256)
            if any(response.get(k) != v for k, v in expected.items()):
                raise InfrastructureError("Stale, replayed or mismatched mailbox response")
            if request.get("archive_request_after_response"):
                # Keep the active inbox below the remote listing limit on long
                # campaigns. Preserve every original request, rather than delete it.
                original = channel / "requests" / f"{nonce}.request.json"
                archived = channel / "archive" / "requests" / original.name
                if original.exists():
                    if sha256(original.read_bytes()) != request_sha256:
                        raise InfrastructureError("The delivered request changed before archival")
                    archived.parent.mkdir(parents=True, exist_ok=True)
                    if archived.exists() and sha256(archived.read_bytes()) != request_sha256:
                        raise InfrastructureError("An archived request has a different identity")
                    original.replace(archived)
            return response
        if request["expires_at"] is None:
            heartbeat_path = channel / "worker-heartbeat.json"
            if heartbeat_path.exists():
                heartbeat = bounded_json(heartbeat_path, 4096)
                if heartbeat.get("session_id") != request["session_id"]:
                    raise InfrastructureError("The worker heartbeat belongs to another session or model")
                require_request_identity(request, heartbeat)
                stamp = sha256(heartbeat_path.read_bytes())
                if stamp != last_heartbeat:
                    last_heartbeat, last_alive = stamp, time.monotonic()
            if time.monotonic() - last_alive >= HEARTBEAT_GRACE_SECONDS:
                raise InfrastructureError("The local model worker stopped sending heartbeats")
        time.sleep(max(0, time_left(request["expires_at"], poll_seconds)))
    raise InfrastructureError("Local Codex worker did not finish before the mission deadline")


def _final_synthesis(mission: Mission, request_sha: str, receipt: dict, usage: dict) -> dict:
    """The Mother's final assembly turn, charged to the G mission that carried it."""
    return {"status": "complete", "phase": "assembly", "final_synthesis": True,
            "budget_phase": "postprocess", "request_sha256": request_sha,
            "conversation": receipt, "model_calls": usage.get("llm_calls", 1),
            "usage_charged_to_g_mission": mission.id}


class CodexMailboxBackend:
    supports_harness_research = True

    def generate(self, mission: Mission, context: dict, config: dict, root: Path) -> Generated:
        if persistent_mother(config):
            db = Registry(root / "registry.sqlite3")
            try:
                if mission.role == "G":
                    if (db.get(f"search_closed:{mission.epoch}") is None
                            or db.get(f"mother_assembly_started:{mission.epoch}") is None):
                        raise InfrastructureError("Research must be permanently closed before Mother assembly")
                    # Harness repairs resume the next turn, not the stale turn in a copied context.
                    context = {**context, "mother_conversation": db.get(f"mother_conversation:{mission.epoch}")}
                elif db.get(f"mother_assembly_started:{mission.epoch}") is not None:
                    raise InfrastructureError("Mother cannot relaunch research after assembly starts")
            finally:
                db.close()
        if mission.role == "G" and not context.get("sources") and not context.get("assembly_selection"):
            return Generated(error=NO_INTEGRATION_SOURCES)
        if expired(generation_deadline(context)):
            return deadline_not_started()
        settings = config["codex"]
        channel = Path(settings["mailbox_dir"])
        check_channel(channel, settings["session_id"], model=settings["model"], effort=settings["reasoning_effort"],
                      generators=settings.get("generator_pool"))
        request = make_request(mission, context, config)
        refinement = context.get("post_integration_refinement")
        diagnostics_contract.authorize(root, request, config=config, refinement=bool(refinement),
                                       source_ids=refinement["source_ids"] if refinement else None)
        selected = mission_identity(config, mission)
        logs = root / "logs" / mission.id
        atomic_json(logs / "codex-request.json", request)
        request_sha = publish_request(channel, request)
        try:
            response = wait_response(channel, request, request_sha)
        except (OSError, ValueError, InfrastructureError) as exc:
            # The worker may have sent a request before the connection failed.
            # Never replay it or invent an exact token count.
            missing = unavailable_usage(request)
            return Generated(missing["tokens"], {
                "backend": "codex-mailbox", "llm_calls": 1, **selected, "request_sha256": request_sha,
                **missing,
            }, str(exc), infrastructure_error=True,
                tokens_upper_bound=missing["token_accounting"] == "upper_bound")
        atomic_json(logs / "codex-response.json", response)
        usage = response.get("usage") or {}
        tokens = usage.get("tokens")
        if unlimited_tokens(config) and usage.get("token_accounting") != "exact":
            tokens = None
        if type(tokens) is not int or tokens < 0:
            if not unlimited_tokens(config):
                return Generated(TOKEN_CEILING, {"backend": "codex-mailbox", "llm_calls": 1},
                                 "Missing or excessive Codex usage", infrastructure_error=True,
                                 tokens_upper_bound=True)
            tokens = None
            usage = {**usage, "tokens": None, "token_accounting": "unknown"}
        generated = Generated(tokens, {"backend": "codex-mailbox", **usage,
                              **selected,
                              "request_sha256": request_sha}, response.get("error"),
                              response.get("infrastructure_error", False),
                              not unlimited_tokens(config) and usage.get("token_accounting") == "upper_bound")
        if not unlimited_tokens(config) and tokens > TOKEN_CEILING:
            generated.error = "Observed usage exceeded the reserved token ceiling"
            generated.infrastructure_error = True
        rejected_assembly = (
            generated.error and not generated.infrastructure_error
            and request.get("meta_role") in ASSEMBLY_META_ROLES
            and request.get("conversation", {}).get("phase") == "assembly"
            and response.get("data") is None
            and response.get("rejection") == {"reason": "invalid_structured_output"}
            and response.get("recovery") == {"reason": "invalid_structured_output",
                                             "continuation": "same_native_thread"}
        )
        if generated.error and not rejected_assembly:
            return generated
        if request.get("conversation") is not None:
            try:
                receipt = verify_receipt(request, request_sha, response)
                db = Registry(root / "registry.sqlite3")
                try:
                    db.set(f"mother_conversation:{mission.epoch}", receipt)
                    # Selection and memory reads advance the same conversation but are not code.
                    if not generated.error and not context.get("memory", {}).get("enabled"):
                        db.set(f"mother_plan:final_synthesis:{mission.epoch}",
                               _final_synthesis(mission, request_sha, receipt, usage))
                finally:
                    db.close()
                generated.usage["conversation"] = receipt
                generated.usage["mother_assembly"] = True
                if rejected_assembly:
                    generated.usage["rejected_assembly_continuation"] = response["recovery"]
            except InfrastructureError as exc:
                generated.error, generated.infrastructure_error = str(exc), True
                return generated
        if generated.error:
            # Preserve the completed native chain, never accept the rejected files.
            # An already-admitted harness repair uses a fresh nonce and next turn.
            return generated
        try:
            data = response["data"]
            if context.get("assembly_selection"):
                generated.usage["assembly_decision"] = data
                atomic_json(logs / "agent-selection.json", data)
                return generated
            if not apply_proposal(data, mission, context, generated.usage, logs):
                return generated
            if request.get("conversation") and context.get("memory", {}).get("enabled"):
                db = Registry(root / "registry.sqlite3")
                try:
                    db.set(f"mother_plan:final_synthesis:{mission.epoch}",
                           _final_synthesis(mission, request_sha,
                                            generated.usage["conversation"], usage))
                finally:
                    db.close()
        except (CandidateRejected, ValueError, KeyError, TypeError) as exc:
            generated.error = f"Invalid Codex source proposal: {exc}"
        return generated
