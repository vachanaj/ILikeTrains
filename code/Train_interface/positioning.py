"""Hardware-independent, calibration-based 2D positioning (millimetres)."""

from dataclasses import dataclass
import json
import logging
from math import hypot, isfinite, sqrt
import os
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares, nnls

logger = logging.getLogger(__name__)


def load_config(path):
    path = Path(path)
    with path.open(encoding="utf-8") as file:
        config = json.load(file)
    source = config.get("calibration_measurements")
    if source is None:
        return config
    if not isinstance(source, str) or not source.strip():
        raise ValueError("calibration_measurements must be a non-empty path")
    source_path = path.parent / source.replace("\\", os.sep)
    trains = {train["id"]: train for train in config["trains"]}
    for train in trains.values():
        if train.get("enabled", True):
            for calibration in train["calibration"].values():
                calibration["points"] = []
    with source_path.open(encoding="utf-8-sig") as file:
        for line_number, line in enumerate(file, 1):
            if not line.strip() or line.lstrip().startswith("//"):
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{source_path}: invalid JSON on line {line_number}: {exc.msg}") from exc
            label = f"{source_path}:{line_number}"
            if not isinstance(record, dict) or record.get("train_id") not in trains:
                raise ValueError(f"{label}: unknown or missing train_id")
            train = trains[record["train_id"]]
            if record.get("frequency_hz") != train["frequency"]:
                raise ValueError(f"{label}: frequency does not match {train['id']}")
            if not train.get("enabled", True):
                continue
            if record.get("amplitude_unit") != "normalized_peak":
                raise ValueError(f"{label}: expected normalized_peak amplitudes")
            readings = record.get("receivers")
            if not isinstance(readings, dict):
                raise ValueError(f"{label}: missing receiver readings")
            for receiver_id, calibration in train["calibration"].items():
                reading = readings.get(receiver_id)
                if not isinstance(reading, dict):
                    raise ValueError(f"{label}: missing reading for {receiver_id}")
                distance, voltage = reading.get("distance_mm"), reading.get("voltage")
                if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) or v < 0
                       for v in (distance, voltage)):
                    raise ValueError(f"{label}: {receiver_id} distance and voltage must be finite non-negative numbers")
                calibration["points"].append({"distance_mm": distance, "voltage": voltage})
    return config


def validate_noise_floor(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value < 0:
        raise ValueError(f"{label} noise_floor_voltage must be a finite non-negative number")
    return float(value)


@dataclass(frozen=True)
class Measurement:
    receiver_id: str
    frequency: int
    voltage: float


@dataclass(frozen=True)
class Calibration:
    height: float
    reference_radius: float
    gain: float
    background: float
    min_distance: float
    max_distance: float
    min_voltage: float
    max_voltage: float

    @classmethod
    def fit(cls, calibration, name):
        if not isinstance(calibration, dict):
            raise ValueError(f"{name}: calibration must contain height_mm and points")
        height = float(calibration["height_mm"])
        points = [(float(p["distance_mm"]), float(p["voltage"])) for p in calibration["points"]]
        if not isfinite(height) or height < 0:
            raise ValueError(f"{name}: height_mm must be non-negative and finite")
        if any(not isfinite(d) or not isfinite(v) or d < 0 or v < 0 for d, v in points):
            raise ValueError(f"{name}: distances and voltages must be finite and non-negative")
        distances = [point[0] for point in points]
        if len(set(distances)) < 3:
            raise ValueError(f"{name}: at least three distinct calibration distances are required")

        min_distance, max_distance = min(distances), max(distances)
        reference_radius = hypot(min_distance, height)
        if reference_radius == 0:
            raise ValueError(f"{name}: zero height and zero distance cannot be used together")
        factors = np.array([(reference_radius / hypot(d, height)) ** 3 for d in distances])
        design = np.column_stack((factors, np.ones(len(points))))
        if np.linalg.matrix_rank(design) < 2:
            raise ValueError(f"{name}: calibration distances cannot identify the model")
        coefficients, residual = nnls(design, np.array([point[1] for point in points]))
        gain, background = map(float, coefficients)
        min_voltage = background + gain * (reference_radius / hypot(max_distance, height)) ** 3
        max_voltage = background + gain
        if not all(map(isfinite, (gain, background, min_voltage, max_voltage))) or gain <= 0 or min_voltage <= background or min_voltage >= max_voltage:
            raise ValueError(f"{name}: calibration does not yield a usable decreasing inverse-cube fit")
        logger.info("%s: fit voltage RMS residual %.6g", name, residual / sqrt(len(points)))
        return cls(height, reference_radius, gain, background, min_distance, max_distance, min_voltage, max_voltage)

    def distance(self, voltage):
        tolerance = 1e-12 * self.max_voltage
        if not isfinite(voltage) or voltage < self.min_voltage - tolerance or voltage > self.max_voltage + tolerance:
            return None
        voltage = max(self.min_voltage, min(self.max_voltage, voltage))
        radius = self.reference_radius * (self.gain / (voltage - self.background)) ** (1 / 3)
        horizontal = sqrt(max(0.0, (radius - self.height) * (radius + self.height)))
        return max(self.min_distance, min(self.max_distance, horizontal))


class Positioning:
    def __init__(self, config: dict):
        self.receivers = {}
        self.receiver_noise_floors = {}
        for receiver in config["receivers"]:
            receiver_id = receiver["id"]
            x, y = float(receiver["x"]), float(receiver["y"])
            if not receiver_id or receiver_id in self.receivers or not all(map(isfinite, (x, y))):
                raise ValueError("Receiver IDs must be unique and coordinates finite")
            self.receivers[receiver_id] = (x, y)
            if "noise_floor_voltage" in receiver:
                self.receiver_noise_floors[receiver_id] = validate_noise_floor(
                    receiver["noise_floor_voltage"], receiver_id
                )

        default_noise_floor = validate_noise_floor(config.get("noise_floor_voltage", 0.0), "Global")
        self.trains = {}
        frequencies = set()
        for train in config["trains"]:
            train_id, frequency = train["id"], train["frequency"]
            if not train_id or train_id in self.trains or not isinstance(frequency, int) or frequency <= 0 or frequency in frequencies:
                raise ValueError("Train IDs and positive integer frequencies must be unique")
            enabled = train.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ValueError(f"{train_id}: enabled must be a boolean")
            frequencies.add(frequency)
            noise_floor = validate_noise_floor(train.get("noise_floor_voltage", default_noise_floor), train_id)
            curves = {}
            for receiver_id, calibration in train["calibration"].items():
                if receiver_id not in self.receivers:
                    raise ValueError(f"Unknown calibration receiver: {receiver_id}")
                if enabled:
                    curves[receiver_id] = Calibration.fit(calibration, f"{train_id}/{receiver_id}")
            if not enabled:
                logger.warning("%s: positioning disabled", train_id)
            self.trains[train_id] = {"frequency": frequency, "curves": curves, "color": train.get("color", "#38bdf8"), "noise_floor_voltage": noise_floor}
        if not self.trains:
            raise ValueError("At least one train is required")
        self.max_error = float(config.get("max_position_error_mm", 50))
        self.alpha = float(config.get("filter_alpha", 0.35))
        self.loss_scale = float(config.get("loss_scale_mm", 20))
        if not all(map(isfinite, (self.max_error, self.alpha, self.loss_scale))) or self.max_error <= 0 or not 0 < self.alpha <= 1 or self.loss_scale <= 0:
            raise ValueError("Invalid error threshold, filter alpha, or loss scale")
        self.last_valid = {}
        self.continuous = set()

    @staticmethod
    def distance(curve, voltage):
        return curve.distance(voltage)

    def update(self, measurements):
        measurements = list(measurements)
        seen = set()
        known_frequencies = {train["frequency"] for train in self.trains.values()}
        for measurement in measurements:
            key = (measurement.receiver_id, measurement.frequency)
            if measurement.receiver_id not in self.receivers or measurement.frequency not in known_frequencies:
                raise ValueError(f"Unknown receiver or frequency: {key}")
            if key in seen or not isfinite(measurement.voltage) or measurement.voltage < 0:
                raise ValueError(f"Duplicate or invalid measurement: {key}")
            seen.add(key)

        results = []
        for train_id, train in self.trains.items():
            positions, distances, strengths = [], [], []
            for measurement in measurements:
                curve = train["curves"].get(measurement.receiver_id)
                noise_floor = self.receiver_noise_floors.get(measurement.receiver_id, train["noise_floor_voltage"])
                if measurement.frequency != train["frequency"] or curve is None or measurement.voltage <= noise_floor:
                    continue
                distance = self.distance(curve, measurement.voltage)
                if distance is not None:
                    positions.append(self.receivers[measurement.receiver_id])
                    distances.append(distance)
                    strengths.append(measurement.voltage / curve.max_voltage)

            error = None
            valid = False
            if len(positions) >= 3 and self._noncollinear(positions):
                points = np.asarray(positions)
                radii = np.asarray(distances)
                initial = self.last_valid[train_id] if train_id in self.continuous else np.mean(points, axis=0)
                result = least_squares(
                    lambda point: np.linalg.norm(points - point, axis=1) - radii,
                    initial, loss="soft_l1", f_scale=self.loss_scale, max_nfev=100,
                )
                error = float(sqrt(np.mean(result.fun ** 2)))
                valid = bool(result.success and isfinite(error) and error <= self.max_error)
                if valid:
                    point = result.x
                    if train_id in self.continuous:
                        point = self.alpha * point + (1 - self.alpha) * np.asarray(self.last_valid[train_id])
                    self.last_valid[train_id] = (float(point[0]), float(point[1]))
                    self.continuous.add(train_id)
            if not valid:
                self.continuous.discard(train_id)
            point = self.last_valid.get(train_id)
            results.append({
                "id": train_id, "x": point[0] if point else None, "y": point[1] if point else None,
                "frequency": train["frequency"], "signal_strength": sum(strengths) / len(strengths) if strengths else None,
                "valid": valid, "position_error": error, "receivers_used": len(positions), "color": train["color"],
            })
        return results

    @staticmethod
    def _noncollinear(points):
        origin = points[0]
        scale = max(hypot(x - origin[0], y - origin[1]) for x, y in points)
        if scale == 0:
            return False
        return any(
            abs((a[0] - origin[0]) * (b[1] - origin[1]) - (a[1] - origin[1]) * (b[0] - origin[0])) > 1e-8 * scale * scale
            for a in points[1:] for b in points[1:]
        )

    def invalidate(self):
        self.continuous.clear()
