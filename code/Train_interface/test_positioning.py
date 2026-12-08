import copy
import json
import math
from pathlib import Path
import tempfile
import time
import unittest

from fastapi.testclient import TestClient

from positioning import Measurement, Positioning, load_config
from server import create_app, demo_position


RECEIVERS = [
    {"id": "rx_1", "x": -912.5, "y": 365},
    {"id": "rx_2", "x": 87.5, "y": 365},
    {"id": "rx_3", "x": -912.5, "y": -635},
    {"id": "rx_4", "x": 87.5, "y": -635},
]
CONFIG = {
    "receivers": RECEIVERS,
    "max_position_error_mm": 50,
    "trains": [
        {
            "id": train_id, "frequency": frequency,
            "calibration": {
                receiver["id"]: {
                    "height_mm": 100,
                    "points": [
                        {"distance_mm": distance, "voltage": background + gain * (100 / math.hypot(distance, 100)) ** 3}
                        for distance in (0, 300, 600, 1500)
                    ],
                }
                for receiver in RECEIVERS
            },
        }
        for train_id, frequency, gain, background in (
            ("train_1", 20000, 1, 0.02), ("train_2", 21000, 2, 0.04)
        )
    ],
}


def readings(x, y, frequency=20000):
    gain, background = (1, 0.02) if frequency == 20000 else (2, 0.04)
    return [
        Measurement(receiver["id"], frequency,
                    background + gain * (100 / math.hypot(math.hypot(x - receiver["x"], y - receiver["y"]), 100)) ** 3)
        for receiver in CONFIG["receivers"]
    ]


class PositioningTests(unittest.TestCase):
    def test_external_calibration_is_loaded_per_train_and_receiver(self):
        config = copy.deepcopy(CONFIG)
        config["calibration_measurements"] = "measurements.jsonl"
        config["trains"][0]["enabled"] = False
        records = []
        for index in range(4):
            records.append({
                "train_id": "train_2", "frequency_hz": 21000, "amplitude_unit": "normalized_peak",
                "receivers": {
                    receiver["id"]: config["trains"][1]["calibration"][receiver["id"]]["points"][index]
                    for receiver in config["receivers"]
                },
            })
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            source = Path(directory) / "measurements.jsonl"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            source.write_text("// ignored\n" + "\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")
            loaded = load_config(config_path)
            self.assertEqual(loaded["trains"][1]["calibration"]["rx_1"]["points"],
                             config["trains"][1]["calibration"]["rx_1"]["points"])
            engine = Positioning(loaded)
            results = engine.update(readings(-612.5, -35) + readings(-212.5, -235, 21000))
            self.assertFalse(results[0]["valid"])
            self.assertEqual(results[0]["receivers_used"], 0)
            self.assertTrue(results[1]["valid"])
            self.assertEqual(results[1]["receivers_used"], 4)
            records[0]["frequency_hz"] = 20000
            source.write_text(json.dumps(records[0]) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "frequency does not match"):
                load_config(config_path)

    def test_external_calibration_requires_real_complete_measurements(self):
        config = copy.deepcopy(CONFIG)
        config["calibration_measurements"] = "measurements.jsonl"
        config["trains"][0]["enabled"] = False
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            source = Path(directory) / "measurements.jsonl"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            source.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "train_2/rx_1.*three distinct"):
                Positioning(load_config(config_path))
            source.write_text(json.dumps({"train_id": "train_2", "frequency_hz": 21000,
                                          "amplitude_unit": "normalized_peak", "receivers": {}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing reading for rx_1"):
                load_config(config_path)

    def test_receiver_noise_floor_applies_to_both_trains_and_overrides_legacy(self):
        samples = readings(-612.5, -35) + readings(-212.5, -235, 21000)
        config = copy.deepcopy(CONFIG)
        config["noise_floor_voltage"] = 0.1
        config["trains"][0]["noise_floor_voltage"] = 0.1
        config["trains"][1]["noise_floor_voltage"] = 0.1
        for receiver in config["receivers"]:
            receiver["noise_floor_voltage"] = 0.0
        config["receivers"][0]["noise_floor_voltage"] = max(samples[0].voltage, samples[4].voltage)
        results = Positioning(config).update(samples)
        self.assertEqual([result["receivers_used"] for result in results], [3, 3])
        self.assertTrue(all(result["valid"] for result in results))

    def test_missing_receiver_noise_floor_uses_legacy_train_and_global_values(self):
        config = copy.deepcopy(CONFIG)
        config["noise_floor_voltage"] = 0.1
        config["trains"][0]["noise_floor_voltage"] = 0.0
        config["receivers"][0]["noise_floor_voltage"] = 0.0
        results = Positioning(config).update(readings(-612.5, -35) + readings(-212.5, -235, 21000))
        self.assertEqual([result["receivers_used"] for result in results], [4, 1])

    def test_per_train_noise_floors_override_global_and_each_other(self):
        samples = readings(-612.5, -35) + readings(-212.5, -235, 21000)
        config = copy.deepcopy(CONFIG)
        config["noise_floor_voltage"] = 0.1
        config["trains"][0]["noise_floor_voltage"] = min(sample.voltage for sample in samples[:4])
        config["trains"][1]["noise_floor_voltage"] = 0.0
        results = Positioning(config).update(samples)
        self.assertEqual([result["receivers_used"] for result in results], [3, 4])
        self.assertTrue(all(result["valid"] for result in results))

        config["trains"][0]["noise_floor_voltage"] = 0.0
        config["trains"][1]["noise_floor_voltage"] = 0.1
        results = Positioning(config).update(samples)
        self.assertTrue(results[0]["valid"])
        self.assertEqual(results[0]["receivers_used"], 4)
        self.assertFalse(results[1]["valid"])
        self.assertEqual(results[1]["receivers_used"], 0)

    def test_train_noise_floor_inherits_global_when_missing(self):
        config = copy.deepcopy(CONFIG)
        config["noise_floor_voltage"] = 0.1
        config["trains"][0]["noise_floor_voltage"] = 0.0
        results = Positioning(config).update(readings(-612.5, -35) + readings(-212.5, -235, 21000))
        self.assertEqual([result["receivers_used"] for result in results], [4, 0])

    def test_global_noise_floor_excludes_boundary_and_low_signals(self):
        samples = readings(-612.5, -35) + readings(-212.5, -235, 21000)
        floor = min(sample.voltage for sample in samples)
        config = {**CONFIG, "noise_floor_voltage": floor}
        engine = Positioning(config)
        results = engine.update(samples)
        self.assertEqual([result["receivers_used"] for result in results], [3, 4])
        self.assertTrue(all(result["valid"] for result in results))

        config["noise_floor_voltage"] = 0.035
        engine = Positioning(config)
        results = engine.update(samples)
        self.assertFalse(results[0]["valid"])
        self.assertEqual(results[0]["receivers_used"], 0)
        self.assertTrue(results[1]["valid"])
        self.assertEqual(results[1]["receivers_used"], 4)

    def test_noise_floor_validation(self):
        for value in (-1, float("inf"), float("nan"), True, "0.1", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Positioning({**CONFIG, "noise_floor_voltage": value})
            config = copy.deepcopy(CONFIG)
            config["trains"][1]["noise_floor_voltage"] = value
            with self.subTest(train_value=value), self.assertRaisesRegex(ValueError, "train_2"):
                Positioning(config)
            config = copy.deepcopy(CONFIG)
            config["receivers"][1]["noise_floor_voltage"] = value
            with self.subTest(receiver_value=value), self.assertRaisesRegex(ValueError, "rx_2"):
                Positioning(config)

    def test_two_individually_calibrated_trains(self):
        engine = Positioning(CONFIG)
        results = engine.update(readings(-612.5, -35) + readings(-212.5, 235, 21000))
        for result, expected in zip(results, [(-612.5, -35), (-212.5, 235)]):
            self.assertTrue(result["valid"])
            self.assertAlmostEqual(result["x"], expected[0], places=3)
            self.assertAlmostEqual(result["y"], expected[1], places=3)
            self.assertEqual(result["receivers_used"], 4)

    def test_missing_out_of_range_and_stale_reset(self):
        engine = Positioning(CONFIG)
        first = engine.update(readings(-612.5, -35))[0]
        invalid = engine.update(readings(-612.5, -35)[:2])[0]
        self.assertFalse(invalid["valid"])
        self.assertEqual(invalid["x"], first["x"])
        outside = readings(-612.5, -35)[:]
        outside[0] = Measurement("rx_1", 20000, 5)
        self.assertEqual(engine.update(outside)[0]["receivers_used"], 3)
        engine.invalidate()
        fresh = engine.update(readings(-212.5, -235))[0]
        self.assertAlmostEqual(fresh["x"], -212.5, places=3)

    def test_rejects_bad_calibration_and_duplicate_samples(self):
        config = copy.deepcopy(CONFIG)
        config["trains"][0]["calibration"]["rx_1"]["height_mm"] = 0
        with self.assertRaises(ValueError):
            Positioning(config)
        engine = Positioning(CONFIG)
        with self.assertRaises(ValueError):
            engine.update(readings(-612.5, -35) + readings(-612.5, -35))

    def test_collinear_receivers_are_invalid(self):
        config = copy.deepcopy(CONFIG)
        for receiver in config["receivers"]:
            receiver["y"] = 0
        engine = Positioning(config)
        self.assertFalse(engine.update(readings(-612.5, -35))[0]["valid"])

    def test_inconsistent_distances_are_invalid_and_filter_smooths_valid_updates(self):
        engine = Positioning(CONFIG)
        engine.update(readings(-612.5, -35))
        smoothed = engine.update(readings(-512.5, -35))[0]
        self.assertAlmostEqual(smoothed["x"], -577.5, places=2)
        bad = readings(-612.5, -35)
        bad[0] = Measurement("rx_1", 20000, 1)
        result = engine.update(bad)[0]
        self.assertFalse(result["valid"])
        self.assertGreater(result["position_error"], CONFIG["max_position_error_mm"])

    def test_inverse_cube_with_height_and_background(self):
        engine = Positioning(CONFIG)
        curve = engine.trains["train_1"]["curves"]["rx_1"]
        for distance in (0, 100, 450, 1200, 1500):
            voltage = 0.02 + (100 / math.hypot(distance, 100)) ** 3
            self.assertAlmostEqual(engine.distance(curve, voltage), distance, delta=0.01)
        self.assertIsNone(engine.distance(curve, 1.1))
        self.assertIsNone(engine.distance(curve, 0.02))

    def test_zero_height_fits_positive_distances_and_rejects_zero_distance(self):
        config = copy.deepcopy(CONFIG)
        calibration = config["trains"][0]["calibration"]["rx_1"]
        calibration["height_mm"] = 0
        calibration["points"] = [
            {"distance_mm": distance, "voltage": 0.02 + (100 / distance) ** 3}
            for distance in (100, 300, 600, 1500)
        ]
        curve = Positioning(config).trains["train_1"]["curves"]["rx_1"]
        self.assertAlmostEqual(curve.distance(0.02 + (100 / 450) ** 3), 450, delta=0.01)
        calibration["points"][0]["distance_mm"] = 0
        with self.assertRaisesRegex(ValueError, "zero height and zero distance"):
            Positioning(config)

    def test_fit_accepts_noisy_points_and_rejects_unidentifiable_data(self):
        config = copy.deepcopy(CONFIG)
        points = config["trains"][0]["calibration"]["rx_1"]["points"]
        points.insert(2, {"distance_mm": 300, "voltage": points[1]["voltage"] * 1.001})
        engine = Positioning(config)
        curve = engine.trains["train_1"]["curves"]["rx_1"]
        voltage = 0.02 + (100 / math.hypot(450, 100)) ** 3
        self.assertAlmostEqual(engine.distance(curve, voltage), 450, delta=5)
        for point in points:
            point["distance_mm"] = 300
        with self.assertRaises(ValueError):
            Positioning(config)
        for point, distance in zip(points, (0, 300, 600, 900, 1500)):
            point["distance_mm"] = distance
            point["voltage"] = 1
        with self.assertRaises(ValueError):
            Positioning(config)

    def test_server_accepts_fresh_batches_and_marks_stale(self):
        with TestClient(create_app(Positioning(CONFIG))) as client:
            batch = {"timestamp": time.time(), "measurements": [vars(m) for m in readings(-612.5, -35)]}
            response = client.post("/api/measurements", json=batch)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["trains"][0]["valid"])
            self.assertAlmostEqual(response.json()["trains"][0]["x"], -612.5, places=3)
            self.assertAlmostEqual(response.json()["trains"][0]["y"], -35, places=3)
            self.assertEqual(client.post("/api/measurements", json=batch).status_code, 422)
            self.assertEqual(client.post("/api/measurements", json={**batch, "timestamp": time.time() - 1}).status_code, 422)
            with client.websocket_connect("/ws") as socket:
                train = socket.receive_json()["trains"][0]
                self.assertTrue(train["valid"])
                self.assertAlmostEqual(train["y"], -35, places=3)
                time.sleep(0.35)
                self.assertFalse(client.get("/api/trains").json()[0]["valid"])
                for _ in range(10):
                    if not socket.receive_json()["trains"][0]["valid"]:
                        break
                else:
                    self.fail("WebSocket did not publish stale position")

    def test_demo_positions_use_loop_centre(self):
        arc = math.pi * 365
        checkpoints = [
            (0, (-547.5, 365)),
            (1095 + arc / 2, (912.5, 0)),
            (1095 + arc + 1095 / 2, (0, -365)),
            (2 * 1095 + 1.5 * arc, (-912.5, 0)),
        ]
        for distance, expected in checkpoints:
            x, y = demo_position(distance / 200)
            self.assertAlmostEqual(x, expected[0], places=6)
            self.assertAlmostEqual(y, expected[1], places=6)


if __name__ == "__main__":
    unittest.main()
