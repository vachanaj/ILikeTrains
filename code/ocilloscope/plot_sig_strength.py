"""Record one minute of receiver signal strength and plot it over time."""

import argparse
import json
import logging
from pathlib import Path

import matplotlib.pyplot as plt

from Get_config import TRAIN_INTERFACE, capture_windows


DURATION = 60


def select_train(config, train_id):
    trains = config["trains"]
    if train_id is None:
        enabled = [train for train in trains if train.get("enabled", True)]
        if not enabled:
            raise ValueError("No enabled train in the configuration")
        return enabled[0]
    for train in trains:
        if train["id"] == train_id:
            return train
    raise ValueError(f"Unknown train ID: {train_id}")


def collect(config, frequency, duration=DURATION):
    _, windows = capture_windows(config, duration)
    origin = min(frame.midpoint for frames in windows.values() for frame in frames)
    return {
        receiver_id: (
            [frame.midpoint - origin for frame in frames],
            [frame.amplitudes[frequency] for frame in frames],
        )
        for receiver_id, frames in windows.items()
    }


def plot_signals(series, label):
    figure, axis = plt.subplots(figsize=(12, 5), layout="constrained")
    for receiver_id, (times, amplitudes) in series.items():
        axis.plot(times, amplitudes, linewidth=1, label=receiver_id)
    axis.set(title=f"Signal strength over time: {label}", xlabel="Time (s)",
             ylabel="Normalized peak amplitude")
    axis.grid(True, alpha=0.3)
    axis.legend(title="Receiver")
    return figure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=TRAIN_INTERFACE / "config.json",
                        help="Configuration containing receiver inputs and train frequencies")
    parser.add_argument("--train", help="Train ID to plot (default: first enabled train)")
    parser.add_argument("--duration", type=float, default=DURATION, help="Seconds to record (default: 60)")
    parser.add_argument("--save", type=Path, help="Save the plot to a file instead of opening a window")
    args = parser.parse_args()
    if args.save and args.save.resolve() == args.config.resolve():
        parser.error("--save must not overwrite the configuration")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    with args.config.open(encoding="utf-8") as file:
        config = json.load(file)
    train = select_train(config, args.train)
    print(f"Recording {train['id']} ({train['frequency']} Hz) for {args.duration:g} seconds. "
          "Stop other capture programs first.")
    series = collect(config, train["frequency"], args.duration)
    figure = plot_signals(series, f"{train['id']} ({train['frequency']} Hz)")
    if args.save:
        figure.savefig(args.save, dpi=150)
        print(f"Saved plot to {args.save}")
    else:
        plt.show()
    plt.close(figure)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped; nothing plotted.")
