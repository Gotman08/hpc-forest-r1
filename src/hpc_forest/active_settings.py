"""Active Forest mode identity and settings; a leaf, unlike the prompt contracts."""
from __future__ import annotations

VERSION = "hpc-forest-active-v7-lineage-refinement"
MODES = ("off", "local", "steering", "sharing", "full")
DEFAULT = {"mode": "off", "analysis_every": 3, "analysis_calls": 3,
           "steering_calls": 3, "control_workers": 1, "mother_every_reports": 2, "surprise_gain": 0.25,
           "code_analysis": True, "closure_guards": True, "progress_trials": 2,
           "progress_gain": 0.02, "progress_budget_fraction": 0.15}


def settings(config):
    return {**DEFAULT, **config.get("forest", {}).get("active", {})}


def enabled(config, level="local"):
    return MODES.index(settings(config)["mode"]) >= MODES.index(level)
