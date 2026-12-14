"""Hardware-independent, calibration-based 2D positioning (millimetres)."""

from dataclasses import dataclass
import json
import logging
from math import hypot, isclose, isfinite, sqrt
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
    fingerprint_model = config.get("positioning_model", "inverse_cube") == "fingerprint"
    receivers = {receiver["id"]: receiver for receiver in config["receivers"]}
    for train in trains.values():
        if train.get("enabled", True):
            if fingerprint_model:
                train["fingerprints"] = []
            else:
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
            if fingerprint_model:
                position = record.get("train_position_mm")
                if not isinstance(position, dict) or any(
                    isinstance(position.get(axis), bool)
                    or not isinstance(position.get(axis), (int, float))
                    or not isfinite(position[axis])
                    for axis in ("x", "y")
                ):
                    raise ValueError(f"{label}: train_position_mm must contain finite x and y")
                samples = {}
                for receiver_id in train["calibration"]:
                    receiver = receivers.get(receiver_id)
                    reading = readings.get(receiver_id)
                    if receiver is None or not isinstance(reading, dict):
                        raise ValueError(f"{label}: missing configured receiver {receiver_id}")
                    if (reading.get("x_mm"), reading.get("y_mm")) != (receiver["x"], receiver["y"]):
                        raise ValueError(f"{label}: {receiver_id} coordinates do not match configuration")
                    for device_key in ("audio_location", "audio_device"):
                        if device_key in receiver and reading.get(device_key) != receiver[device_key]:
                            raise ValueError(f"{label}: {receiver_id} {device_key} does not match configuration")
                    voltage = reading.get("voltage")
                    if isinstance(voltage, bool) or not isinstance(voltage, (int, float)) or not isfinite(voltage) or voltage < 0:
                        raise ValueError(f"{label}: {receiver_id} voltage must be finite and non-negative")
                    samples[receiver_id] = float(voltage)
                settings = config.get("acquisition", {})
                rate = settings.get("sample_rate_hz", 144000)
                window = settings.get("window_ms", 50)
                if (isinstance(rate, bool) or not isinstance(rate, int) or rate <= 0
                        or isinstance(window, bool) or not isinstance(window, (int, float))
                        or not isfinite(window) or window <= 0):
                    raise ValueError("Invalid acquisition settings for fingerprint calibration")
                actual_window = round(rate * window / 1000) * 1000 / rate
                recorded_window = record.get("window_ms")
                if (record.get("sample_rate_hz") != rate or isinstance(recorded_window, bool)
                        or not isinstance(recorded_window, (int, float))
                        or not isfinite(recorded_window) or not isclose(recorded_window, actual_window, abs_tol=1e-9)):
                    raise ValueError(f"{label}: acquisition settings do not match configuration")
                train["fingerprints"].append({"x": float(position["x"]), "y": float(position["y"]),
                                              "voltages": samples})
                continue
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


class Fingerprints:
    def __init__(self, records, receiver_ids, name):
        self.receiver_ids = tuple(receiver_ids)
        if len(self.receiver_ids) < 3:
            raise ValueError(f"{name}: fingerprint positioning requires at least three receivers")
        grouped = {}
        for record in records:
            location = (record["x"], record["y"])
            grouped.setdefault(location, []).append([record["voltages"][receiver_id] for receiver_id in self.receiver_ids])
        if len(grouped) < 3:
            raise ValueError(f"{name}: fingerprint positioning requires at least three distinct positions")
        self.positions = np.asarray(list(grouped), dtype=float)
        self.voltages = np.asarray([np.mean(samples, axis=0) for samples in grouped.values()])
        self.scales = np.std(self.voltages, axis=0)
        if not np.isfinite(self.voltages).all() or np.any(self.scales <= 0):
            raise ValueError(f"{name}: each receiver needs varying finite calibration readings")
        if len(np.unique(self.voltages, axis=0)) != len(self.positions):
            raise ValueError(f"{name}: identical fingerprints have different positions")
        self.max_voltages = np.max(self.voltages, axis=0)

    def match(self, voltages):
        indices = [index for index, receiver_id in enumerate(self.receiver_ids) if receiver_id in voltages]
        if len(indices) < 3:
            return None, None
        values = np.asarray([voltages[self.receiver_ids[index]] for index in indices])
        distances = np.sqrt(np.mean(((self.voltages[:, indices] - values) / self.scales[indices]) ** 2, axis=1))
        if not np.isfinite(distances).all():
            raise ValueError("Fingerprint distance is not finite")
        order = np.argsort(distances)[:4]
        nearest = float(distances[order[0]])
        if nearest <= 1e-12:
            if np.count_nonzero(distances <= 1e-12) > 1:
                return None, nearest
            position = self.positions[order[0]]
        else:
            weights = (nearest / distances[order]) ** 2
            position = np.average(self.positions[order], axis=0, weights=weights)
        return position, nearest


class Positioning:
    def __init__(self, config: dict):
        self.model = config.get("positioning_model", "inverse_cube")
        if self.model not in ("inverse_cube", "fingerprint"):
            raise ValueError("positioning_model must be 'inverse_cube' or 'fingerprint'")
        if self.model == "fingerprint" and not config.get("calibration_measurements"):
            raise ValueError("fingerprint positioning requires calibration_measurements")
        self.fingerprint_max_distance = config.get("fingerprint_max_distance", 1.0)
        if self.model == "fingerprint" and (
            isinstance(self.fingerprint_max_distance, bool)
            or not isinstance(self.fingerprint_max_distance, (int, float))
            or not isfinite(self.fingerprint_max_distance)
            or self.fingerprint_max_distance <= 0
        ):
            raise ValueError("fingerprint_max_distance must be positive and finite")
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
                if enabled and self.model == "inverse_cube":
                    curves[receiver_id] = Calibration.fit(calibration, f"{train_id}/{receiver_id}")
            fingerprints = None
            if enabled and self.model == "fingerprint":
                fingerprints = Fingerprints(train.get("fingerprints", []), train["calibration"], train_id)
            if not enabled:
                logger.warning("%s: positioning disabled", train_id)
            self.trains[train_id] = {"frequency": frequency, "curves": curves, "fingerprints": fingerprints,
                                     "color": train.get("color", "#38bdf8"), "noise_floor_voltage": noise_floor}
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

        if self.model == "fingerprint":
            return self.update_fingerprints(measurements)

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

    def update_fingerprints(self, measurements):
        results = []
        for train_id, train in self.trains.items():
            fingerprints = train["fingerprints"]
            voltages = {}
            strengths = []
            if fingerprints is not None:
                for measurement in measurements:
                    if measurement.frequency != train["frequency"] or measurement.receiver_id not in fingerprints.receiver_ids:
                        continue
                    noise_floor = self.receiver_noise_floors.get(measurement.receiver_id, train["noise_floor_voltage"])
                    if measurement.voltage <= noise_floor:
                        continue
                    voltages[measurement.receiver_id] = measurement.voltage
                    index = fingerprints.receiver_ids.index(measurement.receiver_id)
                    strengths.append(measurement.voltage / fingerprints.max_voltages[index])
                point, score = fingerprints.match(voltages)
            else:
                point, score = None, None
            ambiguous = point is None and score is not None
            valid = point is not None and score <= self.fingerprint_max_distance
            if valid:
                if train_id in self.continuous:
                    point = self.alpha * point + (1 - self.alpha) * np.asarray(self.last_valid[train_id])
                self.last_valid[train_id] = (float(point[0]), float(point[1]))
                self.continuous.add(train_id)
            else:
                self.continuous.discard(train_id)
            point = self.last_valid.get(train_id)
            results.append({
                "id": train_id, "x": point[0] if point else None, "y": point[1] if point else None,
                "frequency": train["frequency"], "signal_strength": sum(strengths) / len(strengths) if strengths else None,
                "valid": bool(valid), "position_error": None, "receivers_used": len(voltages),
                "fingerprint_distance": score, "fingerprint_ambiguous": ambiguous,
                "color": train["color"],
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
