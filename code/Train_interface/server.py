"""Receive synchronized voltage batches and publish positions at 10 Hz."""

import asyncio
from contextlib import asynccontextmanager, suppress
import json
import logging
import math
import os
import time

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from positioning import Measurement, Positioning

logger = logging.getLogger(__name__)
INTERVAL = 0.1
MAX_AGE = 0.3
MAX_FUTURE = 0.05


class Reading(BaseModel):
    receiver_id: str
    frequency: int = Field(gt=0)
    voltage: float = Field(ge=0, allow_inf_nan=False)


class Batch(BaseModel):
    timestamp: float = Field(allow_inf_nan=False)
    measurements: list[Reading]


def demo_position(elapsed):
    radius, straight, speed = 365.0, 1095.0, 200.0
    arc = math.pi * radius
    d = (elapsed * speed) % (2 * straight + 2 * arc)
    if d < straight:
        x, y = radius + d, 0.0
    elif d < straight + arc:
        angle = (d - straight) / radius
        x, y = radius + straight + radius * math.sin(angle), radius - radius * math.cos(angle)
    elif d < 2 * straight + arc:
        x, y = radius + straight - (d - straight - arc), 2 * radius
    else:
        angle = (d - 2 * straight - arc) / radius
        x, y = radius - radius * math.sin(angle), radius + radius * math.cos(angle)
    return x - (straight + 2 * radius) / 2, radius - y


def create_app(positioning=None, demo=False):
    clients = set()
    lock = asyncio.Lock()
    trains = []
    sample_time = None

    def snapshot():
        if sample_time is None or time.time() - sample_time > MAX_AGE:
            return [{**train, "valid": False} for train in trains]
        return trains

    async def publish():
        message = {"type": "position_update", "timestamp": time.time(), "trains": snapshot()}
        async def send(client):
            try:
                await asyncio.wait_for(client.send_json(message), timeout=0.05)
            except (WebSocketDisconnect, RuntimeError, OSError, asyncio.TimeoutError):
                clients.discard(client)
                with suppress(WebSocketDisconnect, RuntimeError, OSError):
                    await client.close()
        await asyncio.gather(*(send(client) for client in tuple(clients)))

    async def tick():
        nonlocal trains, sample_time
        start = time.monotonic()
        deadline = start
        while True:
            if demo:
                x, y = demo_position(time.monotonic() - start)
                trains = [{"id": "train_1", "x": x, "y": y, "frequency": 20000,
                           "signal_strength": None, "valid": True, "color": "#38bdf8", "simulated": True}]
                sample_time = time.time()
            await publish()
            deadline += INTERVAL
            now = time.monotonic()
            if deadline < now:
                deadline = now
            await asyncio.sleep(deadline - now)

    @asynccontextmanager
    async def lifespan(_app):
        task = asyncio.create_task(tick())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(lifespan=lifespan)

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        try:
            await websocket.send_json({"type": "position_update", "timestamp": time.time(), "trains": snapshot()})
            clients.add(websocket)
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            clients.discard(websocket)

    @app.post("/api/measurements")
    async def receive_measurements(batch: Batch):
        nonlocal trains, sample_time
        if positioning is None or demo:
            raise HTTPException(503, "Configure real calibration and disable demo mode before submitting measurements")
        async with lock:
            now = time.time()
            if batch.timestamp < now - MAX_AGE or batch.timestamp > now + MAX_FUTURE:
                raise HTTPException(422, "Measurement batch timestamp is stale or in the future")
            if sample_time is not None and batch.timestamp <= sample_time:
                raise HTTPException(422, "Measurement batches must have increasing timestamps")
            if sample_time is None or now - sample_time > MAX_AGE:
                positioning.invalidate()
            try:
                calculated = await asyncio.to_thread(positioning.update, [
                    Measurement(m.receiver_id, m.frequency, m.voltage) for m in batch.measurements
                ])
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            trains, sample_time = calculated, batch.timestamp
        return {"accepted": True, "trains": snapshot()}

    @app.get("/api/trains")
    def get_trains():
        return snapshot()

    @app.get("/")
    def home():
        return {"status": "demo" if demo else "configured" if positioning else "unconfigured"}

    return app


config_path = os.environ.get("TRAIN_POSITION_CONFIG")
demo_mode = os.environ.get("TRAIN_DEMO") == "1"
if config_path and demo_mode:
    raise ValueError("Choose either TRAIN_POSITION_CONFIG or TRAIN_DEMO, not both")
if config_path:
    with open(config_path, encoding="utf-8") as file:
        engine = Positioning(json.load(file))
else:
    engine = None
    if not demo_mode:
        logger.warning("No positioning configuration supplied; measurement endpoint is disabled")
app = create_app(engine, demo_mode)
