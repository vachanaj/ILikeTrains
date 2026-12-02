# cd code/Train_interface
# python -m uvicorn server:app --host 0.0.0.0 --port 8000 --reload
#http://localhost:8000/
#http://localhost:8000/docs
#http://localhost:8000/api/trains

#in frontend directory run:
# npm run dev
#http://localhost:5173/

from fastapi import FastAPI, WebSocket
import asyncio
import math
import time

app = FastAPI()

clients = set()

# Latest known train positions
train_positions = {}

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    clients.add(websocket)

    try:
        # Send current positions immediately
        await websocket.send_json({
            "type": "position_update",
            "timestamp": time.time(),
            "trains": list(train_positions.values())
        })

        while True:
            await websocket.receive_text()

    except Exception:
        clients.discard(websocket)


async def update_train(train_id, x, y, color="#38bdf8", frequency_hz=20000):
    train_positions[train_id] = {
        "train_id": train_id,
        "x_mm": x,
        "y_mm": y,
        "color": color,
        "frequency_hz": frequency_hz,
        "valid": True
    }

    message = {
        "type": "position_update",
        "timestamp": time.time(),
        "trains": list(train_positions.values())
    }

    disconnected = set()

    for client in clients:
        try:
            await client.send_json(message)
        except Exception:
            disconnected.add(client)

    clients.difference_update(disconnected)


async def simulate_test_train():
    # Test train driving the track centre line (mm, origin at the top-left of
    # the 1825 x 730 mm stadium: 1095 mm straights, 365 mm radius ends)
    radius = 365.0
    straight = 1095.0
    arc = math.pi * radius
    perimeter = 2 * straight + 2 * arc
    speed = 200.0  # mm/s
    start = time.time()
    while True:
        d = ((time.time() - start) * speed) % perimeter
        if d < straight:  # top, moving right
            x, y = radius + d, 0.0
        elif d < straight + arc:  # right semicircle
            a = (d - straight) / radius
            x = radius + straight + radius * math.sin(a)
            y = radius - radius * math.cos(a)
        elif d < 2 * straight + arc:  # bottom, moving left
            x, y = radius + straight - (d - straight - arc), 2 * radius
        else:  # left semicircle
            a = (d - 2 * straight - arc) / radius
            x = radius - radius * math.sin(a)
            y = radius + radius * math.cos(a)
        await update_train("train_1", x, y)
        await asyncio.sleep(0.1)


@app.on_event("startup")
async def start_simulation():
    asyncio.create_task(simulate_test_train())


@app.get("/api/trains")
def get_trains():
    return list(train_positions.values())


@app.get("/")
def home():
    return {"status": "Positioning server running"}
