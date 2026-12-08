import copy
import queue
import threading
import time
import unittest
from collections import deque
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from acquisition import ToneEstimator, Window, capture, input_devices, make_batch, run, select_devices, select_windows
from positioning import Positioning
from server import create_app
from test_positioning import CONFIG, readings


RATE = 144000
FRAMES = 7200


class Microphone:
    def __init__(self, name, device_id, location=None):
        self.name = name
        self.id = device_id
        self.location = location


class AcquisitionTests(unittest.TestCase):
    def test_extracts_two_simultaneous_peak_amplitudes(self):
        t = np.arange(FRAMES) / RATE
        signal = 0.2 * np.cos(2 * np.pi * 20000 * t + 0.7)
        signal += 0.08 * np.cos(2 * np.pi * 21000 * t - 0.4)
        amplitudes = ToneEstimator(RATE, FRAMES, [20000, 21000]).amplitudes(signal)
        self.assertAlmostEqual(amplitudes[20000], 0.2, places=5)
        self.assertAlmostEqual(amplitudes[21000], 0.08, places=5)

    def test_rejects_unresolvable_frequencies_and_invalid_samples(self):
        with self.assertRaises(ValueError):
            ToneEstimator(40000, 2000, [20000])
        with self.assertRaises(ValueError):
            ToneEstimator(RATE, FRAMES, [20000, 20020])
        estimator = ToneEstimator(RATE, FRAMES, [20000])
        with self.assertRaises(ValueError):
            estimator.amplitudes(np.full(FRAMES, float("nan")))

    def test_exact_device_matching_rejects_ambiguous_or_duplicate_devices(self):
        receivers = [{"id": "rx_1", "audio_device": "one"}, {"id": "rx_2", "audio_device": "two"}]
        self.assertEqual(select_devices(receivers, [Microphone("one", "1"), Microphone("two", "2")]), {"rx_1": "1", "rx_2": "2"})
        with self.assertRaises(ValueError):
            select_devices(receivers, [Microphone("one", "1"), Microphone("one", "2")])
        with self.assertRaises(ValueError):
            select_devices(receivers, [Microphone("one", "1"), Microphone("two", "1")])

    def test_selects_devices_by_location_regardless_of_name_or_order(self):
        receivers = [{"id": "rx_1", "audio_location": "port1"}, {"id": "rx_2", "audio_location": "port2"}]
        microphones = [Microphone("same name", 5, "port2"), Microphone("same name", 3, "port1")]
        self.assertEqual(select_devices(receivers, microphones), {"rx_1": 3, "rx_2": 5})
        with self.assertRaisesRegex(ValueError, "found 0"):
            select_devices(receivers, microphones[:1])
        with self.assertRaisesRegex(ValueError, "found 2"):
            select_devices(receivers, microphones + [Microphone("renamed", 7, "port1")])
        with self.assertRaisesRegex(ValueError, "same audio device"):
            select_devices(receivers, [Microphone("a", 3, "port1"), Microphone("b", 3, "port2")])
        with self.assertRaisesRegex(ValueError, "exactly one"):
            select_devices([{"id": "rx_1", "audio_location": "port1", "audio_device": "same name"}], microphones)

    def test_windows_uses_wasapi_inputs_only(self):
        hosts = [{"name": "MME"}, {"name": "Windows WASAPI"}]
        devices = [
            {"name": "mic", "hostapi": 0, "max_input_channels": 1},
            {"name": "mic", "hostapi": 1, "max_input_channels": 2},
            {"name": "speaker", "hostapi": 1, "max_input_channels": 0},
        ]
        with patch("acquisition.platform.system", return_value="Windows"), \
             patch("acquisition.sd.query_hostapis", return_value=hosts), \
             patch("acquisition.sd.query_devices", return_value=devices), \
             patch("acquisition.wasapi_endpoint_id", return_value="endpoint") as endpoint, \
             patch("acquisition.windows_device_locations", return_value={"endpoint": "port1"}):
            found = input_devices()
        endpoint.assert_called_once_with(1)
        self.assertEqual([(device.name, device.id, device.location) for device in found], [("mic", 1, "port1")])

    def test_selects_fresh_matching_windows_without_reusing(self):
        first = Window(3, 9.95, 100.0, {20000: 0.2})
        second = Window(4, 9.96, 100.01, {20000: 0.3})
        histories = {"rx_1": [first], "rx_2": [second]}
        selected = select_windows(histories, {}, 10.0, 0.025)
        self.assertEqual(selected, {"rx_1": first, "rx_2": second})
        self.assertEqual(make_batch(selected)["timestamp"], 100.0)
        self.assertIsNone(select_windows(histories, {"rx_1": 3}, 10.0, 0.025))
        self.assertIsNone(select_windows(histories, {}, 10.2, 0.025))
        self.assertIsNone(select_windows(histories, {}, 10.0, 0.005))

    def test_clipped_window_is_not_published(self):
        stop, lock, failures = threading.Event(), threading.Lock(), queue.Queue()
        histories = {"rx_1": deque()}
        estimator = ToneEstimator(RATE, FRAMES, [20000])

        class Recorder:
            read_available = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, numframes):
                if not hasattr(self, "seen_clip"):
                    self.seen_clip = True
                    return np.ones((numframes, 1)), False
                time.sleep(0.03)
                if hasattr(self, "seen_clean"):
                    stop.set()
                self.seen_clean = True
                return np.zeros((numframes, 1)), False

        with patch("acquisition.sd.InputStream", return_value=Recorder()):
            capture("rx_1", "1", RATE, estimator, histories, lock, threading.Barrier(1), stop, failures)
        self.assertTrue(failures.empty())
        self.assertEqual(len(histories["rx_1"]), 1)
        self.assertEqual(histories["rx_1"][0].amplitudes[20000], 0)

    def test_input_overflow_stops_capture_without_publishing(self):
        stop, lock, failures = threading.Event(), threading.Lock(), queue.Queue()
        histories = {"rx_1": deque()}
        estimator = ToneEstimator(RATE, FRAMES, [20000])

        class Recorder:
            read_available = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, numframes):
                return np.zeros((numframes, 1)), True

        with patch("acquisition.sd.InputStream", return_value=Recorder()), \
             self.assertLogs("acquisition", level="ERROR"):
            capture("rx_1", "1", RATE, estimator, histories, lock, threading.Barrier(1), stop, failures)
        self.assertTrue(stop.is_set())
        self.assertIn("overflow", str(failures.get_nowait()[1]))
        self.assertFalse(histories["rx_1"])

    def test_strict_capture_rejects_clipped_or_stale_windows(self):
        estimator = ToneEstimator(RATE, FRAMES, [20000])
        for stale in (False, True):
            with self.subTest(stale=stale):
                stop, lock, failures = threading.Event(), threading.Lock(), queue.Queue()
                histories = {"rx_1": deque()}

                class Recorder:
                    read_available = 20000 if stale else 0

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        return False

                    def read(self, numframes):
                        return np.ones((numframes, 1)), False

                with patch("acquisition.sd.InputStream", return_value=Recorder()), \
                     self.assertLogs("acquisition", level="ERROR"):
                    capture("rx_1", "1", RATE, estimator, histories, lock, threading.Barrier(1),
                            stop, failures, fail_on_discard=True)
                self.assertIn("buffered" if stale else "clipped", str(failures.get_nowait()[1]))
                self.assertFalse(histories["rx_1"])

    def test_capture_uses_overlapping_windows(self):
        stop, lock, failures = threading.Event(), threading.Lock(), queue.Queue()
        histories = {"rx_1": deque()}
        estimator = ToneEstimator(RATE, FRAMES, [20000])
        samples = 0.2 * np.cos(2 * np.pi * 20000 * np.arange(FRAMES * 2) / RATE)

        class Recorder:
            read_available = 0

            def __enter__(self):
                self.offset = 0
                return self

            def __exit__(self, *args):
                return False

            def read(self, numframes):
                time.sleep(0.02)
                chunk = samples[self.offset:self.offset + numframes]
                self.offset += numframes
                if self.offset == len(samples):
                    stop.set()
                return chunk.reshape(numframes, 1), False

        with patch("acquisition.sd.InputStream", return_value=Recorder()):
            capture("rx_1", "1", RATE, estimator, histories, lock, threading.Barrier(1), stop, failures)
        self.assertTrue(failures.empty())
        self.assertEqual(len(histories["rx_1"]), 3)
        for window in histories["rx_1"]:
            self.assertAlmostEqual(window.amplitudes[20000], 0.2, places=5)

    def test_bursty_reads_are_kept_but_stale_backlog_is_dropped(self):
        stop, lock, failures = threading.Event(), threading.Lock(), queue.Queue()
        histories = {"rx_1": deque()}
        estimator = ToneEstimator(RATE, FRAMES, [20000])

        class Recorder:
            def __enter__(self):
                self.index = 0
                return self

            def __exit__(self, *args):
                return False

            def read(self, numframes):
                self.index += 1
                if self.index == 6:
                    stop.set()
                return np.zeros((numframes, 1)), False

            @property
            def read_available(self):
                return [0, 1200, 0, 20000, 0, 0][self.index - 1]

        times = [10.0, 10.05, 10.051, 10.076, 10.101, 10.126]
        with patch("acquisition.sd.InputStream", return_value=Recorder()), \
             patch("acquisition.time.monotonic", side_effect=times), \
             patch("acquisition.time.time", side_effect=times), \
             self.assertLogs("acquisition", level="WARNING") as logs:
            capture("rx_1", "1", RATE, estimator, histories, lock, threading.Barrier(1), stop, failures)
        self.assertTrue(failures.empty())
        self.assertEqual(len(histories["rx_1"]), 3)
        self.assertAlmostEqual(histories["rx_1"][0].midpoint, 10.05 - 1200 / RATE - 0.025)
        self.assertAlmostEqual(histories["rx_1"][1].midpoint, 10.051 - 0.025)
        self.assertAlmostEqual(histories["rx_1"][2].midpoint, 10.126 - 0.025)
        self.assertEqual(len(logs.output), 1)

    def test_synthetic_audio_reaches_position_api(self):
        estimator = ToneEstimator(RATE, FRAMES, [20000, 21000])
        train1 = readings(-612.5, -35)
        train2 = readings(-212.5, 235, 21000)
        t = np.arange(FRAMES) / RATE
        windows = {}
        for first, second in zip(train1, train2):
            samples = first.voltage * np.cos(2 * np.pi * 20000 * t + 0.2)
            samples += second.voltage * np.cos(2 * np.pi * 21000 * t - 0.3)
            windows[first.receiver_id] = Window(0, time.monotonic(), time.time(), estimator.amplitudes(samples))
        with TestClient(create_app(Positioning(CONFIG))) as client:
            response = client.post("/api/measurements", json=make_batch(windows))
            self.assertEqual(response.status_code, 200)
            for train, expected in zip(response.json()["trains"], [(-612.5, -35), (-212.5, 235)]):
                self.assertTrue(train["valid"])
                self.assertAlmostEqual(train["x"], expected[0], delta=0.1)
                self.assertAlmostEqual(train["y"], expected[1], delta=0.1)
            with client.websocket_connect("/ws") as socket:
                self.assertTrue(all(train["valid"] for train in socket.receive_json()["trains"]))

    def test_concurrent_capture_publishes_repeated_snapshots(self):
        config = copy.deepcopy(CONFIG)
        config["acquisition"] = {"sample_rate_hz": RATE, "window_ms": 50, "max_skew_ms": 25}
        train1, train2 = readings(-612.5, -35), readings(-212.5, 235, 21000)
        t = np.arange(FRAMES) / RATE
        microphones = []
        signals = {}
        for receiver, first, second in zip(config["receivers"], train1, train2):
            receiver["audio_device"] = receiver["id"]
            signal = first.voltage * np.cos(2 * np.pi * 20000 * t)
            signal += second.voltage * np.cos(2 * np.pi * 21000 * t)
            microphones.append(Microphone(receiver["id"], receiver["id"]))
            signals[receiver["id"]] = signal

        def fake_stream(device, **kwargs):
            class Recorder:
                read_available = 0

                def __enter__(self):
                    self.count = 0
                    return self

                def __exit__(self, *args):
                    return False

                def read(self, numframes):
                    self.count += 1
                    if self.count > 200:
                        raise RuntimeError("Timed out waiting for acquisition batches")
                    time.sleep(0.025)
                    start = ((self.count - 1) * numframes) % FRAMES
                    return signals[device][start:start + numframes].reshape(numframes, 1), False

            return Recorder()

        published = []

        def fake_post(url, batch):
            published.append((time.monotonic(), batch))
            if len(published) == 11:
                raise KeyboardInterrupt

        with patch("acquisition.input_devices", return_value=microphones), patch("acquisition.sd.InputStream", side_effect=fake_stream), patch("acquisition.post_batch", side_effect=fake_post):
            with self.assertRaises(KeyboardInterrupt):
                run(config, "http://localhost:8000")
        self.assertEqual(len(published[-1][1]["measurements"]), 8)
        self.assertLess(published[-1][0] - published[0][0], 1.4)


if __name__ == "__main__":
    unittest.main()
