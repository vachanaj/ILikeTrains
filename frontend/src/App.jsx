
import { useEffect, useState } from "react";
import {
  Activity, Wifi, WifiOff, TrainFront, Eye, EyeOff,
  Crosshair, Clock, Radio, Gauge
} from "lucide-react";
import "./App.css";

const WS_URL = `${location.protocol === "https:" ? "wss" : "ws"}://${location.hostname}:8000/ws`;
const MAX_HISTORY = 50;

// Layout geometry below uses the top-left of the main loop's bounding box.
// Train coordinates use the centre of that box, with x right and y up.
// - main loop: stadium, 1095 straights, 365 radius ends (1825 x 730)
// - outer bypass above the top straight, 65 off the main centre line, leaving
//   and rejoining the loop at the peaks of the two semicircular ends
// - inner dead-end siding off the bottom straight's right end (opposite side
//   to the bypass): S-curve over 360 to 78 inside the loop, then parallel until
//   170 short of the left edge
const SVG_PER_MM = 0.2;
const GRID_SIZE = 50 * SVG_PER_MM; // 5 cm squares, aligned to the loop's corner
const LOOP_W = 1825;
const LOOP_H = 730;
const R = LOOP_H / 2;
const STRAIGHT = LOOP_W - 2 * R;
const BYPASS_OFFSET = 65;
const BYPASS_BLEND_DEG = 55;
const SIDING_OFFSET = 78;
const SIDING_S_LENGTH = 360;
const SIDING_END_GAP = 530;

// Centre the layout (including the bypass above the loop) in the 500x300 view
const TRACK_X = (500 - LOOP_W * SVG_PER_MM) / 2;
const TRACK_Y = (300 - (LOOP_H + BYPASS_OFFSET) * SVG_PER_MM) / 2 + BYPASS_OFFSET * SVG_PER_MM;

const toSvgX = (xMm) => TRACK_X + xMm * SVG_PER_MM;
const toSvgY = (yMm) => TRACK_Y + yMm * SVG_PER_MM;
const positionToSvgX = (xMm) => toSvgX(xMm + LOOP_W / 2);
const positionToSvgY = (yMm) => toSvgY(LOOP_H / 2 - yMm);

const smooth = (t) => t * t * (3 - 2 * t);
const polyPath = (pts) =>
  pts.map(([x, y], i) => `${i ? "L" : "M"} ${toSvgX(x)} ${toSvgY(y)}`).join(" ");

const MAIN_PATH =
  `M ${toSvgX(R)} ${toSvgY(0)} ` +
  `H ${toSvgX(R + STRAIGHT)} ` +
  `A ${R * SVG_PER_MM} ${R * SVG_PER_MM} 0 0 1 ${toSvgX(R + STRAIGHT)} ${toSvgY(LOOP_H)} ` +
  `H ${toSvgX(R)} ` +
  `A ${R * SVG_PER_MM} ${R * SVG_PER_MM} 0 0 1 ${toSvgX(R)} ${toSvgY(0)} Z`;

function bypassPoints() {
  const steps = 24;
  const pts = [];
  // Left end: peak (180 deg) to top (270 deg), radius blending out to R + offset
  for (let i = 0; i <= steps; i++) {
    const deg = 180 + (90 * i) / steps;
    const t = Math.min((deg - 180) / BYPASS_BLEND_DEG, 1);
    const r = R + BYPASS_OFFSET * smooth(t);
    const a = (deg * Math.PI) / 180;
    pts.push([R + r * Math.cos(a), R + r * Math.sin(a)]);
  }
  // Right end: top (270 deg) to peak (360 deg), radius blending back to R
  for (let i = 0; i <= steps; i++) {
    const deg = 270 + (90 * i) / steps;
    const t = Math.min((360 - deg) / BYPASS_BLEND_DEG, 1);
    const r = R + BYPASS_OFFSET * smooth(t);
    const a = (deg * Math.PI) / 180;
    pts.push([R + STRAIGHT + r * Math.cos(a), R + r * Math.sin(a)]);
  }
  return pts;
}

function sidingPoints() {
  const steps = 24;
  const pts = [];
  for (let i = 0; i <= steps; i++) {
    const t = i / steps;
    pts.push([R + STRAIGHT - SIDING_S_LENGTH * t, LOOP_H - SIDING_OFFSET * smooth(t)]);
  }
  pts.push([SIDING_END_GAP, LOOP_H - SIDING_OFFSET]);
  return pts;
}

const BYPASS_PATH = polyPath(bypassPoints());
const SIDING_PATH = polyPath(sidingPoints());
const TRACK_PATHS = [MAIN_PATH, BYPASS_PATH, SIDING_PATH];

function App() {
  const [trains, setTrains] = useState([]);
  const [history, setHistory] = useState({});
  const [visible, setVisible] = useState({});
  const [selected, setSelected] = useState(null);
  const [connected, setConnected] = useState(false);
  const [lastUpdate, setLastUpdate] = useState(null);

  useEffect(() => {
    let socket;
    let reconnectTimer;
    let stopped = false;

    function connect() {
      socket = new WebSocket(WS_URL);

      socket.onopen = () => setConnected(true);

      socket.onmessage = (event) => {
        const message = JSON.parse(event.data);

        if (message.type !== "position_update") return;

        const incoming = message.trains || [];

        setTrains(incoming);
        setLastUpdate(new Date());

        setVisible(previous => {
          const next = { ...previous };

          incoming.forEach(train => {
            if (!(train.id in next)) {
              next[train.id] = true;
            }
          });

          return next;
        });

        setSelected(previous =>
          previous || incoming[0]?.id || null
        );

        setHistory(previous => {
          const next = { ...previous };

          incoming.forEach(train => {
            if (!train.valid || train.x == null || train.y == null) return;
            const old = next[train.id] || [];

            next[train.id] = [
              ...old,
              { x: train.x, y: train.y }
            ].slice(-MAX_HISTORY);
          });

          return next;
        });
      };

      socket.onclose = () => {
        setConnected(false);
        setTrains(previous => previous.map(train => ({ ...train, valid: false })));
        if (!stopped) {
          reconnectTimer = setTimeout(connect, 2000);
        }
      };

      socket.onerror = () => socket.close();
    }

    connect();

    return () => {
      stopped = true;
      clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, []);

  const activeTrain = trains.find(
    train => train.id === selected
  );

  const toggleVisible = (id) => {
    setVisible(previous => ({
      ...previous,
      [id]: !previous[id]
    }));
  };

  const visibleCount = trains.filter(
    train => visible[train.id] && train.x != null && train.y != null
  ).length;

  const formatName = (id) =>
    id.replace("train_", "Train ").replace("_", " ");

  return (
    <div className="dashboard">

      <header className="topbar">
        <div className="brand">
          <div className="brand-icon">
            <TrainFront size={25} />
          </div>
          <div>
            <h1>TRAIN CONTROL</h1>
            <p>LTU POSITIONING SYSTEM</p>
          </div>
        </div>

        <div className={`connection ${connected ? "online" : "offline"}`}>
          {connected ? <Wifi size={16} /> : <WifiOff size={16} />}
          {connected ? "SYSTEM ONLINE" : "DISCONNECTED"}
        </div>
      </header>

      <main className="main-content">

        <section className="stats">
          <div className="stat-card">
            <div className="stat-label">
              <TrainFront size={17} /> DETECTED TRAINS
            </div>
            <div className="stat-value">{trains.filter(train => train.valid).length}</div>
            <div className="stat-sub">Currently valid</div>
          </div>

          <div className="stat-card">
            <div className="stat-label">
              <Eye size={17} /> VISIBLE TRAINS
            </div>
            <div className="stat-value">{visibleCount}</div>
            <div className="stat-sub">Shown on track</div>
          </div>

          <div className="stat-card">
            <div className="stat-label">
              <Activity size={17} /> UPDATE RATE
            </div>
            <div className="stat-value">10 <span>Hz</span></div>
            <div className="stat-sub">Backend target rate</div>
          </div>

          <div className="stat-card">
            <div className="stat-label">
              <Clock size={17} /> LAST UPDATE
            </div>
            <div className="stat-value small-value">
              {lastUpdate
                ? lastUpdate.toLocaleTimeString()
                : "--:--:--"}
            </div>
            <div className="stat-sub">Latest position packet</div>
          </div>
        </section>

        <section className="workspace">

          <div className="track-panel">
            <div className="panel-header">
              <div>
                <h2>Track overview</h2>
                <p>LIVE POSITION VISUALIZATION</p>
              </div>
              <span className="live-tag">
                <span className="pulse"></span> {trains.some(train => train.simulated) ? "DEMO" : "LIVE"}
              </span>
            </div>

            <div className="track-container">
              <svg
                viewBox="0 0 500 300"
                className="track-svg"
                preserveAspectRatio="xMidYMid meet"
              >
                <defs>
                  <pattern
                    id="grid"
                    x={TRACK_X}
                    y={TRACK_Y}
                    width={GRID_SIZE}
                    height={GRID_SIZE}
                    patternUnits="userSpaceOnUse"
                  >
                    <path
                      d={`M ${GRID_SIZE} 0 L 0 0 0 ${GRID_SIZE}`}
                      fill="none"
                      stroke="#263345"
                      strokeWidth="1"
                    />
                  </pattern>
                </defs>

                <rect width="500" height="300" fill="url(#grid)" />

                {TRACK_PATHS.map((d, i) => (
                  <path
                    key={`bed-${i}`}
                    d={d}
                    fill="none"
                    stroke="#475569"
                    strokeWidth="4"
                    strokeLinejoin="round"
                  />
                ))}

                {TRACK_PATHS.map((d, i) => (
                  <path
                    key={`rail-${i}`}
                    d={d}
                    fill="none"
                    stroke="#cbd5e1"
                    strokeWidth="1"
                    strokeDasharray="5 5"
                  />
                ))}

                <text x="250" y="145" className="track-center">
                  POSITIONING SYSTEM
                </text>
                <text x="250" y="170" className="track-center-sub">
                  2D TRACK VIEW
                </text>

                {trains.map(train => {
                  const id = train.id;
                  const points = history[id] || [];

                  if (!visible[id] || train.x == null || train.y == null) return null;

                  return (
                    <g key={id} opacity={train.valid ? 1 : 0.4}>
                      {points.length > 1 && (
                        <polyline
                          points={points
                            .map(p => `${positionToSvgX(p.x)},${positionToSvgY(p.y)}`)
                            .join(" ")}
                          fill="none"
                          stroke={train.color}
                          strokeWidth="2"
                          strokeLinecap="round"
                          opacity="0.4"
                        />
                      )}

                      <circle
                        cx={positionToSvgX(train.x)}
                        cy={positionToSvgY(train.y)}
                        r="18"
                        fill={train.color}
                        opacity="0.13"
                      />

                      <circle
                        cx={positionToSvgX(train.x)}
                        cy={positionToSvgY(train.y)}
                        r="7.5"
                        fill={train.color}
                        stroke="#ffffff"
                        strokeWidth="2"
                        className="train-marker"
                        onClick={() => setSelected(id)}
                      />

                      <text
                        x={positionToSvgX(train.x)}
                        y={positionToSvgY(train.y) - 20}
                        textAnchor="middle"
                        fill={train.color}
                        className="train-label"
                      >
                        {formatName(id)}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>

            <div className="track-footer">
              <span><Crosshair size={14} /> X / Y COORDINATES (mm)</span>
              <span>TRACK LAYOUT</span>
            </div>
          </div>

          <aside className="sidebar">

            <div className="side-panel">
              <div className="side-heading">
                <h2>Train selection</h2>
                <span>{trains.length}</span>
              </div>

              {trains.map(train => {
                const id = train.id;
                const isVisible = !!visible[id];

                return (
                  <div
                    key={id}
                    className={`train-item ${
                      selected === id ? "selected" : ""
                    }`}
                  >
                    <button
                      className="train-select"
                      onClick={() => setSelected(id)}
                    >
                      <span
                        className="train-color"
                        style={{ background: train.color }}
                      />
                      <span className="train-name">
                        {formatName(id)}
                        <small>{train.frequency} Hz</small>
                      </span>
                    </button>

                    <button
                      className="visibility-button"
                      onClick={() => toggleVisible(id)}
                      title={isVisible ? "Hide train" : "Show train"}
                    >
                      {isVisible
                        ? <Eye size={17} />
                        : <EyeOff size={17} />}
                    </button>
                  </div>
                );
              })}

              {trains.length === 0 && (
                <p className="empty-message">
                  Waiting for train data...
                </p>
              )}
            </div>

            <div className="side-panel">
              <div className="side-heading">
                <h2>Train details</h2>
                <Gauge size={17} />
              </div>

              {activeTrain ? (
                <div className="details">
                  <div className="detail-title">
                    <span
                      className="train-color large"
                      style={{ background: activeTrain.color }}
                    />
                    {formatName(activeTrain.id)}
                  </div>

                  <div className="detail-row">
                    <span>X position</span>
                    <strong>{activeTrain.x == null ? "--" : `${activeTrain.x.toFixed(1)} mm`}</strong>
                  </div>

                  <div className="detail-row">
                    <span>Y position</span>
                    <strong>{activeTrain.y == null ? "--" : `${activeTrain.y.toFixed(1)} mm`}</strong>
                  </div>

                  <div className="detail-row">
                    <span>Frequency</span>
                    <strong>{activeTrain.frequency} Hz</strong>
                  </div>

                  <div className="detail-row">
                    <span>Signal strength</span>
                    <strong>
                      {activeTrain.signal_strength != null
                        ? `${(activeTrain.signal_strength * 100).toFixed(0)}%`
                        : "--"}
                    </strong>
                  </div>

                  <div className="detail-row">
                    <span>Status</span>
                    <strong className={activeTrain.valid ? "active-text" : "offline-text"}>
                      {activeTrain.simulated ? "Simulated" : activeTrain.valid ? "Valid" : "Invalid / stale"}
                    </strong>
                  </div>
                </div>
              ) : (
                <p className="empty-message">
                  Select a train to inspect its data.
                </p>
              )}
            </div>

            <div className="side-panel system-panel">
              <div className="side-heading">
                <h2>System status</h2>
                <Radio size={17} />
              </div>

              <div className="detail-row">
                <span>WebSocket</span>
                <strong className={connected ? "active-text" : "offline-text"}>
                  {connected ? "Connected" : "Disconnected"}
                </strong>
              </div>

              <div className="detail-row">
                <span>Backend</span>
                <strong>FastAPI</strong>
              </div>

              <div className="detail-row">
                <span>Transport</span>
                <strong>WebSocket</strong>
              </div>
            </div>

          </aside>
        </section>

        <footer className="footer">
          <span>LTU TRAIN POSITIONING PROJECT</span>
          <span>TRAIN CONTROL v0.1</span>
        </footer>

      </main>
    </div>
  );
}

export default App;
