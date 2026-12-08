const socket = new WebSocket("ws://localhost:8000/ws");

socket.onmessage = (event) => {
    const data = JSON.parse(event.data);

    if (data.type === "position_update") {
        data.trains.forEach(train => {
            console.log(
                train.id,
                train.x,
                train.y
            );
        });

        // Connect this callback to the dashboard if using this standalone example.
    }
};