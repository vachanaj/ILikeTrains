import contextlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np

import get_noicefloor
from test_get_config import CONFIG, DEVICES
from acquisition import Window  # pyright: ignore[reportMissingImports]


class NoiseFloorTests(unittest.TestCase):
    def test_selects_largest_value_across_windows_and_frequencies(self):
        windows = {
            "rx_1": [Window(0, 1, 1, {20000: 0.12, 21000: 0.4}),
                     Window(1, 2, 2, {20000: 0.31, 21000: 0.1})],
            "rx_2": [Window(0, 1, 1, {20000: 0.05, 21000: 0.02}),
                     Window(1, 2, 2, {20000: 0.09, 21000: 0.03})],
        }
        with patch("get_noicefloor.capture_windows", return_value=("time", windows)) as capture:
            result = get_noicefloor.measure_noise(CONFIG)
        capture.assert_called_once_with(CONFIG, 30, fail_on_discard=True)
        self.assertEqual(result, {"rx_1": (0.4, 21000), "rx_2": (0.09, 20000)})

    def test_concurrent_capture_measures_both_tones_per_receiver(self):
        def fake_stream(device, samplerate, **kwargs):
            class Recorder:
                read_available = 0

                def __enter__(self):
                    self.offset = 0
                    self.next_read = time.monotonic()
                    return self

                def __exit__(self, *args):
                    return False

                def read(self, numframes):
                    self.next_read += numframes / samplerate
                    time.sleep(max(0, self.next_read - time.monotonic()))
                    t = np.arange(self.offset, self.offset + numframes) / samplerate
                    self.offset += numframes
                    signal = 0.02 * device * np.cos(2 * np.pi * 20000 * t)
                    signal += 0.04 * device * np.cos(2 * np.pi * 21000 * t)
                    return signal.reshape(numframes, 1), False

            return Recorder()

        with patch("Get_config.input_devices", return_value=DEVICES), \
             patch("acquisition.sd.InputStream", side_effect=fake_stream):
            result = get_noicefloor.measure_noise(CONFIG, duration=1.5)
        for i in range(1, 5):
            amplitude, frequency = result[f"rx_{i}"]
            self.assertEqual(frequency, 21000)
            self.assertAlmostEqual(amplitude, 0.04 * i, places=4)

    def test_incomplete_capture_is_rejected(self):
        def partial_capture(receiver_id, device_id, sample_rate, estimator, histories, lock,
                            barrier, stop, failures, fail_on_discard=False):
            barrier.wait()
            with lock:
                histories[receiver_id].append(
                    Window(0, time.monotonic(), time.time(), {20000: 0.1, 21000: 0.2})
                )
            stop.wait()

        with patch("Get_config.input_devices", return_value=DEVICES), \
             patch("Get_config.capture", side_effect=partial_capture):
            with self.assertRaisesRegex(RuntimeError, "insufficient valid audio"):
                get_noicefloor.measure_noise(CONFIG, duration=0.3)

    def test_capture_failure_is_reported(self):
        def fail_capture(receiver_id, device_id, sample_rate, estimator, histories, lock,
                         barrier, stop, failures, fail_on_discard=False):
            failures.put((receiver_id, RuntimeError("clipped audio")))
            stop.set()
            barrier.abort()

        with patch("Get_config.input_devices", return_value=DEVICES), \
             patch("Get_config.capture", side_effect=fail_capture):
            with self.assertRaisesRegex(RuntimeError, "capture failed") as raised:
                get_noicefloor.measure_noise(CONFIG, duration=0.3)
        self.assertIn("clipped audio", str(raised.exception.__cause__))

    def test_cli_prints_results_without_changing_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            original = json.dumps(CONFIG)
            config_path.write_text(original, encoding="utf-8")
            output = io.StringIO()
            with patch("sys.argv", ["get_noicefloor.py", "--config", str(config_path)]), \
                 patch("builtins.input", return_value=""), \
                 patch("get_noicefloor.measure_noise", return_value={"rx_1": (0.123456789123, 21000)}), \
                 contextlib.redirect_stdout(output):
                get_noicefloor.main()
            self.assertIn('"noise_floor_voltage": 0.123456789123', output.getvalue())
            self.assertIn("21000 Hz", output.getvalue())
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
