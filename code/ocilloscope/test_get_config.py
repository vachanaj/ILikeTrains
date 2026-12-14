import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np

import Get_config
from acquisition import AudioDevice, Window  # pyright: ignore[reportMissingImports]


CONFIG = {
    "receivers": [
        {"id": f"rx_{i}", "audio_device": f"device_{i}", "x": (i - 1) * 3, "y": (i - 1) * 4}
        for i in range(1, 5)
    ],
    "trains": [
        {"id": "train_1", "frequency": 20000},
        {"id": "train_2", "frequency": 21000},
    ],
    "acquisition": {"sample_rate_hz": 48000, "window_ms": 50, "max_skew_ms": 25},
}
DEVICES = [AudioDevice(f"device_{i}", i) for i in range(1, 5)]


class CalibrationTests(unittest.TestCase):
    def test_averages_each_receiver_at_selected_frequency(self):
        def fake_stream(device, samplerate, **kwargs):
            class Recorder:
                read_available = 0

                def __enter__(self):
                    self.offset = 0
                    return self

                def __exit__(self, *args):
                    return False

                def read(self, numframes):
                    time.sleep(numframes / samplerate)
                    t = np.arange(self.offset, self.offset + numframes) / samplerate
                    self.offset += numframes
                    samples = device * 0.05 * np.cos(2 * np.pi * 20000 * t)
                    samples += 0.03 * np.cos(2 * np.pi * 21000 * t)
                    return samples.reshape(numframes, 1), False

            return Recorder()

        with patch("Get_config.input_devices", return_value=DEVICES), \
             patch("acquisition.sd.InputStream", side_effect=fake_stream):
            _, readings = Get_config.measure(CONFIG, 20000, 0.6)
        for i in range(1, 5):
            self.assertAlmostEqual(readings[f"rx_{i}"]["voltage"], i * 0.05, places=4)
            self.assertGreaterEqual(readings[f"rx_{i}"]["windows"], 19)

    def test_failed_receiver_aborts_measurement(self):
        def fail_capture(receiver_id, device_id, sample_rate, estimator, histories, lock, barrier, stop, failures):
            failures.put((receiver_id, RuntimeError("device failed")))
            stop.set()
            barrier.abort()

        with patch("Get_config.input_devices", return_value=DEVICES), \
             patch("Get_config.capture", side_effect=fail_capture):
            with self.assertRaisesRegex(RuntimeError, "capture failed"):
                Get_config.measure(CONFIG, 20000, 0.5)

    def test_incomplete_measurement_is_rejected(self):
        def partial_capture(receiver_id, device_id, sample_rate, estimator, histories, lock, barrier, stop, failures):
            barrier.wait()
            with lock:
                histories[receiver_id].append(Window(0, time.monotonic(), time.time(), {20000: 0.1}))
            stop.wait()

        with patch("Get_config.input_devices", return_value=DEVICES), \
             patch("Get_config.capture", side_effect=partial_capture):
            with self.assertRaisesRegex(RuntimeError, "insufficient valid audio"):
                Get_config.measure(CONFIG, 20000, 0.3)

    def test_duplicate_receiver_coordinates_require_confirmation(self):
        config = {**CONFIG, "receivers": [{**receiver, "x": 0, "y": 0} for receiver in CONFIG["receivers"]]}
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            args = ["Get_config.py", "--config", str(config_path)]
            with patch("sys.argv", args), patch("builtins.input", return_value=""), \
                 patch("Get_config.input_devices", return_value=DEVICES):
                with self.assertRaisesRegex(ValueError, "actual receiver positions"):
                    Get_config.main()

    def test_invalid_receiver_coordinates_are_rejected_before_capture(self):
        for value in (None, float("nan"), True, "3"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                config = {**CONFIG, "receivers": [{**receiver} for receiver in CONFIG["receivers"]]}
                config["receivers"][0]["x"] = value
                config_path = Path(directory) / "config.json"
                config_path.write_text(json.dumps(config), encoding="utf-8")
                with patch("sys.argv", ["Get_config.py", "--config", str(config_path)]), \
                     patch("Get_config.input_devices") as input_devices:
                    with self.assertRaisesRegex(ValueError, "rx_1.*finite numeric x and y"):
                        Get_config.main()
                    input_devices.assert_not_called()

    def test_interactive_runs_append_points_without_changing_config(self):
        readings = {f"rx_{i}": {"voltage": i * 0.1, "windows": 350} for i in range(1, 5)}
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            output_path = Path(directory) / "measurements.jsonl"
            config_path.write_text(json.dumps(CONFIG), encoding="utf-8")
            original = config_path.read_text(encoding="utf-8")
            inputs = ["train_1", "3", "4", "", "train_2", "6", "8", "", "q"]
            args = ["Get_config.py", "--config", str(config_path), "--output", str(output_path)]
            with patch("sys.argv", args), patch("builtins.input", side_effect=inputs), \
                 patch("Get_config.input_devices", return_value=DEVICES), \
                 patch("Get_config.measure", return_value=("2026-01-01T00:00:00+00:00", readings)):
                Get_config.main()
            records = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(records), 2)
            self.assertEqual(records[0]["receivers"]["rx_1"]["distance_mm"], 5)
            self.assertEqual(records[0]["receivers"]["rx_2"]["distance_mm"], 0)
            self.assertEqual(records[0]["receivers"]["rx_2"]["x_mm"], 3)
            self.assertEqual(records[0]["receivers"]["rx_2"]["y_mm"], 4)
            self.assertEqual(records[1]["train_id"], "train_2")
            self.assertEqual(records[1]["receivers"]["rx_1"]["voltage"], 0.1)
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)

    def test_enter_repeats_latest_saved_train_and_coordinates(self):
        readings = {f"rx_{i}": {"voltage": i * 0.1, "windows": 350} for i in range(1, 5)}
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            output_path = Path(directory) / "measurements.jsonl"
            config_path.write_text(json.dumps(CONFIG), encoding="utf-8")
            inputs = ["", "train_1", "3", "4", "", "", "", "train_2", "6", "8", "", "", "", "q"]
            args = ["Get_config.py", "--config", str(config_path), "--output", str(output_path)]
            with patch("sys.argv", args), patch("builtins.input", side_effect=inputs) as prompts, \
                 patch("Get_config.input_devices", return_value=DEVICES), \
                 patch("Get_config.measure", return_value=("2026-01-01T00:00:00+00:00", readings)) as measure:
                Get_config.main()
            records = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(
                [(record["train_id"], record["train_position_mm"]) for record in records],
                [("train_1", {"x": 3, "y": 4})] * 2 + [("train_2", {"x": 6, "y": 8})] * 2,
            )
            self.assertEqual([call.args[1] for call in measure.call_args_list], [20000, 20000, 21000, 21000])
            self.assertTrue(any("Enter repeats train_2 at 6, 8" in call.args[0] for call in prompts.call_args_list))

    def test_record_preserves_configured_audio_location(self):
        config = {**CONFIG, "receivers": [{"id": "rx_1", "audio_location": "port1"}]}
        record = Get_config.make_record(
            config, config["trains"][0], (0, 0), {"rx_1": (0, 0)},
            "2026-01-01T00:00:00+00:00", 1, {"rx_1": {"voltage": 0.2, "windows": 10}},
        )
        self.assertEqual(record["receivers"]["rx_1"]["audio_location"], "port1")
        self.assertNotIn("audio_device", record["receivers"]["rx_1"])


if __name__ == "__main__":
    unittest.main()
