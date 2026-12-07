"""Fresh timing series interleaved with the epoch reference (protocol 2).

Search: three screening samples decide whether a candidate is promising, that is
whether its median claims at least ``minimum_gain`` over the epoch reference. A
promising candidate then receives ``protocol.search_remeasure`` fresh samples, each
alternated with a sample of the unchanged reference, and its tree reward comes
from these fresh samples only. The screening samples chose it: scoring it on them
would carry that selection, the winner's curse, into AB-MCTS, which models no
measurement noise. The interleaved reference also removes the drift of the node
since the reference was first timed.

Confirmation: ``protocol.holdout_benchmarks`` are workloads that no search sample
used. The final fresh series times them too, interleaved, and a significant
slowdown on one of them refuses the promotion. ``protocol.tuned_reference_build``
builds the unchanged reference with stronger compiler options; the final series
then reports the winner's gain against it too, without changing the promotion.
"""
from __future__ import annotations

import random
import statistics
from contextlib import contextmanager
from pathlib import Path

from .core import InfrastructureError, Outcome
from .support.budgets import expired
from .support.gains import gain, gain_lower_bound, gain_upper_bound
from .support.protocol import v2

# Upper bounds of the protocol settings, checked by config_schema.
MAX_SEARCH_REMEASURE = 20
MAX_HOLDOUT_BENCHMARKS = 4
FOLDER = "search-remeasure"


def search_pairs(config: dict) -> int:
    """Fresh pairs for a promising candidate; a frozen protocol without the key has none."""
    return int((config.get("protocol") or {}).get("search_remeasure", 0)) if v2(config) else 0


def holdout_workloads(config: dict) -> list[list[str]]:
    return list((config.get("protocol") or {}).get("holdout_benchmarks") or []) if v2(config) else []


def tuned_build(config: dict) -> list[str] | None:
    return (config.get("protocol") or {}).get("tuned_reference_build") if v2(config) else None


def settle_gains(record: dict, reference: list[float], candidate: list[float], *, seed: int) -> dict:
    """Median gain with its one-sided 95 % bounds, from samples of both programs."""
    record.update(gain=gain(reference, candidate),
                  lower_bound=gain_lower_bound(reference, candidate, seed=seed),
                  upper_bound=gain_upper_bound(reference, candidate, seed=seed))
    return record


class FreshSeries:
    """Evaluator mixin: it uses _prepare, _sample, _run, config, protocol and deadline."""

    # Set only while a holdout series runs (benchmark) or a tuned reference builds (build).
    workload = None
    build_variant = None

    def promising(self, outcome: Outcome, baseline: float | None) -> bool:
        return (search_pairs(self.config) > 0 and baseline is not None
                and outcome.correct is True and bool(outcome.times)
                and 1 - statistics.median(outcome.times) / baseline >= self.config["minimum_gain"])

    def command(self, name: str) -> list[str]:
        """The command of a protocol step; a holdout or tuned-reference series replaces one."""
        if name == "benchmark" and self.workload is not None:
            return self.workload
        if name == "build" and self.build_variant is not None:
            return self.build_variant
        return self.protocol[name]

    @contextmanager
    def holdout(self, command: list[str]):
        self.workload = command
        try:
            yield
        finally:
            self.workload = None

    def _warm(self, item, label: str) -> str | None:
        """Warm a program up before a series; return its failure state, if any."""
        outcome, variables, logs = item
        for index in range(self.protocol["warmups"]):
            result = self._run("benchmark", variables, logs / f"{label}-warmup-{index}.log")
            outcome.logs.append(result.log)
            if getattr(result, "budget_shortened", False):
                return "cancelled_budget"
            if result.returncode or result.timed_out:
                return "runtime_failed"
        return None

    def _search_reference(self, epoch: int, reference: dict) -> dict | None:
        """The epoch reference, built and checked once per evaluator and epoch."""
        cache = self.__dict__.setdefault("search_references", {})
        entry = cache.get(epoch)
        if entry is not None and entry["commit"] == reference["commit"]:
            return entry
        item = self._prepare(reference["experiment"], epoch, Path(reference["worktree"]),
                             reference["commit"], "search", folder=FOLDER)
        if item[0].status == "cancelled_budget":
            return None
        if item[0].correct is not True:
            raise InfrastructureError("The reference failed its search remeasurement check")
        cache[epoch] = entry = {"commit": reference["commit"], "item": item, "samples": 0, "warm": True}
        return entry

    def search_remeasure(self, item, experiment: str, epoch: int, baseline: float,
                         reference: dict) -> float:
        """Replace the screening samples of a promising candidate by a fresh series.

        Returns the t0 of its score: the median of the interleaved reference samples,
        or the epoch baseline when no fresh series completed. A failed fresh sample is
        the candidate's fault (score 0); a failed reference sample is infrastructure.
        """
        outcome, variables, logs = item
        record = {"pairs": search_pairs(self.config), "screening_times": list(outcome.times),
                  "screening_gain": 1 - statistics.median(outcome.times) / baseline,
                  "baseline_seconds": baseline, "status": "interrupted_by_deadline"}
        outcome.search_remeasure = record
        if expired(self.deadline):
            return baseline
        entry = self._search_reference(epoch, reference)
        if entry is None:
            return baseline
        cache, ref_item = self.search_references, entry["item"]
        ref = ref_item[0]
        if not entry.pop("warm", False):
            state = self._warm(ref_item, f"series-{entry['samples']}")
            if state == "cancelled_budget":
                return baseline
            if state:
                cache.pop(epoch, None)
                raise InfrastructureError("The reference failed its search remeasurement warmup")
        fresh = Outcome(outcome.status, commit=outcome.commit, tree_hash=outcome.tree_hash,
                        binary_sha256=outcome.binary_sha256, correct=True)
        start, first = len(ref.times), self.protocol["repetitions"]
        rng = random.Random(f"search-remeasure:{self.config['seed']}:{epoch}:{experiment}")
        try:
            for pair in range(record["pairs"]):
                order = ["candidate", "reference"]
                rng.shuffle(order)
                for side in order:
                    if side == "candidate":
                        self._sample((fresh, variables, logs), first + pair)
                    else:
                        self._sample(ref_item, entry["samples"])
                        entry["samples"] += 1
                    if "cancelled_budget" in (fresh.status, ref.status):
                        if ref.status == "cancelled_budget":
                            cache.pop(epoch, None)
                        return baseline
                    if ref.correct is not True:
                        cache.pop(epoch, None)
                        raise InfrastructureError("The reference failed a search remeasurement sample")
                    if fresh.correct is not True:
                        # The candidate's own program failed a timed run: score 0.
                        outcome.status, outcome.correct, outcome.score = fresh.status, False, 0.0
                        outcome.reason = fresh.reason or "A fresh search sample failed"
                        outcome.output_verification = fresh.output_verification
                        outcome.times.clear()
                        variables.pop("_outputs", None)
                        variables.pop("_rusage_samples", None)
                        record["status"] = "candidate_fault"
                        return baseline
        finally:
            # Outputs of the reference are not kept between series.
            ref_item[1].pop("_outputs", None)
            ref_item[1].pop("_rusage_samples", None)
        reference_times = ref.times[start:]
        ref.times.clear()
        outcome.times[:] = fresh.times
        center = statistics.median(reference_times)
        record.update(status="completed", times=list(fresh.times), reference_times=reference_times,
                      reference_drift=center / baseline - 1)
        settle_gains(record, reference_times, fresh.times, seed=self.config["seed"] + epoch)
        record["established"] = record["lower_bound"] >= self.config["minimum_gain"]
        return center

    def holdout_series(self, items: dict, reference_id: str, winner_id: str, epoch: int) -> list[dict]:
        """Time each holdout workload, interleaved, after the final fresh series.

        Outputs are compared with the reference's output of the same workload: the
        contracted verifier knows only the measured workload. A workload cut by the
        deadline is recorded as such and decides nothing.
        """
        results = []
        rng = random.Random(f"holdout:{self.config['seed']}:{epoch}")
        for number, command in enumerate(holdout_workloads(self.config)):
            series = {key: (Outcome("pending", commit=items[key][0].commit,
                                    binary_sha256=items[key][0].binary_sha256, correct=True),
                            {**items[key][1], "_outputs": [], "_rusage_samples": []}, items[key][2])
                      for key in (reference_id, winner_id)}
            with self.holdout(command):
                for key, (outcome, *_rest) in series.items():
                    state = self._warm(series[key], f"holdout-{number}")
                    if state:
                        outcome.status, outcome.correct = state, None if state == "cancelled_budget" else False
                for repeat in range(self.protocol["confirmation_repetitions"]):
                    order = list(series)
                    rng.shuffle(order)
                    for key in order:
                        if series[reference_id][0].correct is True and series[key][0].correct is True:
                            self._sample(series[key], f"holdout-{number}-{repeat}")
            base, best = series[reference_id][0], series[winner_id][0]
            result = {"workload": list(command), "reference_times": list(base.times)}
            results.append(result)
            if base.status == "cancelled_budget" or best.status == "cancelled_budget":
                result.update(status="cancelled_budget", winner_times=[])
                continue
            if base.correct is not True or not base.times:
                raise InfrastructureError("The reference failed a holdout workload")
            expected = self._reference_output(series[reference_id])
            if best.correct is True and expected is not None and not all(
                    self._same_output(expected, output) for output in series[winner_id][1]["_outputs"]):
                best.correct, best.status = False, "incorrect"
                best.reason = "A holdout run produced an output different from the reference"
            result["output_verification"] = ("reference_unstable" if expected is None
                                             else "verified" if best.correct is True else "mismatch")
            if best.correct is not True or not best.times:
                result.update(status=best.status, winner_times=[], reason=best.reason)
                continue
            result.update(status="measured", winner_times=list(best.times))
            settle_gains(result, result["reference_times"], result["winner_times"],
                         seed=self.config["seed"] + epoch + 2 + number)
        return results


    def tuned_series(self, items: dict, reference: dict, winner_id: str, epoch: int) -> dict:
        """Build the reference with tuned options and time it with the reference and winner.

        Report only: the promotion still compares the winner with the contracted reference.
        """
        command = tuned_build(self.config)
        result = {"build": list(command)}
        self.build_variant = command
        try:
            tuned = self._prepare(reference["id"], epoch, Path(reference["worktree"]), reference["commit"],
                                  "confirmation", folder="tuned-reference")
        finally:
            self.build_variant = None
        if tuned[0].correct is not True:
            result.update(status=tuned[0].status, reason=tuned[0].reason)
            return result
        series = {"tuned": tuned}
        for key, source in (("reference", reference["id"]), ("winner", winner_id)):
            series[key] = (Outcome("pending", commit=items[source][0].commit,
                                   binary_sha256=items[source][0].binary_sha256, correct=True),
                           {**items[source][1], "_outputs": [], "_rusage_samples": []}, items[source][2])
        rng = random.Random(f"tuned:{self.config['seed']}:{epoch}")
        for repeat in range(self.protocol["confirmation_repetitions"]):
            order = list(series)
            rng.shuffle(order)
            for key in order:
                if all(entry[0].correct is True for entry in series.values()):
                    self._sample(series[key], repeat if key == "tuned" else f"tuned-{repeat}")
        if any(entry[0].status == "cancelled_budget" for entry in series.values()):
            result["status"] = "cancelled_budget"
            return result
        if series["reference"][0].correct is not True:
            raise InfrastructureError("The reference failed its tuned-reference series")
        if series["tuned"][0].correct is not True or series["winner"][0].correct is not True:
            failed = "tuned" if series["tuned"][0].correct is not True else "winner"
            result.update(status=failed + "_" + series[failed][0].status, reason=series[failed][0].reason)
            return result
        expected = self._reference_output(series["reference"])
        same = expected is not None and all(self._same_output(expected, output)
                                            for output in series["tuned"][1]["_outputs"])
        times = {key: list(entry[0].times) for key, entry in series.items()}
        result.update(status="measured", reference_times=times["reference"], tuned_times=times["tuned"],
                      winner_times=times["winner"], tuned_gain=gain(times["reference"], times["tuned"]),
                      output_verification="reference_unstable" if expected is None else
                      "verified" if same else "mismatch")
        settle_gains(result, times["tuned"], times["winner"], seed=self.config["seed"] + epoch + 9)
        return result


def holdout_verdict(record: dict) -> tuple[bool, bool]:
    """(a winner failed a workload, the winner is significantly slower on one)."""
    holdouts = record.get("holdouts") or []
    failed = any(h["status"] not in {"measured", "cancelled_budget"} for h in holdouts)
    slower = any(h["status"] == "measured" and h["upper_bound"] < 0 for h in holdouts)
    return failed, slower
