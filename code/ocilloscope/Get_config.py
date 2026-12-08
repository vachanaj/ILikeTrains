"""Measure calibration points for one train at a time."""

import argparse
from collections import deque
from datetime import datetime, timezone
import json
import logging
import math
from pathlib import Path
import queue
import sys
import threading
import time

TRAIN_INTERFACE = Path(__file__).resolve().parent.parent / "Train_interface"
sys.path.insert(0, str(TRAIN_INTERFACE))

from acquisition import MAX_WINDOW_AGE, acquisition_settings, capture, input_devices, select_devices  # pyright: ignore[reportMissingImports]


START_TIMEOUT = 10


def measure(config, frequency, duration):
    """Average fresh, unclipped live-acquisition windows for each receiver."""
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Measurement duration must be positive and finite")
    _, estimator, _ = acquisition_settings(config)
    if frequency not in estimator.frequencies:
        raise ValueError("Train frequency is not configured")
    started_at, windows = capture_windows(config, duration)
    results = {
        receiver_id: {
            "voltage": sum(frame.amplitudes[frequency] for frame in frames) / len(frames),
            "windows": len(frames),
        }
        for receiver_id, frames in windows.items()
    }
    return started_at, results


def capture_windows(config, duration, fail_on_discard=False):
    """Capture and validate windows from all configured receivers."""
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Measurement duration must be positive and finite")
    sample_rate, estimator, _ = acquisition_settings(config)
    devices = select_devices(config["receivers"], input_devices())
    hop_seconds = (estimator.frames // 2) / sample_rate
    history_size = math.ceil((duration + 1) / hop_seconds) + 8
    histories = {receiver_id: deque(maxlen=history_size) for receiver_id in devices}
    lock, stop, failures = threading.Lock(), threading.Event(), queue.Queue()
    barrier = threading.Barrier(len(devices))
    workers = [
        threading.Thread(
            target=capture,
            args=(receiver_id, device_id, sample_rate, estimator, histories, lock, barrier, stop, failures),
            kwargs={"fail_on_discard": True} if fail_on_discard else {},
            name=receiver_id, daemon=True,
        )
        for receiver_id, device_id in devices.items()
    ]

    def check_failure():
        try:
            receiver_id, exc = failures.get_nowait()
        except queue.Empty:
            return
        raise RuntimeError(f"{receiver_id}: capture failed; see preceding error") from exc

    stuck = []
    try:
        for worker in workers:
            worker.start()
        startup_deadline = time.monotonic() + START_TIMEOUT
        while True:
            check_failure()
            now = time.monotonic()
            with lock:
                ready = all(frames and 0 <= now - frames[-1].midpoint <= MAX_WINDOW_AGE
                            for frames in histories.values())
            if ready:
                break
            if now >= startup_deadline:
                raise RuntimeError("Timed out waiting for valid audio from all receivers; no measurement saved")
            stop.wait(0.02)

        start = time.monotonic()
        started_at = datetime.now(timezone.utc).isoformat()
        end = start + duration
        while time.monotonic() < end:
            check_failure()
            stop.wait(min(0.1, max(0, end - time.monotonic())))
        if fail_on_discard:
            drain_until = end + MAX_WINDOW_AGE
            while time.monotonic() < drain_until:
                check_failure()
                stop.wait(min(0.1, max(0, drain_until - time.monotonic())))
        check_failure()
    finally:
        stop.set()
        barrier.abort()
        for worker in workers:
            if worker.ident is not None:
                worker.join(timeout=1)
                if worker.is_alive():
                    logging.warning("%s: audio thread did not stop promptly", worker.name)
                    stuck.append(worker.name)

    if stuck:
        raise RuntimeError(f"Audio threads did not stop: {', '.join(stuck)}; no measurement saved")
    check_failure()
    results = {}
    minimum_count = max(1, math.floor(duration / hop_seconds * (0.98 if fail_on_discard else 0.8)))
    max_gap = max(0.5, 5 * hop_seconds)
    for receiver_id, frames in histories.items():
        usable = [frame for frame in frames if start <= frame.midpoint < end]
        times = [start] + [frame.midpoint for frame in usable] + [end]
        if len(usable) < minimum_count or any(b - a > max_gap for a, b in zip(times, times[1:])):
            raise RuntimeError(
                f"{receiver_id}: insufficient valid audio during measurement "
                f"({len(usable)} windows; need at least {minimum_count} without long gaps); no measurement saved"
            )
        results[receiver_id] = usable
    return started_at, results


def make_record(config, train, train_xy, receivers, started_at, duration, readings):
    x, y = train_xy
    sample_rate, estimator, _ = acquisition_settings(config)
    devices = {
        receiver["id"]: ({"audio_location": receiver["audio_location"]}
                         if "audio_location" in receiver else {"audio_device": receiver["audio_device"]})
        for receiver in config["receivers"]
    }
    return {
        "started_at_utc": started_at,
        "duration_seconds": duration,
        "sample_rate_hz": sample_rate,
        "window_ms": estimator.frames / sample_rate * 1000,
        "amplitude_unit": "normalized_peak",
        "train_id": train["id"],
        "frequency_hz": train["frequency"],
        "train_position_mm": {"x": x, "y": y},
        "receivers": {
            receiver_id: {
                "x_mm": rx,
                "y_mm": ry,
                **devices[receiver_id],
                "distance_mm": math.hypot(x - rx, y - ry),
                "voltage": readings[receiver_id]["voltage"],
                "windows": readings[receiver_id]["windows"],
            }
            for receiver_id, (rx, ry) in receivers.items()
        },
    }


def coordinate(prompt):
    while True:
        text = input(prompt).strip()
        try:
            value = float(text)
            if math.isfinite(value):
                return value
        except ValueError:
            pass
        print("Enter a finite number in millimetres.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=TRAIN_INTERFACE / "config.json",
                        help="Positioning configuration (audio inputs, train frequencies and audio settings)")
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("calibration_measurements3.jsonl"),
                        help="Append measurements to this JSON Lines file")
    parser.add_argument("--duration", type=float, default=10.0, help="Seconds to measure per position (default: 10)")
    args = parser.parse_args()
    if not math.isfinite(args.duration) or args.duration <= 0:
        parser.error("--duration must be positive and finite")
    if args.config.resolve() == args.output.resolve():
        parser.error("--output must not be the positioning configuration")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    with args.config.open(encoding="utf-8") as file:
        config = json.load(file)
    acquisition_settings(config)
    receivers = {}
    for receiver in config["receivers"]:
        receiver_id = receiver["id"]
        x, y = receiver.get("x"), receiver.get("y")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
               for value in (x, y)):
            raise ValueError(f"{receiver_id}: configure finite numeric x and y coordinates in millimetres")
        receivers[receiver_id] = (x, y)
    select_devices(config["receivers"], input_devices())

    print("Coordinates are in mm: origin at the track centre, x right, y up.")
    for receiver_id, (x, y) in receivers.items():
        print(f"{receiver_id}: ({x:g}, {y:g}) mm")
    if len(set(receivers.values())) < len(receivers):
        print("WARNING: Some receivers share coordinates. Placeholder coordinates give incorrect distances.")
        if input("Type YES to continue with these coordinates: ").strip() != "YES":
            raise ValueError("Measurement cancelled; configure actual receiver positions before calibrating")

    trains = {train["id"]: train for train in config["trains"]}
    print("Available trains:", ", ".join(f"{train['id']} ({train['frequency']} Hz)" for train in trains.values()))
    print("Use only the selected train's transmitter while measuring.")
    previous = None
    while True:
        prompt = "Train ID (or q to finish): "
        if previous is not None:
            last_id, last_x, last_y = previous
            prompt = f"Train ID (Enter repeats {last_id} at {last_x:g}, {last_y:g}; q to finish): "
        train_id = input(prompt).strip()
        if train_id.lower() == "q":
            break
        if not train_id and previous is not None:
            train_id, x, y = previous
        elif train_id not in trains:
            print("Unknown train ID.")
            continue
        else:
            x = coordinate("Train x (mm): ")
            y = coordinate("Train y (mm): ")
        input(f"Keep {train_id} still at ({x:g}, {y:g}); press Enter to measure for {args.duration:g} seconds.")
        print("Measuring...")
        started_at, readings = measure(config, trains[train_id]["frequency"], args.duration)
        record = make_record(config, trains[train_id], (x, y), receivers, started_at, args.duration, readings)
        with args.output.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, allow_nan=False) + "\n")
        previous = (train_id, x, y)
        for receiver_id, result in record["receivers"].items():
            print(f"{receiver_id}: distance {result['distance_mm']:.2f} mm, "
                  f"normalized peak amplitude {result['voltage']:.8g} ({result['windows']} windows)")
        print(f"Saved to {args.output}. Move the train and repeat, or enter q.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped; incomplete measurements were not saved.")