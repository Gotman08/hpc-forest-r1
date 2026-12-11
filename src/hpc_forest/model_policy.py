"""A frozen control identity and an explicitly authorized pool of generators."""
from .core import InfrastructureError

MODEL = "gpt-6-luna"
EFFORT = "max"
DSH_MODEL = "dsh-deepseek-v4.1-flash-1017-1m"
KIMI_MODEL = "dsh-kimi-k3.1-pro-1m"
ERGO_MODEL = "dsh-ergo-1m"
# Served model names of the dsh-romeo fiches, with the efforts its launcher
# sends (dsh-romeo, 2026-12-03): off/none, low, high, max for every model.
# Amazon Ergo always reasons; it accepts low to max and the effort changes
# nothing, so "none" is not offered for it.
DSH_MODELS = {
    DSH_MODEL: ("none", "low", "high", "max"),
    KIMI_MODEL: ("none", "low", "high", "max"),
    ERGO_MODEL: ("low", "high", "max"),
}
MODELS = {
    "gpt-6-luna": "GPT-6 Luna", "gpt-6.1-sol": "GPT-6.1 Sol", "gpt-6-astra": "GPT-6 Astra",
    "gpt-6.1-terra": "GPT-6.1 Terra", "gpt-6-sol": "GPT-6 Sol",
    "gpt-5.6-sol": "GPT-5.6 Sol", "gpt-5.6-terra": "GPT-5.6 Terra", "gpt-5.6-luna": "GPT-5.6 Luna",
    "gpt-daybreak-blue-latest": "GPT Daybreak Blue",
    DSH_MODEL: "DeepSeek V4.1 Flash 1017 · dsh-romeo",
    KIMI_MODEL: "Kimi K3.1 Pro · dsh-romeo",
    ERGO_MODEL: "Amazon Ergo · dsh-romeo",
}
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def is_dsh(model) -> bool:
    """A model served on ROMEO through the dsh-romeo gateway, not by OpenAI."""
    return isinstance(model, str) and model in DSH_MODELS


def efforts(model: str) -> tuple[str, ...]:
    # Codex catalogue and dsh-romeo launcher checked on 2026-10-29.
    if is_dsh(model):
        return DSH_MODELS[model]
    if model not in MODELS:
        return ()
    return EFFORTS + (() if model in {"gpt-6-luna", "gpt-5.6-luna"} else ("ultra",))


def provider(model: str) -> str:
    return "dsh-romeo" if is_dsh(model) else "openai"


def catalog() -> list[dict]:
    return [{"id": key, "label": label, "efforts": list(efforts(key)),
             "provider": provider(key), "default_effort": EFFORT} for key, label in MODELS.items()]


def require_identity(value: dict) -> None:
    if (not isinstance(value, dict) or not isinstance(value.get("model"), str) or value.get("model") not in MODELS
            or value.get("reasoning_effort") not in efforts(value.get("model"))):
        raise InfrastructureError("Unsupported Forest model or reasoning effort; start a new campaign")


def identity(value: dict) -> dict:
    require_identity(value)
    return {k: value[k] for k in ("model", "reasoning_effort")}


def generator_pool(settings: dict) -> list[dict]:
    """The research generators. Empty/absent means exactly the control model.

    The control model (`model`, `reasoning_effort`) always runs Mother, her
    critique, the analysts and the final assembly. A non-empty pool names the
    models of the research trees. It may leave the control model out: Mother
    on a strong model, trees on a lighter one. A pool of the control model
    alone is the default, so it is refused rather than silently kept.
    """
    primary = identity(settings)
    pool = settings.get("generator_pool", [])
    if not isinstance(pool, list) or len(pool) > len(MODELS):
        raise InfrastructureError(f"generator_pool must be empty or contain one to {len(MODELS)} model identities")
    if any(not isinstance(p, dict) or set(p) != {"model", "reasoning_effort"} for p in pool):
        raise InfrastructureError("Invalid generator_pool identity")
    selected = [identity(p) for p in pool] if pool else [primary]
    if len({p["model"] for p in selected}) != len(selected):
        raise InfrastructureError("generator_pool must name distinct models")
    if pool and selected == [primary]:
        raise InfrastructureError("A generator_pool of the control model alone is the default; leave it empty")
    # Stable action order is part of the checkpoint contract.
    return sorted(selected, key=lambda p: p["model"])


def models_in_use(settings: dict) -> list[dict]:
    """Every identity a mission may call: the control model first, then the other generators."""
    primary = identity(settings)
    return [primary] + [p for p in generator_pool(settings) if p != primary]


def mission_identity(config: dict, mission) -> dict:
    settings = config["codex"]
    primary = identity(settings)
    selected = identity(mission.generator) if mission.generator else primary
    if mission.generator and selected not in generator_pool(settings):
        raise InfrastructureError("The mission selected a generator outside the frozen pool")
    if (mission.role == "G" or mission.budget_phase != "search"
            or mission.kind != "research") and selected != primary:
        raise InfrastructureError("Control and integration must retain the primary model")
    return selected


def require_request_identity(request: dict, settings: dict) -> None:
    """A pool permits research proposals only; persistent control keeps one model."""
    selected, primary = identity(request), identity(settings)
    generators = generator_pool(settings)
    selection = request.get("generator_selection")
    if selected == primary and selection is None:
        return
    if selected not in generators:
        raise InfrastructureError("Request model is outside the authorized generator pool")
    if (not isinstance(selection, dict) or selection.get("identity") != selected
            or not isinstance(selection.get("role"), str) or selection["role"] == "G"
            or selection.get("action") != selection["role"] + "|" + selected["model"] + "|" + selected["reasoning_effort"]
            or request.get("kind") != "source-proposal" or request.get("budget_phase") != "search"
            or any(key in request for key in ("conversation", "meta_role", "active_control", "observer"))):
        raise InfrastructureError("Mixed models are authorized only for isolated research proposals")
