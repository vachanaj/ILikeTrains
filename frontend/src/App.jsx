
import { useEffect, useState } from "react";
import {
  Activity, Wifi, WifiOff, TrainFront, Eye, EyeOff,
  Crosshair, Clock, Radio, Gauge
} from "lucide-react";
import "./App.css";

const WS_URL = "ws://localhost:8000/ws";
const MAX_HISTORY = 100;

// Track: 109.5 cm straights, semicircle radius 36.5 cm on each short side
// (stadium of 182.5 x 73 cm). Positions are mm from the bounding box's
// top-left corner; the SVG draws it at 2 units per cm.
const SVG_PER_MM = 0.2;
const TRACK_W = 1825 * SVG_PER_MM;
const TRACK_H = 730 * SVG_PER_MM;
const TRACK_X = (500 - TRACK_W) / 2;
const TRACK_Y = (300 - TRACK_H) / 2;
const TRACK_R = TRACK_H / 2;
const TRACK_PATH =
  `M ${TRACK_X + TRACK_R} ${TRACK_Y} ` +
  `H ${TRACK_X + TRACK_W - TRACK_R} ` +
  `A ${TRACK_R} ${TRACK_R} 0 0 1 ${TRACK_X + TRACK_W - TRACK_R} ${TRACK_Y + TRACK_H} ` +
  `H ${TRACK_X + TRACK_R} ` +
  `A ${TRACK_R} ${TRACK_R} 0 0 1 ${TRACK_X + TRACK_R} ${TRACK_Y} Z`;

const toSvgX = (xMm) => TRACK_X + xMm * SVG_PER_MM;
const toSvgY = (yMm) => TRACK_Y + yMm * SVG_PER_MM;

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
            if (!(train.train_id in next)) {
              next[train.train_id] = true;
            }
          });

          return next;
        });

        setSelected(previous =>
          previous || incoming[0]?.train_id || null
        );

        setHistory(previous => {
          const next = { ...previous };

          incoming.forEach(train => {
            const old = next[train.train_id] || [];

            next[train.train_id] = [
              ...old,
              { x: train.x_mm, y: train.y_mm }
            ].slice(-MAX_HISTORY);
          });

          return next;
        });
      };

      socket.onclose = () => {
        setConnected(false);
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
    train => train.train_id === selected
  );

  const toggleVisible = (id) => {
    setVisible(previous => ({
      ...previous,
      [id]: !previous[id]
    }));
  };

  const visibleCount = trains.filter(
    train => visible[train.train_id]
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
            <div className="stat-value">{trains.length}</div>
            <div className="stat-sub">Currently detected</div>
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
                <span className="pulse"></span> LIVE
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
                    width="25"
                    height="25"
                    patternUnits="userSpaceOnUse"
                  >
                    <path
                      d="M 25 0 L 0 0 0 25"
                      fill="none"
                      stroke="#263345"
                      strokeWidth="1"
                    />
                  </pattern>
                </defs>

                <rect width="500" height="300" fill="url(#grid)" />

                <path
                  d={TRACK_PATH}
                  fill="none"
                  stroke="#475569"
                  strokeWidth="8"
                />

                <path
                  d={TRACK_PATH}
                  fill="none"
                  stroke="#cbd5e1"
                  strokeWidth="2"
                  strokeDasharray="9 9"
                />

                <text x="250" y="145" className="track-center">
                  POSITIONING SYSTEM
                </text>
                <text x="250" y="170" className="track-center-sub">
                  2D TRACK VIEW
                </text>

                {trains.map(train => {
                  const id = train.train_id;
                  const points = history[id] || [];

                  if (!visible[id]) return null;

                  return (
                    <g key={id}>
                      {points.length > 1 && (
                        <polyline
                          points={points
                            .map(p => `${toSvgX(p.x)},${toSvgY(p.y)}`)
                            .join(" ")}
                          fill="none"
                          stroke={train.color}
                          strokeWidth="3"
                          strokeLinecap="round"
                          opacity="0.35"
                        />
                      )}

                      <circle
                        cx={toSvgX(train.x_mm)}
                        cy={toSvgY(train.y_mm)}
                        r="18"
                        fill={train.color}
                        opacity="0.13"
                      />

                      <circle
                        cx={toSvgX(train.x_mm)}
                        cy={toSvgY(train.y_mm)}
                        r="7.5"
                        fill={train.color}
                        stroke="#ffffff"
                        strokeWidth="2"
                        className="train-marker"
                        onClick={() => setSelected(id)}
                      />

                      <text
                        x={toSvgX(train.x_mm)}
                        y={toSvgY(train.y_mm) - 20}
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
              <span>SIMULATED TRACK LAYOUT</span>
            </div>
          </div>

          <aside className="sidebar">

            <div className="side-panel">
              <div className="side-heading">
                <h2>Train selection</h2>
                <span>{trains.length}</span>
              </div>

              {trains.map(train => {
                const id = train.train_id;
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
                        <small>{train.frequency_hz} Hz</small>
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
                    {formatName(activeTrain.train_id)}
                  </div>

                  <div className="detail-row">
                    <span>X position</span>
                    <strong>{activeTrain.x_mm.toFixed(1)} mm</strong>
                  </div>

                  <div className="detail-row">
                    <span>Y position</span>
                    <strong>{activeTrain.y_mm.toFixed(1)} mm</strong>
                  </div>

                  <div className="detail-row">
                    <span>Frequency</span>
                    <strong>{activeTrain.frequency_hz} Hz</strong>
                  </div>

                  <div className="detail-row">
                    <span>Confidence</span>
                    <strong>
                      {activeTrain.confidence != null
                        ? `${(activeTrain.confidence * 100).toFixed(0)}%`
                        : "--"}
                    </strong>
                  </div>

                  <div className="detail-row">
                    <span>Status</span>
                    <strong className="active-text">
                      {activeTrain.status}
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
