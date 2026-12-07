import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import plot_calibration


def record(distance, voltage, frequency=20000):
    return {
        "train_id": "train_1", "frequency_hz": frequency, "amplitude_unit": "normalized_peak",
        "sample_rate_hz": 48000, "window_ms": 50,
        "receivers": {"rx_1": {"distance_mm": distance, "voltage": voltage}},
    }


class PlotCalibrationTests(unittest.TestCase):
    def test_groups_by_frequency_and_preserves_repeated_measurements(self):
        groups = plot_calibration.group_measurements([
            record(10, 0.2), record(10, 0.3), record(20, 0.1, 21000),
        ])
        self.assertEqual(groups[("train_1", 20000, "rx_1")], [(10, 0.2), (10, 0.3)])
        self.assertEqual(groups[("train_1", 21000, "rx_1")], [(20, 0.1)])

    def test_invalid_measurement_and_json_line_are_reported(self):
        with self.assertRaisesRegex(ValueError, "distance and voltage"):
            plot_calibration.group_measurements([record(float("nan"), 0.2)])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "measurements.jsonl"
            path.write_text(json.dumps(record(10, 0.2)) + "\ninvalid\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "line 2"):
                plot_calibration.load_measurements(path)

    def test_commented_lines_are_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "measurements.jsonl"
            path.write_text("//" + json.dumps(record(10, 0.1)) + "\n"
                            + json.dumps(record(20, 0.2)) + "\n", encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                records = plot_calibration.load_measurements(path)
            self.assertEqual(records, [record(20, 0.2)])
            self.assertIn("Skipped 1", stderr.getvalue())

    def test_plot_fits_measurements_and_retains_unfittable_points(self):
        distances = [0, 10, 20]
        voltages = [0.03 + 0.8 * (10 / np.hypot(distance, 10)) ** 3 for distance in distances]
        groups = plot_calibration.group_measurements(
            [record(distance, voltage) for distance, voltage in zip(distances, voltages)]
            + [record(5, 0.1, 21000)]
        )
        config = {"trains": [{"id": "train_1", "calibration": {"rx_1": {"height_mm": 10}}}]}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            figure = plot_calibration.plot_measurements(groups, config)
        try:
            residuals = figure.axes[1].collections[0].get_offsets()[:, 1]
            np.testing.assert_allclose(residuals, 0, atol=1e-12)
            self.assertEqual(len(figure.axes[2].collections[0].get_offsets()), 1)
            self.assertIn("at least three distinct", stderr.getvalue())
        finally:
            plt.close(figure)

    def test_receivers_share_plots_and_keep_colors_across_frequencies(self):
        points = [(d, 0.03 + 0.8 * (10 / np.hypot(d, 10)) ** 3) for d in (0, 10, 20)]
        groups = {("train_1", 20000, f"rx_{i}"): points for i in range(1, 4)}
        groups[("train_1", 20000, "rx_4")] = [(10, 0.2)]
        groups[("train_1", 21000, "rx_2")] = points
        config = {"trains": [{"id": "train_1", "calibration": {
            f"rx_{i}": {"height_mm": 10} for i in range(1, 5)
        }}]}
        with contextlib.redirect_stderr(io.StringIO()):
            figure = plot_calibration.plot_measurements(groups, config)
        try:
            self.assertEqual(len(figure.axes), 4)
            scatter, residuals, next_scatter, _ = figure.axes
            self.assertEqual([item.get_label() for item in scatter.collections], ["rx_1", "rx_2", "rx_3", "rx_4"])
            self.assertEqual(len(scatter.lines), 3)
            self.assertEqual(len(residuals.collections), 3)
            np.testing.assert_array_equal(scatter.collections[1].get_facecolors(), next_scatter.collections[0].get_facecolors())
            np.testing.assert_array_equal(scatter.collections[1].get_facecolors(), residuals.collections[1].get_facecolors())
            self.assertIn("rx_4", residuals.texts[0].get_text())
        finally:
            plt.close(figure)

    def test_cli_saves_plot_without_modifying_input(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            measurements = directory / "measurements.json"
            config = directory / "config.json"
            output = directory / "calibration.png"
            records = [record(0, 0.8), record(10, 0.4), record(20, 0.1)]
            measurements.write_text(json.dumps(records), encoding="utf-8")
            config.write_text(json.dumps({"trains": [
                {"id": "train_1", "calibration": {"rx_1": {"height_mm": 10}}}
            ]}), encoding="utf-8")
            original = measurements.read_bytes()
            with patch("sys.argv", ["plot_calibration.py", str(measurements), "--config", str(config), "--save", str(output)]):
                plot_calibration.main()
            self.assertTrue(output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(measurements.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
