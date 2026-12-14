import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import plot_sig_strength
from test_get_config import CONFIG
from acquisition import Window  # pyright: ignore[reportMissingImports]


def fake_windows():
    return "start", {
        f"rx_{i}": [Window(n, 100 + i * 0.001 + n * 0.025, 0, {20000: 0.1 * i, 21000: 0.01 * n})
                    for n in range(4)]
        for i in range(1, 5)
    }


class SignalStrengthTests(unittest.TestCase):
    def test_collects_selected_frequency_for_every_receiver_from_common_origin(self):
        with patch("plot_sig_strength.capture_windows", return_value=fake_windows()) as capture:
            series = plot_sig_strength.collect(CONFIG, 21000)
        capture.assert_called_once_with(CONFIG, 60)
        self.assertEqual(list(series), ["rx_1", "rx_2", "rx_3", "rx_4"])
        times, amplitudes = series["rx_1"]
        self.assertAlmostEqual(times[0], 0)
        self.assertAlmostEqual(series["rx_4"][0][0], 0.003)
        self.assertEqual(amplitudes, [0.0, 0.01, 0.02, 0.03])

    def test_all_receivers_share_one_plot(self):
        with patch("plot_sig_strength.capture_windows", return_value=fake_windows()):
            series = plot_sig_strength.collect(CONFIG, 20000)
        figure = plot_sig_strength.plot_signals(series, "train_1")
        try:
            self.assertEqual(len(figure.axes), 1)
            self.assertEqual([line.get_label() for line in figure.axes[0].lines],
                             ["rx_1", "rx_2", "rx_3", "rx_4"])
        finally:
            plt.close(figure)

    def test_train_selection(self):
        config = {"trains": [{"id": "a", "frequency": 1, "enabled": False}, {"id": "b", "frequency": 2}]}
        self.assertEqual(plot_sig_strength.select_train(config, None)["id"], "b")
        self.assertEqual(plot_sig_strength.select_train(config, "a")["id"], "a")
        with self.assertRaisesRegex(ValueError, "Unknown train"):
            plot_sig_strength.select_train(config, "c")

    def test_cli_saves_plot_without_changing_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            output = Path(directory) / "signal.png"
            config_path.write_text(json.dumps(CONFIG), encoding="utf-8")
            original = config_path.read_bytes()
            args = ["plot_sig_strength.py", "--config", str(config_path), "--save", str(output)]
            with patch("sys.argv", args), \
                 patch("plot_sig_strength.capture_windows", return_value=fake_windows()):
                plot_sig_strength.main()
            self.assertTrue(output.read_bytes().startswith(b"\x89PNG"))
            self.assertEqual(config_path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
