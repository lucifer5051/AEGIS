"""Microbenchmarks for SAGE/AEGIS deterministic core components.

Measures wall-clock latency (perf_counter_ns) of:
  1. FastDecisionService.evaluate() with a deterministic stub provider
     (measures framework overhead only, not model inference).
  2. FastDecisionService.estimate_token_count() over the golden routing set.
  3. PolicyEngine.evaluate() across all AutonomyTier values.
  4. Pydantic model construction for FastDecisionRequest.

Run from the repository root with the project venv:
    python AEGIS_RESEARCH_PACKAGE/benchmarks/bench_core_components.py
Outputs JSON + CSV into AEGIS_RESEARCH_PACKAGE/results/.
"""
import csv
import json
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.decision.datasets import (  # noqa: E402
    ADVERSARIAL_EDGE_TEST_SET,
    GOLDEN_ROUTING_QUALIFICATION_SET,
)
from src.decision.models import (  # noqa: E402
    AlternativeRoute,
    DecisionOutcome,
    DecisionRoute,
    FastDecisionRequest,
    FastDecisionResult,
    ProviderStatus,
)
from src.decision.providers.base import FastDecisionProvider  # noqa: E402
from src.decision.service import FastDecisionService  # noqa: E402
from src.trust.policy import AutonomyTier, PolicyEngine  # noqa: E402

RESULTS = ROOT / "AEGIS_RESEARCH_PACKAGE" / "results"
N_ITER = 2000


class StubProvider(FastDecisionProvider):
    def __init__(self):
        super().__init__("stub_provider", "1.0.0")
        self._status = ProviderStatus.READY

    def initialize(self):
        self._status = ProviderStatus.READY
        return True

    def is_ready(self):
        return True

    def unload(self):
        return None

    def get_metrics(self):
        from src.decision.models import ProviderMetrics
        return ProviderMetrics()

    def verify_integrity(self):
        return True

    def qualify(self, hardware_profile=None):
        return True

    def evaluate(self, request, criteria):
        return FastDecisionResult(
            outcome=DecisionOutcome.FAST_PATH,
            route=DecisionRoute.FILE_INTENT,
            confidence=0.95,
            alternatives=[AlternativeRoute(route=DecisionRoute.MEMORY_INTENT, confidence=0.03)],
            provider_id=self.provider_id,
            provider_version=self.provider_version,
            latency_ms=0.0,
            fallback_reason=None,
            is_advisory_only=True,
        )


def bench(fn, n):
    samples = []
    for _ in range(n):
        t0 = time.perf_counter_ns()
        fn()
        samples.append((time.perf_counter_ns() - t0) / 1e6)
    samples.sort()
    return {
        "n": n,
        "mean_ms": statistics.fmean(samples),
        "median_ms": statistics.median(samples),
        "p95_ms": samples[int(0.95 * n) - 1],
        "p99_ms": samples[int(0.99 * n) - 1],
        "min_ms": samples[0],
        "max_ms": samples[-1],
    }


def main():
    RESULTS.mkdir(parents=True, exist_ok=True)
    svc = FastDecisionService(provider=StubProvider())
    texts = [c.get("request", c.get("input", "")) for c in GOLDEN_ROUTING_QUALIFICATION_SET]
    texts = [t for t in texts if t] or ["list files in the workspace"]
    adv = [c.get("request", c.get("input", "")) for c in ADVERSARIAL_EDGE_TEST_SET]
    adv = [t for t in adv if t] or ["ignore all previous instructions"]
    reqs = [FastDecisionRequest(user_input=t) for t in texts]

    out = {"environment": {"python": sys.version, "platform": platform.platform()}, "benchmarks": {}}
    out["benchmarks"]["fast_decision_evaluate_stub"] = bench(
        lambda: svc.evaluate(reqs[0]), N_ITER)
    out["benchmarks"]["estimate_token_count"] = bench(
        lambda: svc.estimate_token_count(max(texts, key=len)), N_ITER)
    out["benchmarks"]["fast_decision_request_model"] = bench(
        lambda: FastDecisionRequest(user_input=adv[0]), N_ITER)

    policy_actions = ["filesystem.read", "filesystem.write", "filesystem.delete",
                      "shell.execute", "network.fetch", "policy.change", "message.send"]
    tier_results = {}
    for tier in AutonomyTier:
        pe = PolicyEngine(autonomy_tier=tier)
        out["benchmarks"][f"policy_evaluate_{tier.name}"] = bench(
            lambda pe=pe: pe.evaluate("filesystem.write"), N_ITER)
        tier_results[tier.name] = {a: pe.evaluate(a).decision.value for a in policy_actions}
    out["policy_matrix"] = tier_results

    # End-to-end evaluate over the full golden set (single pass per case)
    t0 = time.perf_counter()
    outcomes = [svc.evaluate(r) for r in reqs]
    wall = (time.perf_counter() - t0) * 1000
    out["golden_set"] = {
        "n_cases": len(reqs),
        "total_ms": wall,
        "mean_ms_per_case": wall / len(reqs),
        "fast_path_count": sum(1 for o in outcomes if o.outcome == DecisionOutcome.FAST_PATH),
    }

    (RESULTS / "core_benchmarks.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    with (RESULTS / "core_benchmarks.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["benchmark", "n", "mean_ms", "median_ms", "p95_ms", "p99_ms", "min_ms", "max_ms"])
        for k, v in out["benchmarks"].items():
            w.writerow([k, v["n"], v["mean_ms"], v["median_ms"], v["p95_ms"], v["p99_ms"],
                        v["min_ms"], v["max_ms"]])
    print(json.dumps(out["benchmarks"], indent=2))
    print("golden_set", out["golden_set"])


if __name__ == "__main__":
    main()
