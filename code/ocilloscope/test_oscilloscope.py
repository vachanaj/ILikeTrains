import importlib.machinery
import importlib.util
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

path = Path(__file__).with_name("Ocilloscope")
loader = importlib.machinery.SourceFileLoader("oscilloscope", str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
oscilloscope = importlib.util.module_from_spec(spec)
loader.exec_module(oscilloscope)
from acquisition import AudioDevice  # pyright: ignore[reportMissingImports]


class OscilloscopeTests(unittest.TestCase):
    def test_fft_reports_normalized_peak_amplitude(self):
        samples = 0.3 * np.cos(2 * np.pi * 20000 * np.arange(2400) / 48000)
        amplitudes = oscilloscope.spectrum(samples, np.hanning(len(samples)))
        self.assertAlmostEqual(amplitudes[1000], 0.3, places=5)

    def test_callback_reports_audio_errors_and_does_not_publish_bad_data(self):
        snapshots, failures, stopped = {}, queue.Queue(), threading.Event()
        callback = oscilloscope.make_callback("rx_1", 4, snapshots, threading.Lock(), failures, stopped, None)
        callback(np.zeros((3, 1)), 3, None, None)
        self.assertTrue(stopped.is_set())
        self.assertIn("invalid audio data", str(failures.get_nowait()[1]))
        self.assertFalse(snapshots)

    def test_optional_bandpass_filters_each_receiver_signal(self):
        samples = np.arange(2400) / 48000
        samples = 0.1 * np.cos(2 * np.pi * 20000 * samples) + 0.2 * np.cos(2 * np.pi * 5000 * samples)
        sos = oscilloscope.butter(4, [18000, 22000], btype="bandpass", fs=48000, output="sos")
        snapshots, failures, stopped = {}, queue.Queue(), threading.Event()
        callback = oscilloscope.make_callback("rx_1", len(samples), snapshots, threading.Lock(), failures, stopped, sos)
        callback(samples.reshape(-1, 1), len(samples), None, None)
        amplitudes = oscilloscope.spectrum(snapshots["rx_1"][0], np.hanning(len(samples)))
        self.assertGreater(amplitudes[1000], 0.09)
        self.assertLess(amplitudes[250], 0.002)
        self.assertTrue(failures.empty())

    def test_configured_locations_open_and_plot_each_receiver(self):
        config = {
            "receivers": [
                {"id": "rx_1", "audio_location": "port1"},
                {"id": "rx_2", "audio_location": "port2"},
                {"id": "rx_3", "audio_location": "port3"},
                {"id": "rx_4", "audio_location": "port4"},
            ],
            "trains": [{"frequency": 20000}],
            "acquisition": {"sample_rate_hz": 48000, "window_ms": 50, "max_skew_ms": 25},
        }
        devices = [
            AudioDevice("same name", 7, "port2"), AudioDevice("same name", 3, "port1"),
            AudioDevice("same name", 9, "port4"), AudioDevice("same name", 5, "port3"),
        ]
        opened = []
        timers = []
        figures = []

        class FakeStream:
            def __init__(self, **kwargs):
                self.options = kwargs
                opened.append(self)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class FakeTimer:
            def add_callback(self, callback):
                self.callback = callback

            def start(self):
                pass

            def stop(self):
                pass

        def fake_timer(canvas, interval):
            timer = FakeTimer()
            timers.append(timer)
            return timer

        def fake_show():
            for index, stream in enumerate(opened, 1):
                samples = index * 0.1 * np.cos(2 * np.pi * 20000 * np.arange(2400) / 48000)
                stream.options["callback"](samples.reshape(-1, 1), len(samples), None, None)
            timers[0].callback()
            figure = plt.gcf()
            figure.canvas.draw()
            figures.append(figure)
            for index, fft_axis in enumerate((figure.axes[1], figure.axes[3], figure.axes[5], figure.axes[7]), 1):
                self.assertAlmostEqual(np.max(fft_axis.lines[0].get_ydata()), index * 0.1, places=5)

        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            with patch("sys.argv", ["Ocilloscope", "--config", str(config_path)]), \
                 patch.object(oscilloscope, "input_devices", return_value=devices), \
                 patch.object(oscilloscope.sd, "InputStream", side_effect=FakeStream), \
                 patch("matplotlib.backend_bases.FigureCanvasBase.new_timer", fake_timer), \
                 patch.object(oscilloscope.plt, "show", side_effect=fake_show):
                oscilloscope.main()
        self.assertEqual([stream.options["device"] for stream in opened], [3, 7, 5, 9])
        self.assertEqual([stream.options["samplerate"] for stream in opened], [48000] * 4)
        self.assertEqual(len(figures), 1)


if __name__ == "__main__":
    unittest.main()
