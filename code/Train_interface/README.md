# Train positioning

The acquisition program reads four audio inputs and estimates the amplitudes
of the configured train frequencies. The server uses recorded signal
fingerprints to estimate 2D coordinates in millimetres. Independent
hardware checks are needed to establish accuracy.

## Quick start (Windows Command Prompt)

Open each terminal in the repository root. Once, install dependencies:

```cmd
cd /d code\Train_interface
python -m pip install -r requirements.txt
cd /d ..\..\frontend
npm ci
```

**Test the website with simulated positions:**

```cmd
cd /d code\Train_interface
set TRAIN_POSITION_CONFIG=
set TRAIN_DEMO=1
python -m uvicorn server:app --port 8000
```

**Use real measurements instead:** connect the four inputs, check
`python acquisition.py --list-devices` and `python acquisition.py --monitor`
from `code\Train_interface` (stop the monitor with Ctrl+C), and update
`config.json` with measured receiver coordinates. Then run these in two separate terminals:

```cmd
cd /d code\Train_interface
set TRAIN_DEMO=
set "TRAIN_POSITION_CONFIG=%CD%\config.json"
python -m uvicorn server:app --port 8000
```

```cmd
cd /d code\Train_interface
python acquisition.py
```

For either mode, start the website in another terminal and open the URL shown:

```cmd
cd /d frontend
npm run dev
```

See the sections below for calibration and hardware limitations.

## Setup

Use Python 3.10 or later on the computer or Raspberry Pi. From this directory:

```text
python -m pip install -r requirements.txt
```

On Raspberry Pi/Linux, SoundDevice also needs the system PortAudio library
(for example, `sudo apt install libportaudio2` on Raspberry Pi OS).

Edit `config.json` or copy it to your own file and verify **all** receiver
coordinates. Coordinates must use the
same origin and orientation as the dashboard: the centre of the main loop is
`(0, 0)`, in millimetres, with x increasing right and y increasing up. The
main loop spans x = -912.5 to 912.5 and y = -365 to 365 mm; the bypass extends
beyond those bounds. For coordinates from the previous centre-origin, y-down
system, keep x and negate y. For the older top-left origin, use
`x_new = x_old - 912.5` and `y_new = 365 - y_old`. Update existing receiver
coordinates and any external consumers accordingly; calibration distances do
not change.
Each train has a unique positive integer frequency in Hz. Its `calibration`
object lists the receivers used for that train.

The configured `calibration_measurements` path points to a JSON Lines file,
relative to the configuration file. At server startup, points are loaded from
records matching each train ID and frequency; each record must contain readings
for its configured receivers. Lines beginning with `//` are excluded. A missing
file, invalid record or insufficient/unsuitable measurements stops startup;
the server does not fall back to synthetic points. Restart the server after
adding or changing measurements.

`train_1` is currently marked `"enabled": false` because the configured file
has no measurements for it. It remains available for calibration, but its
position is reported invalid. After collecting its points in the same file,
remove the flag or set it to `true` and restart the server.

With `"positioning_model": "fingerprint"`, each enabled train needs records at
at least three distinct known positions, each containing readings for at least
three configured receivers. Each receiver's readings must vary across positions.
Repeated readings at the same coordinates are averaged before matching, so
repeating one location does not give it extra weight. Recorded receiver
coordinates, audio locations or names, sample rate and window length must match
the current configuration. Heights are not used by this model.

Each live receiver amplitude is compared with its recorded amplitudes, scaled
by that receiver's standard deviation across recorded positions. The position
is a weighted average of up to four closest fingerprints in signal space; an
exact match returns that recorded position. The result cannot extrapolate
outside the convex hull of those positions and may be off the track.
At least three receivers must be above their noise floors. A reading whose
nearest fingerprint has normalized RMS signal distance greater than
`fingerprint_max_distance` (currently 1.0, **not millimetres**) is invalid.
This cutoff rejects very dissimilar readings, but does not guarantee that an
accepted position is accurate. Different positions can have similar signals.
`position_error` is null for this model; `fingerprint_distance` reports the
nearest normalized signal distance instead. `max_position_error_mm` and
`loss_scale_mm` do not apply to fingerprint matching.
When available receivers produce identical exact matches at different recorded
positions, the result is invalid and `fingerprint_ambiguous` is true.

For backwards compatibility, configurations omitting `positioning_model` use
the previous `inverse_cube` distance model, which requires `height_mm` and at
least three distinct distance/voltage points per receiver. Its fitted voltage
limits reject out-of-range readings. Inline points remain supported for this
legacy model when `calibration_measurements` is absent.

### Collect calibration points

First set each receiver's measured `x` and `y` coordinates in `config.json`,
in millimetres. From `code\ocilloscope` (with the dependencies above installed), run:

```cmd
python Get_config.py
```

The script displays the configured receiver coordinates. Select one train,
enter its x and y, and keep it stationary with its
transmitter on for the default 10-second measurement. Turn the other train's
transmitter off. Repeat at several positions and for each train; enter `q` to
finish. The script uses the configured devices and the same audio settings and
frequency extraction as live acquisition. Stop other capture programs first.
After a measurement is saved, press Enter at the train ID prompt to repeat its
train and coordinates; the script asks for confirmation before measuring again.
This shortcut applies only within the current run.

Each completed measurement is appended to the output JSON Lines file (one JSON
object per line).
It includes each receiver's horizontal `distance_mm`, average `voltage`,
position and device, plus the train position and capture settings. The voltage
is a **normalized peak amplitude**, not physical volts. A failed or incomplete
measurement is not saved. Capture windows are averaged independently for each
stationary receiver; they are not required to be synchronized.

The script does **not** change `config.json`. Point `calibration_measurements`
at its output file and measure many distinct positions per enabled train.
Measurements made with incorrect receiver coordinates or device mappings must
be repeated with the correct configuration.

Optional: `--duration 15` changes the measurement time; `--config path` selects
the same configuration used for live capture, and `--output path` selects a
different JSON Lines file. Keep audio levels and settings the same during
calibration and live capture.

### Plot calibration measurements

From `code\ocilloscope`, run `python plot_calibration.py` to see measured
amplitude versus distance, with receiver colors overlaid for each train and
frequency. Dashed lines show inverse-cube fits; a second plot shows their
residuals. For fingerprint positioning these curves are **diagnostic only**,
not the model used to position trains. Fits use each receiver's `height_mm`
from `config.json`. Repeated points are all shown.
If there are too few distinct distances or the fit is unsuitable, the raw
points remain visible and the reason is printed in the console.
In JSON Lines files, prefix a line with `//` to exclude it from the plot.

The residual RMS is **in-sample**, not an independent estimate of position or
distance accuracy. Evaluate positioning accuracy on separate measurements. The amplitude
is normalized, not physical volts. Keep audio settings consistent across
measurements.

Use `python plot_calibration.py --save calibration.png` to save instead of
opening a window. An optional first argument selects a different JSON Lines
file or JSON array of records; `--config path` selects a different configuration.

### Live receiver oscilloscope

From `code\ocilloscope`, run `python Ocilloscope` to display a waveform and FFT
for every configured receiver. It uses the same input mapping, sample rate
and window length as acquisition; stop other capture programs first. The FFT
shows normalized peak amplitude, not physical volts. A clipped input is marked
in its waveform title. Press STOP or close the window to stop.

The default FFT range is 18–22 kHz. Use `--min-frequency` and `--max-frequency`
to change it, and optionally `--bandpass` to filter that range. `--config path`
selects another configuration. The requested sample rate does not prove that
the hardware captures those frequencies; verify the input bandwidth.

Set `noise_floor_voltage` on each receiver in `config.json` to a finite,
non-negative value in the same units and amplitude convention as the
measurements. It applies to that receiver at every train frequency: a live
reading at or below its threshold is excluded before positioning. Set measured
thresholds for your equipment. This is a cutoff on the raw reported amplitude,
not a value subtracted from it, and it does not filter calibration points.
Fewer than three usable receivers makes the position invalid.

For compatibility, a receiver without its own `noise_floor_voltage` uses the
train's value, then the top-level value, then `0.0`. Receiver values take
precedence over both older settings.

To choose a threshold, record each receiver's readings at every train frequency
with transmitters off, using the same acquisition settings and representative
interference conditions as live operation. Choose a margin above observed noise
and verify it against weak train signals across the track. Each receiver's
threshold must work across all train frequencies; a higher threshold can reduce
usable range and does not guarantee that signals above it are noise-free.
From `code\ocilloscope`, run `python get_noicefloor.py` with all transmitters
off. It records for 30 seconds and prints each receiver's highest window
amplitude across all configured train frequencies. It does not change the
configuration. Capture fails if clipped or stale audio is discarded; repeating
the measurement under varied conditions and adding a margin helps account for
noise not observed during those 30 seconds.
Restart the backend after changing the configuration.

## Audio acquisition

On Windows, the configured `audio_location` values map USB ports to `rx_1`
through `rx_4`. Each value must exactly match the Location shown on the sound
device in Device Manager, and each receiver must resolve to one distinct WASAPI
input. Connect the receivers to their assigned ports and check the mapping
without recording:

```text
python acquisition.py --list-devices
```

Names and PortAudio indices can change; the location depends on the USB
topology, so changing hubs or ports may require updating `audio_location`.
Missing or ambiguous locations stop acquisition rather than guessing. Windows
PowerShell and its PnpDevice commands must be available. The list also shows
inputs without a location as `unavailable`.

For existing configurations or non-Windows systems, an `audio_device` name
can be used instead of `audio_location`; it must match the SoundDevice name
exactly. Specify only one of these fields per receiver. Location-based
selection is Windows-only; other systems use PortAudio's default host API and
must configure names.

The default configuration
requests 48000 samples/s, mono, and 50 ms windows. This rate is supported by
the four currently configured devices' Windows WASAPI inputs; another setup may
need a different rate in the `acquisition` section. The requested rate can be
resampled by the operating system: it does **not** prove that the sound card or its analog input
actually captures 20–21 kHz. Verify its native sampling rate, input bandwidth,
and response to both frequencies. Use raw AC input, not a rectified signal.

In a separate terminal, from this directory, view the measurements without
sending them to the server:

```text
python acquisition.py --monitor
```

To send them instead, start the configured backend (not demo mode) and run:

```text
python acquisition.py
```

Use `--config path` to select the same configuration as the server, or
`--server http://host:8000` when the server is on another machine. The program
captures inputs concurrently, estimates the **peak amplitude** at each
configured train frequency with overlapping Hann-windowed projections, and
targets 10 batches per second. It reports errors, discards clipped or visibly
backlogged windows, and stops if a capture thread fails. Restart it after
changing the configuration.

The API field is still named `voltage`, but these values are **normalized audio
peak amplitudes**, not physical volts. For example, 1.0 is approximately full
scale for a sine wave, subject to the sound device and operating system.
Collect calibration points and noise thresholds using `--monitor` with the
same audio levels, gain, channel, sample rate, and processing as live operation;
the existing example numbers are not a physical calibration. Each train's
frequency must be accurate enough to fall within the analysis window's
frequency response. With the default 50 ms window, a 10 Hz frequency offset
reduces the measured amplitude by about 15%, and a 20 Hz offset by about 50%.
Check frequency stability during calibration and operation. Check both trains
operating simultaneously and avoid
clipping, automatic gain control, noise suppression, and other processing that
changes amplitude or spectrum.

Each sound card has an independent clock. The blocking capture used here does
not provide hardware capture timestamps: window times are estimated from read
completion and the reported queued frames. Windows are combined only if their
estimated midpoints differ by at most `max_skew_ms` and are fresh. This check
**does not guarantee real
synchronization** or account for all hardware/OS buffering and clock drift.
Verify alignment and end-to-end rate with the actual devices; synchronized
multichannel hardware or timestamped capture is needed when this approximation
is insufficient. If windows cannot be matched, no batch is sent and the server
marks the last position stale.

`filter_alpha` controls smoothing (1 disables it). For fingerprints, signal
strength is the mean voltage divided by each receiver's maximum averaged
calibration voltage; it is not confidence. The fingerprint distance is
calculated before smoothing. For the legacy inverse-cube model,
`max_position_error_mm` limits RMS range residual and `loss_scale_mm` controls
the robust loss; neither is a guarantee of accuracy.

Start the backend from this directory. For example, in Windows Command Prompt
(replace the example configuration path with your measured calibration file):

```cmd (real run)
cd "C:\Users\davve\Desktop\Briefcase\Vs code\Enviroments\Latex\ILikeTrains\code\Train_interface"
set TRAIN_DEMO=
set TRAIN_POSITION_CONFIG=C:\Users\davve\Desktop\Briefcase\Vs code\Enviroments\Latex\ILikeTrains\code\Train_interface\config.json
python -m uvicorn server:app --port 8000
```

Or on Windows PowerShell:
```powershell
$env:TRAIN_POSITION_CONFIG = "C:\path\to\your-calibration.json"
python -m uvicorn server:app --host 127.0.0.1 --port 8000
```

On Raspberry Pi/Linux:

```sh
export TRAIN_POSITION_CONFIG=/path/to/your-calibration.json
python -m uvicorn server:app --host 127.0.0.1 --port 8000
```

For the existing synthetic track demo, omit `TRAIN_POSITION_CONFIG` and set
`TRAIN_DEMO=1` instead. Demo packets include `simulated: true`; they do not
exercise the measurement or positioning pipeline. Without either variable the
server starts unconfigured and rejects measurements. Run only one server
worker: state is held in memory.

Start the React dashboard in `frontend` using `npm ci` and `npm run dev`. The
dashboard connects to port 8000 on the hostname serving the page. The default
backend binding is local-only; changing it to `0.0.0.0` exposes the unauthenticated
measurement endpoint and WebSocket to the network. Restrict access appropriately.

## Acquisition interface

POST `application/json` to `/api/measurements` at 10 Hz or faster. Each request
is a **complete synchronized snapshot**, not an incremental update. Include one
entry for each train frequency measurable by each receiver, including both
frequencies if a receiver detects both trains:

```json
{
  "timestamp": 1796150000.123,
  "measurements": [
    {"receiver_id": "rx_1", "frequency": 20000, "voltage": 0.45},
    {"receiver_id": "rx_2", "frequency": 20000, "voltage": 0.52},
    {"receiver_id": "rx_3", "frequency": 20000, "voltage": 0.61},
    {"receiver_id": "rx_4", "frequency": 20000, "voltage": 0.48}
  ]
}
```

The timestamp is Unix seconds at acquisition, shared by every reading in the
batch. Use synchronized clocks when acquisition runs on a different device.
Batches older than 0.3 seconds, more than 0.05 seconds in the future, or not
newer than the previous batch are rejected. Unknown receivers/frequencies,
duplicate receiver/frequency pairs, and negative or non-finite voltages are
rejected. Missing or below-noise-floor readings reduce the usable receiver
count. The acquisition system must ensure the voltages actually correspond to
the same time window and correct frequency; the server cannot verify that.

`GET /api/trains` and `/ws` provide the latest snapshot. WebSocket messages have
`type: "position_update"`, a server timestamp and a `trains` array. Each train
has `id`, `x`, `y`, `frequency`, `signal_strength`, `valid`, `position_error`
(mm), `receivers_used`, and `color`. Fingerprint results also have
`fingerprint_distance` and `fingerprint_ambiguous`, with `position_error` set
to null. Coordinates and signal strength are null
until available. An invalid or stale train retains its last valid coordinates
but is marked `valid: false`; consumers must check this flag. The server targets
10 WebSocket broadcasts per second, but actual end-to-end rate depends on
acquisition, scheduling and hardware and must be measured on the Pi.

Fingerprint matching assumes signals are repeatable at the same location.
Coil orientation, height, interference, reflections, gain changes and
simultaneous signals can change them. Collect many positions around the
track and validate on independent positions and multiple-train operation
before relying on the estimates.

## Tests

Install `httpx` in addition to the runtime requirements, then run:

```text
python -m unittest -v test_acquisition test_positioning
```
