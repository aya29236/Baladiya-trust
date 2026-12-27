"""Baladiya-Trust ML anomaly detection and rolling progress-lag forecasting."""

import math
from typing import Iterable

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import f1_score, precision_score, recall_score


DEFAULT_SITE_LAT = 35.237
DEFAULT_SITE_LON = 9.120
CRITICAL_LAG_THRESHOLD_PCT = 20.0
CRITICAL_GEO_DRIFT_KM = 5.0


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
    - Rolling Z-Score across disbursement lag & GPS drift
    - Rolling linear-trend forecast of 24h progress lag
    - Precision / Recall / F1-Score evaluation harness
    """

    def __init__(self, contamination: float = 0.20, random_state: int = 42, rolling_window: int = 20):
        self.contamination = contamination
        self.random_state = random_state
        self.rolling_window = rolling_window
        self.model = IsolationForest(
            n_estimators=150,
            contamination=contamination,
            random_state=random_state,
        )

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

        ref_lat = site_lat if site_lat is not None else float(frame["latitude"].median())
        ref_lon = site_lon if site_lon is not None else float(frame["longitude"].median())

        frame["disbursement_lag"] = (
            frame["simulated_disbursed_percent"] - frame["observed_progress"]
        )
        frame["geo_distance_km"] = [
            haversine_km(ref_lat, ref_lon, lat, lon)
            for lat, lon in zip(frame["latitude"], frame["longitude"])
        ]
        return frame

    def analyze_readings(
        self,
        readings: Iterable[dict],
        site_lat: float | None = None,
        site_lon: float | None = None,
    ) -> dict:
        frame = self.build_feature_frame(readings, site_lat=site_lat, site_lon=site_lon)
        features = frame[
            ["observed_progress", "simulated_disbursed_percent", "disbursement_lag", "geo_distance_km"]
        ].to_numpy()

        raw_preds = self.model.fit_predict(features)
        decision_scores = self.model.decision_function(features)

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

        if_pred = (raw_preds == -1)
        rule_pred = (
            (frame["disbursement_lag"] > CRITICAL_LAG_THRESHOLD_PCT)
            | (frame["geo_distance_km"] > CRITICAL_GEO_DRIFT_KM)
            | (frame["rolling_z_lag"].abs() > 3.0)
        )
        y_pred = (if_pred | rule_pred).astype(int)

        frame["is_anomaly"] = y_pred
        frame["isolation_forest_score"] = np.round(-decision_scores, 4)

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

        return {
            "latest_reading": {
                "observed_progress": round(float(latest["observed_progress"]), 2),
                "simulated_disbursed_percent": round(float(latest["simulated_disbursed_percent"]), 2),
                "disbursement_lag_pct": round(latest_lag, 2),
                "geo_distance_km": round(latest_geo, 3),
                "rolling_z_lag": round(float(latest["rolling_z_lag"]), 3),
                "isolation_forest_score": float(latest["isolation_forest_score"]),
                "is_anomaly": bool(latest["is_anomaly"]),
                "anomaly_type": anomaly_type,
                "severity": severity,
            },
            "forecast_lag_next_horizon_pct": round(forecasted_lag_next_24, 2),
            "total_readings": int(len(frame)),
            "total_anomalies_detected": int(y_pred.sum()),
            "metrics": metrics,
            "anomalies": frame[frame["is_anomaly"] == 1][
                ["observed_progress", "simulated_disbursed_percent", "disbursement_lag", "geo_distance_km", "isolation_forest_score"]
            ].to_dict(orient="records"),
        }

    def fit_and_evaluate_synthetic_benchmark(self, n_samples: int = 300, seed: int = 42) -> dict:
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

        report = self.analyze_readings(rows, site_lat=DEFAULT_SITE_LAT, site_lon=DEFAULT_SITE_LON)
        return {
            **report["metrics"],
            "forecast_lag_next_horizon_pct": report["forecast_lag_next_horizon_pct"],
        }


# Backwards-compatible alias for any caller importing the old class name.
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
    print("Baladiya ML Anomaly Evaluation Metrics:", metrics)
