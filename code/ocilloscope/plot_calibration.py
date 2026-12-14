"""Plot calibration measurements and diagnostic inverse-cube fit residuals."""

import argparse
import json
import math
from pathlib import Path
import sys

import matplotlib.pyplot as plt
import numpy as np

TRAIN_INTERFACE = Path(__file__).resolve().parent.parent / "Train_interface"
sys.path.insert(0, str(TRAIN_INTERFACE))

from positioning import Calibration  # pyright: ignore[reportMissingImports]


def load_measurements(path):
    with path.open(encoding="utf-8-sig") as file:
        if path.suffix.lower() == ".jsonl":
            records = []
            skipped = 0
            for line_number, line in enumerate(file, 1):
                if line.lstrip().startswith("//"):
                    skipped += 1
                    continue
                if line.strip():
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        raise ValueError(f"{path}: invalid JSON on line {line_number}: {exc.msg}") from exc
            if skipped:
                print(f"Skipped {skipped} commented measurement line(s) in {path}.", file=sys.stderr)
        else:
            data = json.load(file)
            records = data if isinstance(data, list) else [data]
    if not records:
        raise ValueError(f"{path}: no calibration measurements found")
    return records


def group_measurements(records):
    groups = {}
    settings = set()
    for index, record in enumerate(records, 1):
        if not isinstance(record, dict):
            raise ValueError(f"Measurement {index}: expected an object")
        train = record.get("train_id")
        frequency = record.get("frequency_hz")
        receivers = record.get("receivers")
        if not isinstance(train, str) or not train or isinstance(frequency, bool) or not isinstance(frequency, int) or frequency <= 0:
            raise ValueError(f"Measurement {index}: invalid train ID or frequency")
        if record.get("amplitude_unit") != "normalized_peak":
            raise ValueError(f"Measurement {index}: expected normalized_peak amplitudes")
        if not isinstance(receivers, dict) or not receivers:
            raise ValueError(f"Measurement {index}: no receiver readings")
        settings.add((record.get("sample_rate_hz"), record.get("window_ms")))
        for receiver, reading in receivers.items():
            if not isinstance(receiver, str) or not receiver or not isinstance(reading, dict):
                raise ValueError(f"Measurement {index}: invalid receiver reading")
            distance, voltage = reading.get("distance_mm"), reading.get("voltage")
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
                   for v in (distance, voltage)):
                raise ValueError(f"Measurement {index}, {receiver}: distance and voltage must be finite non-negative numbers")
            groups.setdefault((train, frequency, receiver), []).append((distance, voltage))
    if len(settings) > 1:
        print("Warning: measurements use different sample rates or window lengths; compare them cautiously.", file=sys.stderr)
    return groups


def fit_measurements(points, height, label):
    calibration = {
        "height_mm": height,
        "points": [{"distance_mm": distance, "voltage": voltage} for distance, voltage in points],
    }
    return Calibration.fit(calibration, label)


def model_voltage(fit, distance):
    return fit.background + fit.gain * (fit.reference_radius / np.hypot(distance, fit.height)) ** 3


def plot_measurements(groups, config):
    trains = {train["id"]: train for train in config["trains"]}
    train_frequencies = sorted({(train, frequency) for train, frequency, _ in groups})
    receivers = sorted({receiver for _, _, receiver in groups})
    colors = {receiver: f"C{index % 10}" for index, receiver in enumerate(receivers)}
    figure, axes = plt.subplots(len(train_frequencies), 2, figsize=(12, max(4, 4 * len(train_frequencies))),
                                squeeze=False, layout="constrained")
    for row, (train_id, frequency) in enumerate(train_frequencies):
        scatter, residual_plot = axes[row]
        scatter.set_title(f"{train_id} ({frequency} Hz)")
        scatter.set_xlabel("Distance (mm)")
        scatter.set_ylabel("Normalized peak amplitude")
        scatter.grid(True, alpha=0.3)
        residual_plot.set_title("In-sample voltage residuals")
        residual_plot.set_xlabel("Distance (mm)")
        residual_plot.set_ylabel("Measured - fitted amplitude")
        residual_plot.grid(True, alpha=0.3)
        missing_fits = []
        fitted = False
        for receiver_id in receivers:
            points = groups.get((train_id, frequency, receiver_id))
            if points is None:
                continue
            distances = np.array([point[0] for point in points])
            voltages = np.array([point[1] for point in points])
            label = f"{train_id} / {receiver_id} ({frequency} Hz)"
            color = colors[receiver_id]
            scatter.scatter(distances, voltages, s=28, alpha=0.75, color=color, label=receiver_id)
            try:
                height = trains[train_id]["calibration"][receiver_id]["height_mm"]
                fit = fit_measurements(points, height, label)
            except (KeyError, TypeError, ValueError) as exc:
                print(f"Warning: Fit unavailable for {label}: {exc}", file=sys.stderr)
                missing_fits.append(receiver_id)
            else:
                curve_distances = np.linspace(min(distances), max(distances), 300)
                scatter.plot(curve_distances, model_voltage(fit, curve_distances), color=color, linestyle="--")
                residuals = voltages - model_voltage(fit, distances)
                rms = float(np.sqrt(np.mean(residuals ** 2)))
                residual_plot.scatter(distances, residuals, s=28, alpha=0.75,
                                      color=color, label=f"{receiver_id}: RMS {rms:.3g}")
                fitted = True
        scatter.legend(title="Receiver (dashed = fit)")
        if fitted:
            residual_plot.axhline(0, color="black", linewidth=1)
            residual_plot.legend(title="In-sample")
        else:
            residual_plot.set_xticks([])
            residual_plot.set_yticks([])
            residual_plot.grid(False)
        if missing_fits:
            residual_plot.text(0.02, 0.02, f"Fit unavailable: {', '.join(missing_fits)}\nSee console for details",
                               ha="left", va="bottom", transform=residual_plot.transAxes,
                               bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.85})
    if config.get("positioning_model", "inverse_cube") == "fingerprint":
        figure.suptitle("Inverse-cube fits are diagnostic only; positioning uses fingerprints")
    else:
        figure.suptitle("Calibration measurements (fit residuals are not independent accuracy)")
    return figure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", nargs="?", type=Path,
                        default=Path(__file__).with_name("calibration_measurements3.jsonl"),
                        help="Calibration JSON Lines file, or a JSON array of records")
    parser.add_argument("--config", type=Path, default=TRAIN_INTERFACE / "config.json",
                        help="Configuration containing each train/receiver height_mm")
    parser.add_argument("--save", type=Path, help="Save the plot to a file instead of opening a window")
    args = parser.parse_args()
    if args.save and args.save.resolve() in (args.measurements.resolve(), args.config.resolve()):
        parser.error("--save must not overwrite the measurements or configuration")
    groups = group_measurements(load_measurements(args.measurements))
    with args.config.open(encoding="utf-8") as file:
        config = json.load(file)
    figure = plot_measurements(groups, config)
    if args.save:
        figure.savefig(args.save, dpi=150)
        print(f"Saved plot to {args.save}")
    else:
        plt.show()
    plt.close(figure)


if __name__ == "__main__":
    main()