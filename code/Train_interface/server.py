# uvicorn server:app --host 0.0.0.0 --port 8000

from fastapi import FastAPI, WebSocket
import asyncio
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


async def update_train(train_id, x, y):
    train_positions[train_id] = {
        "id": train_id,
        "x": x,
        "y": y,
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


@app.get("/")
def home():
    return {"status": "Positioning server running"}
