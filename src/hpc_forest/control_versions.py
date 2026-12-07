"""Freeze decision/data contracts so an engine upgrade cannot silently alter a run."""
from .active_settings import VERSION as ACTIVE_VERSION
from .active_settings import enabled
from .compatibility import require_current
from .core import InfrastructureError
from .diagnostics_contract import VERSION as DIAGNOSTICS_VERSION
from .diagnostics_contract import settings as diagnostic_settings
from .evolution_archive import VERSION as EVOLUTION_VERSION
from .evolution_archive import settings as evolution_settings
from .forest import BEST_GRAFT, best_graft_mother


def contracts(config):
    return {**({"active": ACTIVE_VERSION} if enabled(config) else {}),
            **({"diagnostics": DIAGNOSTICS_VERSION} if diagnostic_settings(config)["enabled"] else {}),
            **({"evolution": EVOLUTION_VERSION} if evolution_settings(config)["enabled"] else {}),
            **({"integration": BEST_GRAFT} if best_graft_mother(config) else {})}


def verify(db, config):
    require_current(config)
    expected = contracts(config)
    recorded = db.get("control_contracts", {})
    if any(recorded.get(k) != v for k, v in expected.items()):
        raise InfrastructureError("Forest control/data contract changed; start a new campaign with fresh memory. "
                                  "Existing results remain readable with their recorded evidence.")
