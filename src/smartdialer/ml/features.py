"""Shared feature engineering pipeline ensuring zero train/serve skew."""
import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from smartdialer.ml.dataset import CAMPAIGN_SEGMENTS, PREV_OUTCOMES

NUMERIC_FEATURES: List[str] = [
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
    "attempt_count",
    "log_hours_since_last",
    "prior_campaign_answer_rate",
]

CATEGORICAL_FEATURES: List[str] = [
    "prev_outcome",
    "campaign_segment",
]

FEATURE_SCHEMA_HASH: str = hashlib.sha256(
    json.dumps(
        {
            "numeric": NUMERIC_FEATURES,
            "categorical": CATEGORICAL_FEATURES,
            "segments": list(CAMPAIGN_SEGMENTS),
            "outcomes": list(PREV_OUTCOMES),
        },
        sort_keys=True,
    ).encode("utf-8")
).hexdigest()[:16]


@dataclass(frozen=True)
class CallAttemptFeatures:
    """Validated, PII-free feature vector for a single call or campaign segment batch."""

    hour_of_day: int
    day_of_week: int
    attempt_count: int
    hours_since_last_attempt: float
    prev_outcome: str
    campaign_segment: str
    prior_campaign_answer_rate: float

    def normalized_dict(self) -> Dict[str, Any]:
        """Clip and normalize inputs to safe bounded ranges."""
        hour = max(0, min(23, int(self.hour_of_day)))
        dow = max(0, min(6, int(self.day_of_week)))
        attempt = max(1, min(20, int(self.attempt_count)))
        hrs = max(0.0, min(720.0, float(self.hours_since_last_attempt)))
        outcome = self.prev_outcome if self.prev_outcome in PREV_OUTCOMES else "NONE"
        segment = self.campaign_segment if self.campaign_segment in CAMPAIGN_SEGMENTS else "early_delinquency"
        prior = max(0.01, min(0.99, float(self.prior_campaign_answer_rate)))

        return {
            "hour_of_day": hour,
            "day_of_week": dow,
            "attempt_count": attempt,
            "hours_since_last_attempt": hrs,
            "prev_outcome": outcome,
            "campaign_segment": segment,
            "prior_campaign_answer_rate": prior,
        }

    def to_safe_json(self) -> str:
        return json.dumps(self.normalized_dict(), sort_keys=True)


def add_derived_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute cyclic temporal encodings and log-transformed cooldown features."""
    out = df.copy()
    hour = out["hour_of_day"].clip(0, 23).astype(float)
    dow = out["day_of_week"].clip(0, 6).astype(float)
    out["hour_sin"] = np.sin(2.0 * math.pi * hour / 24.0)
    out["hour_cos"] = np.cos(2.0 * math.pi * hour / 24.0)
    out["dow_sin"] = np.sin(2.0 * math.pi * dow / 7.0)
    out["dow_cos"] = np.cos(2.0 * math.pi * dow / 7.0)
    out["attempt_count"] = out["attempt_count"].clip(1, 20).astype(float)
    out["log_hours_since_last"] = np.log1p(out["hours_since_last_attempt"].clip(0.0, 720.0).astype(float))
    out["prior_campaign_answer_rate"] = out["prior_campaign_answer_rate"].clip(0.01, 0.99).astype(float)
    return out


def features_list_to_dataframe(items: List[CallAttemptFeatures]) -> pd.DataFrame:
    rows = [item.normalized_dict() for item in items]
    return add_derived_features(pd.DataFrame(rows))


def build_preprocessor() -> ColumnTransformer:
    """Build deterministic sklearn ColumnTransformer shared across all candidate models."""
    return ColumnTransformer(
        transformers=[
            ("num", StandardScaler(), NUMERIC_FEATURES),
            (
                "cat",
                OneHotEncoder(
                    categories=[list(PREV_OUTCOMES), list(CAMPAIGN_SEGMENTS)],
                    handle_unknown="ignore",
                    sparse_output=False,
                ),
                CATEGORICAL_FEATURES,
            ),
        ],
        remainder="drop",
    )
