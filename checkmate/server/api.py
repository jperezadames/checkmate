"""HTTP routes under /api (contracts/interfaces.md section 5.1).

Route handlers never call the modules: they read the last messages from the game loop, or
hand work to it through the hub.
"""

import asyncio
import json
import time

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response

from checkmate.errors import err
from checkmate.game.loop import PERIOD_S

router = APIRouter(prefix="/api")

# Camera pictures /api/live/video streams: the ones that change with every frame.
VIDEO_KINDS = ("frame", "board", "ai")
# The game loop answers picture requests once per step, so faster than this only repeats pictures.
MAX_VIDEO_FPS = round(1 / PERIOD_S)

STARTING = err("NOT_STARTED", "the game loop is still starting")


def _latest(msg):
    return msg if msg is not None else JSONResponse(STARTING, status_code=503)


@router.get("/info")
def info(request: Request):
    return _latest(request.app.state.hub.info)


@router.get("/state")
def state(request: Request):
    return _latest(request.app.state.hub.state)


@router.post("/command")
async def command(request: Request):
    try:
        cmd = json.loads(await request.body())
    except ValueError:
        return JSONResponse(err("BAD_REQUEST", "the body must be JSON"), status_code=400)
    problem = request.app.state.hub.submit(cmd)
    if problem:
        return JSONResponse(problem, status_code=400)
    return {"ok": True}


@router.get("/camera.jpg")
def camera_jpg(request: Request):
    # A plain def runs in a worker thread, so waiting for the loop doesn't block the server.
    image = request.app.state.hub.debug_image()
    if image is None:
        return Response(status_code=404)
    return Response(image, media_type="image/jpeg")


def _jpeg(request, kind):
    image = request.app.state.hub.debug_image(kind)
    if image is None:
        return Response(status_code=404)
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/frame.jpg")
def frame_jpg(request: Request):
    """The latest camera frame with the configured horizontal flip applied."""
    return _jpeg(request, "frame")


@router.get("/ai.jpg")
def ai_jpg(request: Request, sent: bool = False):
    """The picture the vision model gets from the current frame (section 2.8); ?sent=1: the last
    one actually sent with camera.classifier "ai"."""
    return _jpeg(request, "ai_sent" if sent else "ai")


LIVE_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>CheckMate camera</title>
<style>
  body { margin: 16px; font: 14px system-ui, sans-serif; background: #111; color: #ddd; }
  .row { display: flex; flex-wrap: wrap; gap: 16px; }
  figure { margin: 0; flex: 1 1 400px; }
  img { width: 100%; background: #222; min-height: 120px; }
  figcaption { margin: 4px 0; color: #999; }
  .rate { color: #7c7; }
  .mode button { font: inherit; color: #ddd; background: #222; border: 1px solid #444; border-radius: 6px;
                 padding: 4px 12px; margin-left: 6px; cursor: pointer; }
  .mode button[aria-pressed="true"] { background: #2d5a2d; border-color: #7c7; color: #fff; }
  #mode-note { color: #999; margin-left: 8px; }
</style></head>
<body>
<p class="mode">Board reading (also mid-game):<button type="button" data-classifier="opencv">OpenCV</button><button
  type="button" data-classifier="ai">AI</button><span id="mode-note"></span></p>
<p>Live video up to <span id="fps"></span> frames a second (<code>?fps=</code>, 1 to __MAX_FPS__); the AI pictures
refresh every <span id="ms"></span> ms (<code>?ms=</code>). <span id="status"></span></p>
<div class="row">
  <figure><figcaption>Camera, live (/api/live/video?kind=frame) <span class="rate" id="frame-rate"></span></figcaption>
    <img id="frame" alt="no frame yet"></figure>
  <figure><figcaption>What the camera reads, live: the straightened board with each square's class
    (kind=board; the raw frame until calibrated) <span class="rate" id="board-rate"></span></figcaption>
    <img id="board" alt="no frame yet"></figure>
  <figure><figcaption>What the AI sees, from the current frame (/api/ai.jpg); needs a calibration</figcaption>
    <img id="ai" alt="not calibrated"></figure>
  <figure id="sent-box" hidden><figcaption>Last picture sent to the AI (/api/ai.jpg?sent=1)</figcaption>
    <img id="sent" alt=""></figure>
</div>
<script>
const params = new URLSearchParams(location.search);
const ms = Math.max(100, Number(params.get("ms")) || 500);
const fps = Math.min(__MAX_FPS__, Math.max(1, Number(params.get("fps")) || __MAX_FPS__));
document.getElementById("ms").textContent = ms;
document.getElementById("fps").textContent = fps;

// Live video: one JPEG per WebSocket message, shown as it arrives; reconnects when the server restarts.
function live(kind) {
  const img = document.getElementById(kind), rate = document.getElementById(kind + "-rate");
  let frames = 0;
  setInterval(() => { if (rate.dataset.open) rate.textContent = frames + " fps"; frames = 0; }, 1000);
  function connect() {
    const url = new URL("live/video", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    url.search = "?kind=" + kind + "&fps=" + fps;
    const ws = new WebSocket(url);
    ws.binaryType = "blob";
    ws.onopen = () => { rate.dataset.open = "1"; };
    ws.onmessage = event => {
      const old = img.src;
      img.src = URL.createObjectURL(event.data);
      if (old.startsWith("blob:")) URL.revokeObjectURL(old);
      frames++;
    };
    ws.onclose = () => { delete rate.dataset.open; rate.textContent = "reconnecting…"; setTimeout(connect, 1000); };
  }
  connect();
}
live("frame");
live("board");

// Board reading mode: the same state and command as the game screen's settings, over /ws.
const modeButtons = document.querySelectorAll(".mode button"), modeNote = document.getElementById("mode-note");
let control = null;
function connectControl() {
  const url = new URL("/ws", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(url);
  ws.onopen = () => { control = ws; modeNote.textContent = ""; };
  ws.onmessage = event => {
    const msg = JSON.parse(event.data);
    if (msg.type === "state") modeButtons.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.classifier === msg.classifier)));
    else if (msg.type === "toast") modeNote.textContent = msg.text;
  };
  ws.onclose = () => { control = null; modeNote.textContent = "reconnecting…"; setTimeout(connectControl, 1000); };
}
modeButtons.forEach(b => b.onclick = () => {
  if (control) control.send(JSON.stringify({ type: "set_classifier", classifier: b.dataset.classifier }));
});
connectControl();

// Load the next picture off-screen and swap it in, so the page doesn't flicker.
function refresh(id, url, box) {
  const next = new Image();
  next.onload = () => { document.getElementById(id).src = next.src; if (box) document.getElementById(box).hidden = false; };
  next.onerror = () => { if (box) document.getElementById(box).hidden = true; };
  next.src = url + (url.includes("?") ? "&" : "?") + "t=" + Date.now();
}
function tick() {
  refresh("ai", "ai.jpg");
  refresh("sent", "ai.jpg?sent=1", "sent-box");
  document.getElementById("status").textContent = new Date().toLocaleTimeString();
}
tick();
setInterval(tick, ms);
</script>
</body></html>
""".replace("__MAX_FPS__", str(MAX_VIDEO_FPS))


@router.get("/live")
def live():
    """A page with the camera as live video, what the camera reads as live video, the pictures
    the AI gets, refreshed every 0.5 s, and a switch between the OpenCV and AI board reading."""
    return HTMLResponse(LIVE_PAGE)


@router.websocket("/live/video")
async def live_video(ws: WebSocket, kind: str = "frame", fps: float = MAX_VIDEO_FPS):
    """Live video of a camera picture (VIDEO_KINDS): one binary JPEG message per frame, up to
    `fps` a second, nothing while there is no picture yet.

    A WebSocket rather than an endless MJPEG response: the server closes its WebSockets when it
    stops, but would wait for an endless HTTP response to end, so Ctrl+C would hang while the
    page is open."""
    await ws.accept()
    if kind not in VIDEO_KINDS:
        await ws.close(code=1008, reason=f"kind must be one of {', '.join(VIDEO_KINDS)}")
        return
    hub = ws.app.state.hub
    period = 1 / min(max(fps, 1), MAX_VIDEO_FPS)
    # Nothing is read from the page; this only notices it closing, also while no picture is sent.
    closed = asyncio.create_task(_until_closed(ws))
    try:
        while not closed.done():
            began = time.monotonic()
            image = await asyncio.to_thread(hub.debug_image, kind)
            if image is not None and not closed.done():
                await ws.send_bytes(image)
            await asyncio.sleep(max(0.0, period - (time.monotonic() - began)))
    except (WebSocketDisconnect, RuntimeError):  # closed between the check and the send
        pass
    finally:
        closed.cancel()


async def _until_closed(ws: WebSocket):
    try:
        while (await ws.receive())["type"] != "websocket.disconnect":
            pass
    except (WebSocketDisconnect, RuntimeError):
        pass


@router.get("/health")
def health(request: Request):
    state = request.app.state.hub.state
    devices = state["devices"] if state else {"camera": "error", "engine": "error", "led": "error"}
    return {"ok": True, "devices": devices}
