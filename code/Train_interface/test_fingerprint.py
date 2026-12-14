import copy
import json
from pathlib import Path
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

from positioning import Measurement, Positioning, load_config
from server import create_app


RECEIVERS = [
    {"id": f"rx_{i}", "x": i * 10, "y": i * 20, "audio_location": f"port_{i}"}
    for i in range(1, 5)
]


def voltages(x, y):
    return [0.2 + x / 1000, 0.2 + y / 1000, 0.2 + (x + y) / 1000, 0.3 + (x - y) / 1000]


def record(x, y, adjustment=0):
    return {
        "train_id": "train_1", "frequency_hz": 21000, "amplitude_unit": "normalized_peak",
        "sample_rate_hz": 48000, "window_ms": 50,
        "train_position_mm": {"x": x, "y": y},
        "receivers": {
            receiver["id"]: {"x_mm": receiver["x"], "y_mm": receiver["y"],
                             "audio_location": receiver["audio_location"], "voltage": value + adjustment}
            for receiver, value in zip(RECEIVERS, voltages(x, y))
        },
    }


def measurements(values):
    return [Measurement(receiver["id"], 21000, value) for receiver, value in zip(RECEIVERS, values)]


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = Path(self.directory.name) / "config.json"
        self.data_path = Path(self.directory.name) / "measurements.jsonl"
        self.config = {
            "positioning_model": "fingerprint", "calibration_measurements": "measurements.jsonl",
            "fingerprint_max_distance": 1.0, "filter_alpha": 1,
            "acquisition": {"sample_rate_hz": 48000, "window_ms": 50},
            "receivers": copy.deepcopy(RECEIVERS),
            "trains": [
                {"id": "train_1", "frequency": 21000, "calibration": {r["id"]: {} for r in RECEIVERS}},
                {"id": "train_2", "frequency": 20000, "enabled": False, "calibration": {r["id"]: {} for r in RECEIVERS}},
            ],
        }
        self.records = [record(0, 0, -0.01), record(0, 0, 0.01), record(100, 0),
                        record(0, 100), record(100, 100)]
        self.save()

    def save(self):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.data_path.write_text("\n".join(json.dumps(item) for item in self.records), encoding="utf-8")

    def engine(self):
        return Positioning(load_config(self.config_path))

    def test_repeated_points_are_averaged_and_exact_match_recovers_position(self):
        engine = self.engine()
        result = engine.update(measurements(voltages(0, 0)))
        self.assertTrue(result[0]["valid"])
        self.assertAlmostEqual(result[0]["x"], 0)
        self.assertAlmostEqual(result[0]["y"], 0)
        self.assertAlmostEqual(result[0]["fingerprint_distance"], 0)
        self.assertIsNone(result[0]["position_error"])
        self.assertEqual(result[0]["receivers_used"], 4)
        self.assertFalse(result[1]["valid"])

    def test_interpolates_between_fingerprints_and_does_not_extrapolate(self):
        result = self.engine().update(measurements(voltages(50, 50)))[0]
        self.assertTrue(result["valid"])
        self.assertAlmostEqual(result["x"], 50)
        self.assertAlmostEqual(result["y"], 50)
        self.assertGreater(result["fingerprint_distance"], 0)

    def test_noise_floors_missing_receivers_and_dissimilar_signal(self):
        self.config["receivers"][0]["noise_floor_voltage"] = 0.2
        self.save()
        engine = self.engine()
        first = engine.update(measurements(voltages(0, 100)))[0]
        self.assertTrue(first["valid"])
        self.assertEqual(first["receivers_used"], 3)
        bad = engine.update(measurements([5, 5, 5, 5]))[0]
        self.assertFalse(bad["valid"])
        self.assertGreater(bad["fingerprint_distance"], 1)
        self.assertEqual((bad["x"], bad["y"]), (first["x"], first["y"]))
        missing = engine.update(measurements([0.3, 0.3]))[0]
        self.assertFalse(missing["valid"])
        self.assertIsNone(missing["fingerprint_distance"])

    def test_mismatched_metadata_is_rejected(self):
        for field in ("coordinates", "location", "settings", "position"):
            with self.subTest(field=field):
                original = copy.deepcopy(self.records)
                if field == "coordinates":
                    self.records[0]["receivers"]["rx_1"]["x_mm"] += 1
                elif field == "location":
                    self.records[0]["receivers"]["rx_1"]["audio_location"] = "wrong"
                elif field == "settings":
                    self.records[0]["sample_rate_hz"] = 44100
                else:
                    self.records[0]["train_position_mm"]["x"] = None
                self.save()
                with self.assertRaises(ValueError):
                    self.engine()
                self.records = original

    def test_insufficient_or_indistinguishable_calibration_is_rejected(self):
        self.records = self.records[:2]
        self.save()
        with self.assertRaisesRegex(ValueError, "three distinct positions"):
            self.engine()
        self.records = [record(0, 0), record(100, 0), record(0, 100)]
        for receiver_id in self.records[1]["receivers"]:
            self.records[1]["receivers"][receiver_id]["voltage"] = self.records[0]["receivers"][receiver_id]["voltage"]
        self.save()
        with self.assertRaisesRegex(ValueError, "identical fingerprints"):
            self.engine()

    def test_ambiguous_match_with_missing_receiver_is_invalid(self):
        self.records = [record(0, 0), record(100, 0), record(0, 100), record(100, 100)]
        for receiver_id in ("rx_1", "rx_2", "rx_3"):
            self.records[1]["receivers"][receiver_id]["voltage"] = self.records[0]["receivers"][receiver_id]["voltage"]
        self.save()
        engine = self.engine()
        previous = engine.update(measurements(voltages(100, 100)))[0]
        self.assertTrue(previous["valid"])
        ambiguous = engine.update(measurements(voltages(0, 0))[:3])[0]
        self.assertFalse(ambiguous["valid"])
        self.assertTrue(ambiguous["fingerprint_ambiguous"])
        self.assertEqual((ambiguous["x"], ambiguous["y"]), (previous["x"], previous["y"]))

    def test_two_trains_match_their_own_frequency(self):
        self.config["trains"][1]["enabled"] = True
        second_train = copy.deepcopy(self.records)
        for item in second_train:
            item["train_id"] = "train_2"
            item["frequency_hz"] = 20000
        self.records.extend(second_train)
        self.save()
        samples = measurements(voltages(0, 0))
        samples += [Measurement(r["id"], 20000, v) for r, v in zip(RECEIVERS, voltages(100, 100))]
        results = self.engine().update(samples)
        self.assertTrue(all(result["valid"] for result in results))
        self.assertAlmostEqual(results[0]["x"], 0)
        self.assertAlmostEqual(results[1]["x"], 100)
        self.assertAlmostEqual(results[1]["y"], 100)

    def test_server_returns_fingerprint_score_and_marks_stale(self):
        with TestClient(create_app(self.engine())) as client:
            batch = {"timestamp": time.time(), "measurements": [vars(item) for item in measurements(voltages(100, 0))]}
            result = client.post("/api/measurements", json=batch)
            self.assertEqual(result.status_code, 200)
            train = result.json()["trains"][0]
            self.assertTrue(train["valid"])
            self.assertAlmostEqual(train["x"], 100)
            self.assertIsNone(train["position_error"])
            self.assertAlmostEqual(train["fingerprint_distance"], 0)
            time.sleep(0.35)
            self.assertFalse(client.get("/api/trains").json()[0]["valid"])

    def test_rounded_window_duration_matches_capture(self):
        self.config["acquisition"]["window_ms"] = 50.005
        self.save()
        self.assertTrue(self.engine().update(measurements(voltages(100, 0)))[0]["valid"])


if __name__ == "__main__":
    unittest.main()
