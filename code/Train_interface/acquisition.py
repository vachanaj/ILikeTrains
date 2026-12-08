"""Capture train-frequency amplitudes from independent audio inputs."""

import argparse
from collections import deque
import ctypes
from dataclasses import dataclass
import json
import logging
import math
from pathlib import Path
import platform
import queue
import subprocess
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import numpy as np
import sounddevice as sd


logger = logging.getLogger("acquisition")
UPDATE_INTERVAL = 0.1
MAX_WINDOW_AGE = 0.15


@dataclass(frozen=True)
class Window:
    sequence: int
    midpoint: float
    timestamp: float
    amplitudes: dict


@dataclass(frozen=True)
class AudioDevice:
    name: str
    id: int
    location: str | None = None


def wasapi_endpoint_id(device_id):
    try:
        portaudio = ctypes.CDLL(sd._libname)
        get_device = portaudio.PaWasapi_GetIMMDevice
    except (OSError, AttributeError) as exc:
        raise RuntimeError("PortAudio does not expose WASAPI endpoint IDs") from exc
    get_device.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    get_device.restype = ctypes.c_int
    device = ctypes.c_void_p()
    result = get_device(device_id, ctypes.byref(device))
    if result != 0 or not device.value:
        raise RuntimeError(f"Cannot get WASAPI endpoint for audio device {device_id} (PortAudio error {result})")
    vtable = ctypes.cast(device, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    get_id = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtable[5])
    endpoint = ctypes.c_void_p()
    result = get_id(device, ctypes.byref(endpoint))
    if result < 0 or not endpoint.value:
        raise RuntimeError(f"Cannot get endpoint ID for audio device {device_id} (HRESULT {result:#x})")
    try:
        return ctypes.wstring_at(endpoint)
    finally:
        free = ctypes.windll.ole32.CoTaskMemFree
        free.argtypes = [ctypes.c_void_p]
        free(endpoint)


def windows_device_locations(endpoint_ids):
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ids = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$locations = @{}
foreach ($id in $ids) {
    $instance = 'SWD\MMDEVAPI\' + $id
    $properties = @(Get-PnpDeviceProperty -InstanceId $instance)
    $parent = ($properties | Where-Object KeyName -eq 'DEVPKEY_Device_Parent').Data
    $location = $null
    if ($parent) {
        $parentProperties = @(Get-PnpDeviceProperty -InstanceId $parent)
        $location = ($parentProperties | Where-Object KeyName -eq 'DEVPKEY_Device_LocationInfo').Data
    }
    $locations[$id] = $location
}
ConvertTo-Json -InputObject $locations -Compress
"""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            input=json.dumps(endpoint_ids), text=True, encoding="utf-8",
            capture_output=True, check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
        raise RuntimeError(f"Cannot query Windows audio device locations: {detail}") from exc
    return json.loads(result.stdout)


def input_devices():
    hostapis = sd.query_hostapis()
    if platform.system() == "Windows":
        matches = [index for index, host in enumerate(hostapis) if host["name"] == "Windows WASAPI"]
        if len(matches) != 1:
            raise RuntimeError("Windows WASAPI audio host is unavailable")
        hostapi = matches[0]
    else:
        hostapi = sd.default.hostapi
    devices = [
        AudioDevice(device["name"], index)
        for index, device in enumerate(sd.query_devices())
        if device["hostapi"] == hostapi and device["max_input_channels"] > 0
    ]
    if platform.system() == "Windows" and devices:
        endpoint_ids = [wasapi_endpoint_id(device.id) for device in devices]
        locations = windows_device_locations(endpoint_ids)
        devices = [
            AudioDevice(device.name, device.id, locations[endpoint_id])
            for device, endpoint_id in zip(devices, endpoint_ids)
        ]
    return devices


class ToneEstimator:
    def __init__(self, sample_rate, frames, frequencies):
        if sample_rate <= 0 or frames < 4:
            raise ValueError("Invalid sample rate or window length")
        frequencies = tuple(frequencies)
        if not frequencies or any(isinstance(f, bool) or not isinstance(f, int) or f <= 0 or f >= sample_rate / 2 for f in frequencies):
            raise ValueError("Train frequencies must be positive integers below Nyquist")
        if any(b - a < 2 * sample_rate / frames for a, b in zip(sorted(frequencies), sorted(frequencies)[1:])):
            raise ValueError("Train frequencies are too close for this window; use a longer window")
        self.frames = frames
        self.frequencies = frequencies
        window = np.hanning(frames)
        samples = np.arange(frames)
        self.kernels = np.array([
            window * np.exp(-2j * np.pi * frequency * samples / sample_rate)
            for frequency in frequencies
        ])
        self.scale = 2.0 / float(window.sum())

    def amplitudes(self, samples):
        samples = np.asarray(samples)
        if samples.shape != (self.frames,) or not np.isfinite(samples).all():
            raise ValueError("Audio window has invalid shape or non-finite samples")
        return {
            frequency: float(amplitude)
            for frequency, amplitude in zip(self.frequencies, np.abs(self.kernels @ samples) * self.scale)
        }


def select_devices(receivers, microphones):
    selected = {}
    seen_devices = set()
    for receiver in receivers:
        receiver_id = receiver["id"]
        location, name = receiver.get("audio_location"), receiver.get("audio_device")
        if not receiver_id or receiver_id in selected:
            raise ValueError("Each receiver needs a unique ID")
        if (location is None) == (name is None):
            raise ValueError(f"{receiver_id}: specify exactly one of audio_location or audio_device")
        value = location if location is not None else name
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{receiver_id}: audio location or device name must be a non-empty string")
        matches = [mic for mic in microphones if (mic.location if location is not None else mic.name) == value]
        if len(matches) != 1:
            kind = "at location" if location is not None else "named"
            raise ValueError(f"{receiver_id}: expected one microphone {kind} {value!r}, found {len(matches)}; use --list-devices")
        device_id = matches[0].id
        if device_id in seen_devices:
            raise ValueError(f"{receiver_id}: the same audio device is assigned to multiple receivers")
        selected[receiver_id] = device_id
        seen_devices.add(device_id)
    if not selected:
        raise ValueError("No audio receivers configured")
    return selected


def select_windows(histories, last_used, now, max_skew):
    candidates = {
        receiver_id: [
            frame for frame in frames
            if frame.sequence > last_used.get(receiver_id, -1)
            and 0 <= now - frame.midpoint <= MAX_WINDOW_AGE
        ]
        for receiver_id, frames in histories.items()
    }
    if not candidates or any(not frames for frames in candidates.values()):
        return None
    anchors = sorted((frame.midpoint for frames in candidates.values() for frame in frames), reverse=True)
    for anchor in anchors:
        selected = {
            receiver_id: min(frames, key=lambda frame: abs(frame.midpoint - anchor))
            for receiver_id, frames in candidates.items()
        }
        midpoints = [frame.midpoint for frame in selected.values()]
        if max(midpoints) - min(midpoints) <= max_skew:
            return selected
    return None


def capture(receiver_id, device_id, sample_rate, estimator, histories, lock, barrier, stop, failures,
            fail_on_discard=False):
    try:
        hop_frames = estimator.frames // 2
        recorder = sd.InputStream(device=device_id, samplerate=sample_rate, channels=1,
                                  dtype="float32", blocksize=hop_frames)
        barrier.wait(timeout=10)
        with recorder:
            sequence = 0
            clipped = False
            backlog = False
            samples = np.empty(0, dtype=np.float32)
            while not stop.is_set():
                data, overflowed = recorder.read(hop_frames)
                buffered_frames = recorder.read_available
                end_monotonic, end_time = time.monotonic(), time.time()
                if overflowed:
                    raise RuntimeError(f"{receiver_id}: audio input overflow; capture data was lost")
                buffered_seconds = buffered_frames / sample_rate
                if buffered_seconds + estimator.frames / sample_rate / 2 > MAX_WINDOW_AGE:
                    if fail_on_discard:
                        raise RuntimeError(f"{receiver_id}: buffered audio is too old; measurement incomplete")
                    samples = np.empty(0, dtype=np.float32)
                    if not backlog:
                        logger.warning("%s: buffered audio is too old; dropping windows until capture catches up", receiver_id)
                    backlog = True
                    continue
                if backlog:
                    logger.info("%s: capture caught up", receiver_id)
                    backlog = False
                end_monotonic -= buffered_seconds
                end_time -= buffered_seconds
                if data.shape != (hop_frames, 1) or not np.isfinite(data).all():
                    raise ValueError(f"{receiver_id}: invalid audio data")
                samples = np.concatenate((samples, data[:, 0]))[-estimator.frames:]
                if len(samples) < estimator.frames:
                    continue
                if np.max(np.abs(samples)) >= 0.999:
                    if fail_on_discard:
                        raise RuntimeError(f"{receiver_id}: clipped audio; measurement incomplete")
                    if not clipped:
                        logger.warning("%s: clipped audio; dropping its windows", receiver_id)
                    clipped = True
                    continue
                if clipped:
                    logger.info("%s: audio no longer clipped", receiver_id)
                    clipped = False
                amplitudes = estimator.amplitudes(samples)
                midpoint = end_monotonic - estimator.frames / sample_rate / 2
                timestamp = end_time - estimator.frames / sample_rate / 2
                with lock:
                    histories[receiver_id].append(Window(sequence, midpoint, timestamp, amplitudes))
                sequence += 1
    except Exception as exc:
        logger.exception("%s: audio capture failed", receiver_id)
        failures.put((receiver_id, exc))
        stop.set()
        barrier.abort()


def make_batch(windows):
    return {
        "timestamp": min(window.timestamp for window in windows.values()),
        "measurements": [
            {"receiver_id": receiver_id, "frequency": frequency, "voltage": amplitude}
            for receiver_id, window in windows.items()
            for frequency, amplitude in window.amplitudes.items()
        ],
    }


def post_batch(url, batch):
    request = Request(
        url.rstrip("/") + "/api/measurements",
        data=json.dumps(batch, allow_nan=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=0.25) as response:
        if response.status != 200:
            raise RuntimeError(f"Measurement server returned HTTP {response.status}")


def acquisition_settings(config):
    settings = config.get("acquisition", {})
    sample_rate = settings.get("sample_rate_hz", 144000)
    window_ms = settings.get("window_ms", 50)
    max_skew_ms = settings.get("max_skew_ms", 25)
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or sample_rate <= 0:
        raise ValueError("sample_rate_hz must be a positive integer")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in (window_ms, max_skew_ms)):
        raise ValueError("window_ms and max_skew_ms must be positive finite numbers")
    if window_ms > 100 or max_skew_ms > window_ms:
        raise ValueError("window_ms must be at most 100 ms and max_skew_ms at most window_ms")
    frames = round(sample_rate * window_ms / 1000)
    estimator = ToneEstimator(sample_rate, frames, [train["frequency"] for train in config["trains"]])
    return sample_rate, estimator, max_skew_ms


def run(config, url, monitor=False):
    sample_rate, estimator, max_skew_ms = acquisition_settings(config)
    devices = select_devices(config["receivers"], input_devices())
    histories = {receiver_id: deque(maxlen=8) for receiver_id in devices}
    lock, stop, failures = threading.Lock(), threading.Event(), queue.Queue()
    barrier = threading.Barrier(len(devices))
    workers = [
        threading.Thread(
            target=capture,
            args=(receiver_id, device_id, sample_rate, estimator, histories, lock, barrier, stop, failures),
            name=receiver_id, daemon=True,
        )
        for receiver_id, device_id in devices.items()
    ]
    for worker in workers:
        worker.start()
    logger.info("Capturing %d inputs at requested %d Hz, %g ms windows", len(workers), sample_rate, estimator.frames / sample_rate * 1000)
    logger.warning("Capture timestamps are estimates; independent audio devices are not hardware-synchronized")
    last_used = {}
    waiting = False
    network_error = None
    deadline = time.monotonic()
    next_report = deadline
    try:
        while not stop.is_set():
            with lock:
                snapshots = {receiver_id: list(frames) for receiver_id, frames in histories.items()}
            windows = select_windows(snapshots, last_used, time.monotonic(), max_skew_ms / 1000)
            if windows is None:
                if not waiting:
                    logger.warning("Waiting for fresh capture windows within %g ms of each other", max_skew_ms)
                waiting = True
            else:
                if waiting:
                    logger.info("Capture windows are available")
                    waiting = False
                batch = make_batch(windows)
                if monitor:
                    if time.monotonic() >= next_report:
                        logger.info("Normalized peak amplitudes: %s", ", ".join(
                            f"{m['receiver_id']} {m['frequency']} Hz={m['voltage']:.6g}"
                            for m in batch["measurements"]
                        ))
                        next_report = time.monotonic() + 1
                    last_used = {receiver_id: frame.sequence for receiver_id, frame in windows.items()}
                else:
                    try:
                        post_batch(url, batch)
                    except HTTPError as exc:
                        with exc:
                            message = f"Measurement server HTTP {exc.code}: {exc.read(512).decode('utf-8', errors='replace')}"
                        if message != network_error:
                            logger.error("%s", message)
                        network_error = message
                    except (URLError, TimeoutError, OSError) as exc:
                        message = f"Cannot send measurements to {url}: {exc}"
                        if message != network_error:
                            logger.error("%s", message)
                        network_error = message
                    else:
                        if network_error is not None:
                            logger.info("Measurement server is reachable again")
                        network_error = None
                        last_used = {receiver_id: frame.sequence for receiver_id, frame in windows.items()}
            deadline += UPDATE_INTERVAL
            now = time.monotonic()
            if deadline < now:
                deadline = now
            stop.wait(deadline - now)
        if not failures.empty():
            receiver_id, exc = failures.get()
            raise RuntimeError(f"{receiver_id}: capture stopped; see preceding error") from exc
    finally:
        stop.set()
        barrier.abort()
        for worker in workers:
            worker.join(timeout=1)
            if worker.is_alive():
                logger.warning("%s: audio thread did not stop promptly", worker.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    parser.add_argument("--server", default="http://127.0.0.1:8000", help="Base URL of the positioning server")
    parser.add_argument("--list-devices", action="store_true", help="List audio inputs and locations and exit")
    parser.add_argument("--monitor", action="store_true", help="Display measured amplitudes without sending them")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if args.list_devices:
        microphones = input_devices()
        if not microphones:
            logger.warning("No audio input devices found")
        for microphone in microphones:
            print(f"{microphone.id}: {microphone.name} | location: {microphone.location or 'unavailable'}")
        return
    with args.config.open(encoding="utf-8") as file:
        config = json.load(file)
    try:
        run(config, args.server, monitor=args.monitor)
    except KeyboardInterrupt:
        logger.info("Acquisition stopped")


if __name__ == "__main__":
    main()
