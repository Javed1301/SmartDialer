"""Live calibration & PSI drift monitor triggering automatic EWMA fallback."""
from dataclasses import dataclass
import json
import math
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smartdialer.domain.models.ml import MLPredictionRecord
from smartdialer.metrics.registry import ML_DRIFT_ACTIVE


@dataclass(frozen=True)
class DriftReport:
    is_drifted: bool
    reason: Optional[str]
    resolved_sample_count: int
    rolling_brier_score: Optional[float]
    baseline_brier_score: Optional[float]
    calibration_gap: Optional[float]
    feature_psi: Dict[str, float]
    max_psi: float


def compute_psi(expected_edges: List[float], actual_values: List[float]) -> float:
    """Compute Population Stability Index (PSI) against training quantile bin edges."""
    if len(expected_edges) < 3 or len(actual_values) < 20:
        return 0.0
    n_bins = len(expected_edges) - 1
    expected_pct = 1.0 / n_bins  # quantile edges divide training data uniformly
    counts = [0] * n_bins
    for v in actual_values:
        placed = False
        for i in range(n_bins):
            lo, hi = expected_edges[i], expected_edges[i + 1]
            if (i == n_bins - 1 and v >= lo) or (lo <= v < hi):
                counts[i] += 1
                placed = True
                break
        if not placed:
            if v < expected_edges[0]:
                counts[0] += 1
            else:
                counts[-1] += 1

    total = len(actual_values)
    psi = 0.0
    eps = 1e-4
    for c in counts:
        actual_pct = max(eps, c / total)
        exp_pct = max(eps, expected_pct)
        psi += (actual_pct - exp_pct) * math.log(actual_pct / exp_pct)
    return round(float(psi), 4)


class DriftMonitor:
    """
    Evaluates rolling prediction calibration error, Brier score degradation,
    and feature PSI from persisted `ml_predictions`.
    Requires `min_samples` resolved outcomes before tripping drift alerts.
    """

    def __init__(
        self,
        min_samples: int = 50,
        max_brier_degradation: float = 0.08,
        max_calibration_gap: float = 0.15,
        max_psi_threshold: float = 0.25,
        window_size: int = 200,
    ):
        self.min_samples = min_samples
        self.max_brier_degradation = max_brier_degradation
        self.max_calibration_gap = max_calibration_gap
        self.max_psi_threshold = max_psi_threshold
        self.window_size = window_size

    async def evaluate_drift(
        self,
        session: AsyncSession,
        campaign_id: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DriftReport:
        """Compute live calibration & feature drift over recent resolved ML predictions."""
        query = (
            select(MLPredictionRecord)
            .where(
                MLPredictionRecord.used_source == "ML",
                MLPredictionRecord.actual_answered.is_not(None),
            )
            .order_by(MLPredictionRecord.id.desc())
            .limit(self.window_size)
        )
        if campaign_id is not None:
            query = query.where(MLPredictionRecord.campaign_id == campaign_id)

        rows = list((await session.execute(query)).scalars().all())
        n = len(rows)

        baseline_brier: Optional[float] = None
        baseline_quantiles: Dict[str, List[float]] = {}
        if metadata:
            baseline_brier = metadata.get("winner_metrics", {}).get("brier_score")
            baseline_quantiles = metadata.get("baseline_quantiles", {})

        if n < self.min_samples:
            ML_DRIFT_ACTIVE.set(0)
            return DriftReport(
                is_drifted=False,
                reason=None,
                resolved_sample_count=n,
                rolling_brier_score=None,
                baseline_brier_score=baseline_brier,
                calibration_gap=None,
                feature_psi={},
                max_psi=0.0,
            )

        brier = sum(
            (float(r.predicted_prob) - (1.0 if r.actual_answered else 0.0)) ** 2 for r in rows
        ) / n
        mean_pred = sum(float(r.predicted_prob) for r in rows) / n
        mean_obs = sum(1.0 if r.actual_answered else 0.0 for r in rows) / n
        cal_gap = abs(mean_pred - mean_obs)

        # Feature PSI checks
        psi_map: Dict[str, float] = {}
        if baseline_quantiles:
            parsed = []
            for r in rows:
                try:
                    parsed.append(json.loads(r.features_json))
                except Exception:
                    pass
            for col, edges in baseline_quantiles.items():
                vals = [float(p[col]) for p in parsed if col in p]
                if vals:
                    psi_map[col] = compute_psi(edges, vals)
        max_psi = max(psi_map.values(), default=0.0)

        is_drifted = False
        reason: Optional[str] = None
        if baseline_brier is not None and brier > baseline_brier + self.max_brier_degradation:
            is_drifted = True
            reason = f"DRIFT_BRIER_SPIKE (rolling={brier:.4f} vs baseline={baseline_brier:.4f})"
        elif cal_gap > self.max_calibration_gap:
            is_drifted = True
            reason = f"DRIFT_CALIBRATION_GAP (gap={cal_gap:.4f})"
        elif max_psi > self.max_psi_threshold:
            is_drifted = True
            reason = f"DRIFT_FEATURE_PSI (max_psi={max_psi:.4f})"

        ML_DRIFT_ACTIVE.set(1 if is_drifted else 0)
        return DriftReport(
            is_drifted=is_drifted,
            reason=reason,
            resolved_sample_count=n,
            rolling_brier_score=round(brier, 5),
            baseline_brier_score=baseline_brier,
            calibration_gap=round(cal_gap, 4),
            feature_psi=psi_map,
            max_psi=round(max_psi, 4),
        )
