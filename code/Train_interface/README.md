# Train positioning

The server accepts **already demodulated voltage amplitudes**, converts them
using a calibration curve for each train/receiver pair, and estimates 2D
coordinates in millimetres. It does not read hardware, measure frequency or
calibrate receivers. The supplied configuration is synthetic, not a measurement.
No actual train positions can be reported until those parts are supplied.

## Setup

Use Python 3.10 or later on the computer or Raspberry Pi. From this directory:

```text
python -m pip install -r requirements.txt
```

Edit `config.json` or copy it to your own file and replace **all** receiver
coordinates and calibration curves with measurements. Coordinates must use the
same origin and orientation as the dashboard: the centre of the main loop is
`(0, 0)`, in millimetres, with x increasing right and y increasing up. The
main loop spans x = -912.5 to 912.5 and y = -365 to 365 mm; the bypass extends
beyond those bounds. For coordinates from the previous centre-origin, y-down
system, keep x and negate y. For the older top-left origin, use
`x_new = x_old - 912.5` and `y_new = 365 - y_old`. Update existing receiver
coordinates and any external consumers accordingly; calibration distances do
not change.
Each train has a unique positive integer frequency in Hz, and a separate curve
for every receiver used with it. Each curve is an object containing:

- `height_mm`: the measured, strictly positive vertical separation between
  the two coil centres in their normal operating positions.
- `points`: at least three **distinct horizontal distances**, each with
  `distance_mm` and its measured `voltage`. Repeated measurements at a distance
  are allowed. Distances and voltages must be finite and non-negative.

The previous format (a list of points directly under each receiver) must be
updated to this object format. See the configuration file for the new structure;
its heights and readings are synthetic.

At startup, each curve is fitted independently by least squares in voltage to
`voltage = background + A / (distance_mm² + height_mm²)^(3/2)`, with positive
gain and non-negative background. The height is supplied, not fitted. The model
allows horizontal distance zero when height is positive. Live voltage is
converted back to horizontal distance using the fitted model; voltages outside
the **fitted** values at the minimum and maximum measured distances are
excluded, not extrapolated. Because the fit can smooth noisy points, these
voltage limits may differ from the actual measured extrema.

Repeat measurements at several positions and directions, using the same
frequency extraction, voltage definition and gain as live operation. Validate
the fitted model at independently measured positions before use; a fit does not
prove that this inverse-cube model describes your hardware. Simple voltage
least squares can favour large nearby signals. A fitted additive background is
also an assumption, especially if a magnitude-based measurement has a noise
floor. Readings near the background can cause large distance errors.
Add trains and receivers in the configuration.

Set `noise_floor_voltage` inside each train in `config.json` to a finite,
non-negative voltage in the same units and amplitude convention as the
measurements. It applies to that train at every receiver: a live reading at or
below its threshold is excluded before distance conversion. The supplied values
are `0.0`; set measured thresholds for your equipment. This is a cutoff on the
raw reported amplitude, not a value subtracted from it, and does not replace
the independently fitted background or filter calibration points. Fewer than
three usable non-collinear receivers makes the position invalid.

For compatibility, a train without its own `noise_floor_voltage` inherits the
old top-level value if present, or `0.0` otherwise. A train's own value takes
precedence over the top-level value.

To choose a threshold, record receiver readings at each train frequency with
transmitters off, using the same acquisition settings and representative
interference conditions as live operation. Choose a margin above observed noise
and verify it against weak train signals across the track. Each train's threshold
must work across all receivers; a higher threshold can reduce usable range and
does not guarantee that signals above it are noise-free.
Restart the backend after changing the configuration.

The `max_position_error_mm` setting is a threshold on the RMS **range residual**,
not a guarantee of position accuracy. `loss_scale_mm` controls the robust loss,
and `filter_alpha` controls smoothing (1 disables it). Tune them with real data.
At least three non-collinear usable receivers are required; more are preferable.
Signal strength is the mean voltage divided by each fitted curve's maximum voltage;
it is not confidence. The error is calculated before smoothing.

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
rejected. Missing or out-of-calibration readings reduce the usable receiver
count. The acquisition system must ensure the voltages actually correspond to
the same time window and correct frequency; the server cannot verify that.

`GET /api/trains` and `/ws` provide the latest snapshot. WebSocket messages have
`type: "position_update"`, a server timestamp and a `trains` array. Each train
has `id`, `x`, `y`, `frequency`, `signal_strength`, `valid`, `position_error`
(mm), `receivers_used`, and `color`. Coordinates and signal strength are null
until available. An invalid or stale train retains its last valid coordinates
but is marked `valid: false`; consumers must check this flag. The server targets
10 WebSocket broadcasts per second, but actual end-to-end rate depends on
acquisition, scheduling and hardware and must be measured on the Pi.

This method assumes voltage is a repeatable, monotonic function of distance for
each pair. Coil orientation, height, interference, reflections and simultaneous
signals can invalidate that assumption. Validate accuracy across the track,
including multiple-train operation, before relying on these positions.

## Tests

Install `httpx` in addition to the runtime requirements, then run:

```text
python -m unittest -v test_positioning
```
