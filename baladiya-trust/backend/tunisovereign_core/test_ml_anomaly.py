from unittest.mock import patch

from django.test import SimpleTestCase

from .ml_anomaly import BaladiyaAnomalyEngine


def _normal_rows(count=30):
    rows = []
    for index in range(count):
        rows.append({
            "observed_progress": 20.0 + index,
            "simulated_disbursed_percent": 20.0 + index,
            "latitude": 35.237,
            "longitude": 9.120,
        })
    return rows


class BaladiyaAnomalyEngineTests(SimpleTestCase):
    def test_unfitted_engine_uses_transparent_rules_and_reports_no_ml_score(self):
        engine = BaladiyaAnomalyEngine()
        self.assertFalse(engine.is_fitted)
        report = engine.analyze_readings([
            {
                "observed_progress": 25.0,
                "simulated_disbursed_percent": 62.0,
                "latitude": 35.237,
                "longitude": 9.120,
            }
        ])
        self.assertFalse(report["ml_model_applied"])
        self.assertEqual(report["model_status"], "untrained_rules_only")
        self.assertIsNone(report["latest_reading"]["isolation_forest_score"])
        self.assertIsNone(report["anomalies"][0]["isolation_forest_score"])
        self.assertTrue(report["latest_reading"]["is_anomaly"])
        self.assertEqual(report["latest_reading"]["anomaly_type"], "PROGRESS_LAG")

    def test_inference_does_not_refit_the_model_per_request(self):
        engine = BaladiyaAnomalyEngine().fit(_normal_rows())
        self.assertTrue(engine.is_fitted)

        with patch.object(
            engine.model,
            "fit",
            side_effect=AssertionError("inference must not call fit()"),
        ) as fit_mock, patch.object(
            engine.model,
            "fit_predict",
            side_effect=AssertionError("inference must not call fit_predict()"),
        ) as fit_predict_mock:
            report = engine.analyze_readings(_normal_rows(count=10))

        fit_mock.assert_not_called()
        fit_predict_mock.assert_not_called()
        self.assertTrue(report["ml_model_applied"])
        self.assertEqual(report["model_status"], "trained_isolation_forest")
        self.assertIsInstance(report["latest_reading"]["isolation_forest_score"], float)

    def test_benchmark_uses_held_out_test_split(self):
        engine = BaladiyaAnomalyEngine()
        metrics = engine.fit_and_evaluate_synthetic_benchmark(n_samples=200, seed=7)
        self.assertTrue(engine.is_fitted)
        self.assertGreater(metrics["train_samples"], metrics["test_samples"])
        self.assertEqual(metrics["test_samples"], metrics["samples"])
        for key in ("precision", "recall", "f1_score"):
            self.assertIn(key, metrics)
            self.assertGreaterEqual(metrics[key], 0.0)
            self.assertLessEqual(metrics[key], 1.0)
