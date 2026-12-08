"""Measure the highest receiver noise amplitudes over 30 seconds."""

import argparse
import json
import logging
from pathlib import Path

from Get_config import TRAIN_INTERFACE, capture_windows


DURATION = 30


def measure_noise(config, duration=DURATION):
    _, windows = capture_windows(config, duration, fail_on_discard=True)
    return {
        receiver_id: max(
            (amplitude, frequency)
            for frame in frames
            for frequency, amplitude in frame.amplitudes.items()
        )
        for receiver_id, frames in windows.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=TRAIN_INTERFACE / "config.json",
                        help="Configuration containing receiver inputs and train frequencies")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    with args.config.open(encoding="utf-8") as file:
        config = json.load(file)
    print("Turn off all train transmitters and stop other audio capture programs.")
    input(f"Press Enter to measure noise for {DURATION} seconds.")
    print("Measuring...")
    results = measure_noise(config)
    print("Highest normalized peak amplitude per receiver across configured train frequencies:")
    for receiver_id, (amplitude, frequency) in results.items():
        print(f'{receiver_id}: {amplitude} (at {frequency} Hz)  "noise_floor_voltage": {amplitude}')
    print("These are observed maxima, not guaranteed noise limits; choose a suitable margin.")
    print("The configuration was not changed.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped; no noise measurements reported.")