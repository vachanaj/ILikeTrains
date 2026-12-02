# cd code/Train_interface
# python -m uvicorn server:app --host 0.0.0.0 --port 8000 --reload
#http://localhost:8000/
#http://localhost:8000/docs
#http://localhost:8000/api/trains

#in frontend directory run:
#npm run dev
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
    # Test train circling the track ellipse drawn in the frontend (centre 500,300; radii 300x200)
    start = time.time()
    while True:
        angle = (time.time() - start) * 0.5
        await update_train(
            "train_1",
            500 + 300 * math.cos(angle),
            300 + 200 * math.sin(angle),
        )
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
