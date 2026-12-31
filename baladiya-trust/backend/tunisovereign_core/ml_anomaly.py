"""Baladiya-Trust ML anomaly detection and rolling progress-lag forecasting.

Design notes
------------
* ``IsolationForest`` is fitted **offline / explicitly** via ``fit()`` (or
  loaded from a persisted artifact).  ``analyze_readings()`` is inference only:
  it never calls ``fit_predict`` on the incoming request payload and therefore
  never forces a fixed anomaly percentage on live data.
* When no model has been fitted/loaded, inference falls back to transparent
  deterministic rules (progress lag, GPS drift, rolling z-score) and reports
  ``ml_model_applied=False`` instead of pretending an ML score exists.
* The synthetic benchmark performs a train/test split.  Metrics are computed
  on the held-out test split only.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Iterable
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import f1_score, precision_score, recall_score

LOGGER = logging.getLogger("baladiya.ml")

DEFAULT_SITE_LAT = 35.237
DEFAULT_SITE_LON = 9.120
CRITICAL_LAG_THRESHOLD_PCT = 20.0
CRITICAL_GEO_DRIFT_KM = 5.0
FEATURE_COLUMNS = [
    "observed_progress",
    "simulated_disbursed_percent",
    "disbursement_lag",
    "geo_distance_km",
]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two GPS points."""
    radius_km = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return 2.0 * radius_km * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


class BaladiyaAnomalyEngine:
    """
    Hybrid ML + statistical anomaly engine for Baladiya-Trust public works:
    - IsolationForest on [observed_progress, disbursed_percent, lag, geo_distance_km]
      (fitted explicitly via ``fit`` / loaded artifact; never refitted per request)
    - Rolling Z-Score across disbursement lag
    - Rolling linear-trend forecast of 24h progress lag
    - Precision / Recall / F1-Score evaluation harness on a held-out test split
    """

    def __init__(
        self,
        contamination: float = 0.10,
        random_state: int = 42,
        rolling_window: int = 20,
        model_path: str | None = None,
    ):
        self.contamination = contamination
        self.random_state = random_state
        self.rolling_window = rolling_window
        self.model: IsolationForest | None = None
        self._fitted = False
        resolved_path = model_path or os.getenv("ML_MODEL_PATH", "").strip()
        if resolved_path and Path(resolved_path).exists():
            try:
                self.load(resolved_path)
            except Exception as exc:  # pragma: no cover - defensive artifact load
                LOGGER.warning("Could not load ML model from %s: %s", resolved_path, exc)

    @property
    def is_fitted(self) -> bool:
        return self._fitted and self.model is not None

    @staticmethod
    def build_feature_frame(
        readings: Iterable[dict],
        site_lat: float | None = None,
        site_lon: float | None = None,
    ) -> pd.DataFrame:
        rows = list(readings)
        if not rows:
            raise ValueError("Au moins une lecture télémétrique est requise.")

        frame = pd.DataFrame(rows)
        frame["observed_progress"] = frame["observed_progress"].astype(float)
        frame["simulated_disbursed_percent"] = frame["simulated_disbursed_percent"].astype(float)
        frame["latitude"] = frame["latitude"].astype(float)
        frame["longitude"] = frame["longitude"].astype(float)

        # Use the configured reference site when callers do not supply one so a
        # single-reading request with GPS drift is not compared against itself.
        ref_lat = float(site_lat) if site_lat is not None else DEFAULT_SITE_LAT
        ref_lon = float(site_lon) if site_lon is not None else DEFAULT_SITE_LON

        frame["disbursement_lag"] = (
            frame["simulated_disbursed_percent"] - frame["observed_progress"]
        )
        frame["geo_distance_km"] = [
            haversine_km(ref_lat, ref_lon, lat, lon)
            for lat, lon in zip(frame["latitude"], frame["longitude"], strict=True)
        ]
        return frame

    def fit(
        self,
        readings: Iterable[dict],
        site_lat: float | None = None,
        site_lon: float | None = None,
        contamination: float | None = None,
    ) -> BaladiyaAnomalyEngine:
        """Fit the IsolationForest on a training baseline (explicit call only)."""
        frame = self.build_feature_frame(readings, site_lat=site_lat, site_lon=site_lon)
        features = frame[FEATURE_COLUMNS].to_numpy()
        model = IsolationForest(
            n_estimators=150,
            contamination=float(contamination if contamination is not None else self.contamination),
            random_state=self.random_state,
        )
        model.fit(features)
        self.model = model
        self._fitted = True
        return self

    def save(self, path: str | Path) -> None:
        import joblib

        if not self.is_fitted:
            raise RuntimeError("Cannot save an unfitted anomaly model.")
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump(
            {
                "model": self.model,
                "contamination": self.contamination,
                "random_state": self.random_state,
                "rolling_window": self.rolling_window,
            },
            target,
        )

    def load(self, path: str | Path) -> BaladiyaAnomalyEngine:
        import joblib

        payload = joblib.load(Path(path))
        self.model = payload["model"]
        self.contamination = payload.get("contamination", self.contamination)
        self.random_state = payload.get("random_state", self.random_state)
        self.rolling_window = payload.get("rolling_window", self.rolling_window)
        self._fitted = self.model is not None
        return self

    def analyze_readings(
        self,
        readings: Iterable[dict],
        site_lat: float | None = None,
        site_lon: float | None = None,
    ) -> dict:
        """Score readings with the current fitted model (if any) plus deterministic rules."""
        frame = self.build_feature_frame(readings, site_lat=site_lat, site_lon=site_lon)
        features = frame[FEATURE_COLUMNS].to_numpy()

        if self.is_fitted:
            raw_preds = self.model.predict(features)
            decision_scores = self.model.decision_function(features)
            if_pred = raw_preds == -1
            frame["isolation_forest_score"] = np.round(-decision_scores, 4)
        else:
            if_pred = np.zeros(len(frame), dtype=bool)
            frame["isolation_forest_score"] = np.nan

        window = min(self.rolling_window, max(3, len(frame)))
        lag_mean = frame["disbursement_lag"].rolling(window=window, min_periods=1).mean()
        lag_std = frame["disbursement_lag"].rolling(window=window, min_periods=1).std().fillna(1.0).replace(0.0, 1.0)
        frame["rolling_z_lag"] = (frame["disbursement_lag"] - lag_mean) / lag_std

        # Rolling linear trend forecast for lag over next 24 intervals (~2h at 5-min cadence)
        tail_lag = frame["disbursement_lag"].tail(window).to_numpy()
        if len(tail_lag) >= 2:
            slope, intercept = np.polyfit(np.arange(len(tail_lag)), tail_lag, 1)
            forecasted_lag_next_24 = float(slope * (len(tail_lag) + 23) + intercept)
        else:
            forecasted_lag_next_24 = float(tail_lag[-1])

        rule_pred = (
            (frame["disbursement_lag"] > CRITICAL_LAG_THRESHOLD_PCT)
            | (frame["geo_distance_km"] > CRITICAL_GEO_DRIFT_KM)
            | (frame["rolling_z_lag"].abs() > 3.0)
        )
        y_pred = (if_pred | rule_pred).astype(int)

        frame["is_anomaly"] = y_pred

        metrics = {}
        if "ground_truth_anomaly" in frame.columns:
            y_true = frame["ground_truth_anomaly"].astype(int).to_numpy()
            metrics = {
                "samples": int(len(frame)),
                "injected_anomalies": int(y_true.sum()),
                "detected_anomalies": int(y_pred.sum()),
                "precision": round(float(precision_score(y_true, y_pred, zero_division=0)), 4),
                "recall": round(float(recall_score(y_true, y_pred, zero_division=0)), 4),
                "f1_score": round(float(f1_score(y_true, y_pred, zero_division=0)), 4),
            }

        latest = frame.iloc[-1]
        latest_lag = float(latest["disbursement_lag"])
        latest_geo = float(latest["geo_distance_km"])
        if latest_lag > CRITICAL_LAG_THRESHOLD_PCT and latest_geo > CRITICAL_GEO_DRIFT_KM:
            anomaly_type = "LAG_AND_LOCATION_OUTLIER"
        elif latest_geo > CRITICAL_GEO_DRIFT_KM:
            anomaly_type = "LOCATION_OUTLIER"
        elif latest_lag > CRITICAL_LAG_THRESHOLD_PCT:
            anomaly_type = "PROGRESS_LAG"
        elif int(latest["is_anomaly"]) == 1:
            anomaly_type = "STATISTICAL_OUTLIER"
        else:
            anomaly_type = "NORMAL"

        severity = (
            "CRITICAL"
            if (latest_lag > CRITICAL_LAG_THRESHOLD_PCT or latest_geo > CRITICAL_GEO_DRIFT_KM)
            else ("MEDIUM" if int(latest["is_anomaly"]) == 1 else "LOW")
        )

        raw_score = latest["isolation_forest_score"]
        latest_score = None if pd.isna(raw_score) else float(raw_score)

        anomaly_rows = []
        for _, row in frame[frame["is_anomaly"] == 1].iterrows():
            score = row["isolation_forest_score"]
            anomaly_rows.append({
                "observed_progress": round(float(row["observed_progress"]), 2),
                "simulated_disbursed_percent": round(float(row["simulated_disbursed_percent"]), 2),
                "disbursement_lag": round(float(row["disbursement_lag"]), 2),
                "geo_distance_km": round(float(row["geo_distance_km"]), 3),
                "isolation_forest_score": None if pd.isna(score) else float(score),
            })

        return {
            "latest_reading": {
                "observed_progress": round(float(latest["observed_progress"]), 2),
                "simulated_disbursed_percent": round(float(latest["simulated_disbursed_percent"]), 2),
                "disbursement_lag_pct": round(latest_lag, 2),
                "geo_distance_km": round(latest_geo, 3),
                "rolling_z_lag": round(float(latest["rolling_z_lag"]), 3),
                "isolation_forest_score": latest_score,
                "is_anomaly": bool(latest["is_anomaly"]),
                "anomaly_type": anomaly_type,
                "severity": severity,
            },
            "forecast_lag_next_horizon_pct": round(forecasted_lag_next_24, 2),
            "total_readings": int(len(frame)),
            "total_anomalies_detected": int(y_pred.sum()),
            "model_status": "trained_isolation_forest" if self.is_fitted else "untrained_rules_only",
            "ml_model_applied": self.is_fitted,
            "metrics": metrics,
            "anomalies": anomaly_rows,
        }

    @staticmethod
    def _generate_synthetic_rows(n_samples: int = 400, seed: int = 42) -> list[dict]:
        rng = np.random.default_rng(seed)
        rows = []
        for idx in range(n_samples):
            progress = float(np.clip(10.0 + 60.0 * idx / max(1, n_samples - 1) + rng.normal(0, 1.2), 0.0, 100.0))
            paid = float(np.clip(progress + rng.normal(0, 2.0), 0.0, 100.0))
            lat = DEFAULT_SITE_LAT + float(rng.normal(0, 0.0005))
            lon = DEFAULT_SITE_LON + float(rng.normal(0, 0.0005))
            draw = float(rng.random())
            scenario = "NORMAL"
            if draw < 0.10:
                scenario = "PROGRESS_LAG"
                paid = float(min(100.0, progress + rng.uniform(30.0, 38.0)))
            elif draw < 0.20:
                scenario = "LOCATION_OUTLIER"
                lat = 36.800 + float(rng.normal(0, 0.001))
                lon = 10.180 + float(rng.normal(0, 0.001))
            rows.append({
                "observed_progress": round(progress, 2),
                "simulated_disbursed_percent": round(paid, 2),
                "latitude": round(lat, 6),
                "longitude": round(lon, 6),
                "ground_truth_anomaly": scenario != "NORMAL",
                "scenario": scenario,
            })
        return rows

    def fit_and_evaluate_synthetic_benchmark(
        self, n_samples: int = 400, seed: int = 42, test_fraction: float = 0.30
    ) -> dict:
        """Fit on a training split and report metrics on a held-out test split."""
        rows = self._generate_synthetic_rows(n_samples=n_samples, seed=seed)
        rng = np.random.default_rng(seed + 1)
        normal_idx = [i for i, row in enumerate(rows) if not row["ground_truth_anomaly"]]
        anomaly_idx = [i for i, row in enumerate(rows) if row["ground_truth_anomaly"]]
        rng.shuffle(normal_idx)
        rng.shuffle(anomaly_idx)
        n_normal_test = max(1, int(len(normal_idx) * test_fraction))
        n_anomaly_test = max(1, int(len(anomaly_idx) * test_fraction))
        test_set = set(normal_idx[:n_normal_test] + anomaly_idx[:n_anomaly_test])
        train_rows = [row for i, row in enumerate(rows) if i not in test_set]
        test_rows = [row for i, row in enumerate(rows) if i in test_set]

        self.fit(train_rows, site_lat=DEFAULT_SITE_LAT, site_lon=DEFAULT_SITE_LON)
        report = self.analyze_readings(test_rows, site_lat=DEFAULT_SITE_LAT, site_lon=DEFAULT_SITE_LON)
        return {
            **report["metrics"],
            "train_samples": len(train_rows),
            "test_samples": len(test_rows),
            "forecast_lag_next_horizon_pct": report["forecast_lag_next_horizon_pct"],
            "model_status": report["model_status"],
        }


# Backwards-compatible alias for callers importing the old class name.
TunisianTelemetryAnomalyEngine = BaladiyaAnomalyEngine


def evaluate_milestone_telemetry(milestone_id: int) -> dict:
    """Run anomaly & forecast evaluation directly on Django MunicipalTelemetryReading rows."""
    from .models import MunicipalTelemetryReading

    readings = list(
        MunicipalTelemetryReading.objects.filter(milestone_id=milestone_id)
        .order_by("observed_at", "event_id")
        .values(
            "event_id",
            "observed_at",
            "observed_progress",
            "simulated_disbursed_percent",
            "latitude",
            "longitude",
            "ground_truth_anomaly",
            "scenario",
        )
    )
    return BaladiyaAnomalyEngine().analyze_readings(readings)


if __name__ == "__main__":
    engine = BaladiyaAnomalyEngine()
    metrics = engine.fit_and_evaluate_synthetic_benchmark()
    print("Baladiya ML Anomaly Evaluation Metrics (held-out test split):", metrics)
