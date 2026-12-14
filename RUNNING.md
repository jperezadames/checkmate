# Running CheckMate

How to start the system, on a laptop without the hardware or on the Raspberry Pi, and how to play and check it from a terminal.
Installing: [README](README.md#development-setup). Setting up the Pi: [`pi-setup.txt`](pi-setup.txt). The API: [`contracts/interfaces.md`](contracts/interfaces.md) section 5.

## Quick start

From the repository root:

```bash
./start.sh                  # the server; open http://127.0.0.1:8000/ yourself
./start.sh --kiosk          # the server, then the game screen full screen (on the Pi, also over SSH)
./start.sh --mock --kiosk   # a fake camera: make the moves by clicking the screen's board
```

It uses `config.local.json` when there is one, and `CHECKMATE_FAKE` works as below (`CHECKMATE_FAKE=all ./start.sh --kiosk` on a laptop). Ctrl+C stops the server and closes the kiosk.

With `"server": {"host": "0.0.0.0"}` in the config, other devices on the same network (a phone on the Pi's hotspot) can open the game and the camera view at `http://<the Pi's IP>:8000/` and `/api/live`, no SSH needed; `start.sh` prints those addresses. Anyone on that network can, so use it on your own hotspot.

## What runs

One process, started from the repository root (`start.sh` runs this):

```bash
.venv/bin/uvicorn checkmate.server:app --host 127.0.0.1 --port 8000
```

It runs:
- the FastAPI server: HTTP and the WebSocket `/ws` on http://127.0.0.1:8000 (contract section 5.1);
- the game loop in a background thread. It opens the camera, Stockfish and the Pico USB LED/control link, and closes them on Ctrl+C;
- the UI's built files from `ui/dist/` at `/`, if that folder exists. Otherwise `/` is a 404 and the API still works.

## Real or fake modules

Set these in front of the command; they apply to that one run.

| Variable | Value | Effect |
|---|---|---|
| `CHECKMATE_FAKE` | not set | every module is real (the Pi) |
| | `all` | `FakeCamera`, `FakeGameEngine`, `FakeLedController` |
| | some of `camera,engine,led` | only those are fake |
| `CHECKMATE_CONFIG` | a file path | read this config instead of `config.json` |

With any fake module, the debug routes `/api/fake` (which modules are fake), `/api/fake/state` and `/api/fake/board` are available (contract section 5.7). The fake LED prints what would be lit as a grid in the server's terminal.

## On a laptop

Stockfish: `brew install stockfish` (macOS) or `sudo apt install stockfish` (Linux). Without it, use `CHECKMATE_FAKE=all`.

`config.json` has the Pi's Stockfish path (`/usr/games/stockfish`). On a Mac, make a copy with the Homebrew path once. `config.local.json` is git-ignored:

```bash
sed 's#/usr/games/stockfish#/opt/homebrew/bin/stockfish#' config.json > config.local.json
```

Then start one of these:

```bash
# real Stockfish, fake camera and LEDs: the most useful one
CHECKMATE_FAKE=camera,led CHECKMATE_CONFIG=config.local.json .venv/bin/uvicorn checkmate.server:app
```

```bash
# everything fake, no Stockfish needed
CHECKMATE_FAKE=all .venv/bin/uvicorn checkmate.server:app
```

```bash
# the laptop's webcam too: asks for camera permission, needs the ArUco markers and a calibration (see the Pi section)
CHECKMATE_FAKE=led CHECKMATE_CONFIG=config.local.json .venv/bin/uvicorn checkmate.server:app
```

Stop the server with Ctrl+C. If port 8000 is taken, add `--port 8001` and use that port below.

### Play a game with the fake camera

Commands go to `/api/command`. A move on the "board" goes to `/api/fake/board`; the fake camera then sees it the way the real one would. In a second terminal:

```bash
# new game, you play white
curl -X POST localhost:8000/api/command -H 'Content-Type: application/json' \
     -d '{"type": "start_game", "human_color": "white", "elo": 1500, "mode": "play"}'

# your move
curl -X POST localhost:8000/api/fake/board -H 'Content-Type: application/json' -d '{"move": "e2e4"}'

# the state: phase, message, engine_move, rating, evaluation, ...
curl -s localhost:8000/api/state | python3 -m json.tool

# play the computer's move (state.engine_move.move) on the board for it
curl -s -X POST localhost:8000/api/fake/board -H 'Content-Type: application/json' \
     -d "{\"move\": \"$(curl -s localhost:8000/api/state | python3 -c 'import json,sys; print(json.load(sys.stdin)["engine_move"]["move"])')\"}"
```

Then repeat: your move, the computer's move. The other commands work the same way: `{"type": "hint"}`, `{"type": "resign"}`, `{"type": "cancel"}`, and `{"type": "promote", "piece": "q"}` when the phase is `promotion_choice`. Contract section 5.4 lists which phase allows which command.

Other bodies for `/api/fake/board`:

| Body | The fake camera sees |
|---|---|
| `{"move": "e2e4"}` | the position in `state.fen` after that move |
| `{"fen": "<FEN>"}` | that position. **Before a second game**, send the start position (`rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1`): the fake board keeps the last game's position, so the setup check would wait |
| `{"occupancy": "..."}` | any 64 characters of `W`, `B`, `.` (contract section 1.2), e.g. a wrong board to see `board_problem` |
| `{"stable": false}` | a hand over the board: nothing is read until `{"stable": true}` |

### Watch the WebSocket

```bash
.venv/bin/python -m websockets ws://127.0.0.1:8000/ws
```

This prints every `info`, `state` and `toast` message as the UI receives them. Type a command as one line of JSON to send it.

### The UI

With the backend running, start the UI's dev server and open http://127.0.0.1:5173. It connects to `ws://127.0.0.1:8000/ws` and shows the live game. With the fake camera, make the moves by clicking the screen's board (a piece, then its square; the computer's move too), or with the **Start position** / **Play the computer's move** buttons above it. The UI uses the Pico Grove angle sensor plus Select: turn to move the highlight and press Select to activate. On a laptop, use ← → and Enter. Setup walks through color, difficulty, then the game. Select on-screen Back/Close controls to return:

```bash
cd ui && npm install && npm run dev
```

For physical control testing with a simulated camera, use `CHECKMATE_FAKE=camera` so the real Pico link stays active. `CHECKMATE_FAKE=led` or `all` disables the Pico link and its controls.

Or build it once (`cd ui && npm run build`) and restart the backend: it then serves the UI itself at http://127.0.0.1:8000/, like on the Pi. `?mock=1` shows sample data without a backend; `POST /api/fake/state` shows any phase with the live UI. More in [`ui/README.md`](ui/README.md).

## On the Raspberry Pi

Once:
1. Follow [`pi-setup.txt`](pi-setup.txt) to install Stockfish, set up the venv, and flash the Pico and wire the Grove angle sensor (A0), Select (D20), and matrix data (D16).
2. Connect the Pico to the Pi by USB. Use the shield at 3.3 V for the controls and the external 5 V supply for the matrix, with shared ground and the data level shifter described in [`pi-setup.txt`](pi-setup.txt).
3. Build the UI on a laptop (`cd ui && npm run build`) and copy `ui/dist/` to the Pi. Node.js isn't needed on the Pi.
4. Print the calibration markers (`.venv/bin/python scripts/camera/make_aruco_markers.py`) and place one just outside each corner of the board, in any order, with its sides along the board's edges. At least 3 must be in view to calibrate (4 is best; with 3 the 4th corner is worked out from them). Calibrate with white on the side the white player sits: the pieces decide where a1 is. Or set `camera.manual_corners` in `config.json` instead.

Start the server (every module real) and the game screen in Chromium kiosk mode, on the Pi or over SSH:

```bash
./start.sh --kiosk
```

Or by hand: `.venv/bin/uvicorn checkmate.server:app --host 127.0.0.1 --port 8000`, then `chromium --kiosk http://127.0.0.1:8000/` (on Bookworm the command is `chromium-browser`; over SSH, put `WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000` in front). Alt+F4 closes the kiosk.

**First run: calibrate the camera.** Without `calibration.json`, the start screen says the camera isn't calibrated and `devices.camera` is `"error"`. Put the pieces in the starting position, then press Calibrate in the UI, or:

```bash
curl -X POST localhost:8000/api/command -H 'Content-Type: application/json' -d '{"type": "calibrate"}'
```

It is saved to `calibration.json` and loaded on every later start. Calibrate again whenever the camera or the board moves: **Recalibrate camera** on the game setup screen, before a new game.

**Mirrored camera:** set `camera.flip_horizontal` to `true` in the config used by the server
(`config.local.json` when using `start.sh`, if that file exists), then restart the server.
This reflects captured frames left-to-right before the camera preview, OpenCV, and AI use them.
Existing calibration is adjusted in memory, preserving its square mapping; flipping alone
does not require recalibration. Saved calibration and `manual_corners` stay in the camera's
native, unflipped sensor coordinates. Set the option back to `false` to undo the flip.

**Board border:** the markers sit at the board's outer edge, outside its border. Set `camera.board_inset` to the border's width divided by a square's side (now 0.325" / 0.794" = `0.41`). It doesn't depend on the camera; change it only when the board is reprinted, then calibrate again.

**Piece colors:** set `camera.white_pieces` and `camera.black_pieces` to the colors of the two
sets (`config.json` has red for White and blue for Black; white and black pieces need `"white"`
and `"black"`). Calibration uses them to tell which side White sits on, and the AI is told which
color is which. Calibrate again after changing them, or after updating from a version that
didn't measure the color (its `calibration.json` is ignored).

**Which camera:** `camera.device_index` `"auto"` opens the first USB camera, whichever
`/dev/videoN` it got after being plugged in again or a restart. The server prints the one it
opened: `[camera] opened /dev/video1`.

**What the AI read:** with `classifier` `"ai"`, the server's terminal shows each read, e.g.
`[ai] read #3 sent (the board is still and changed)` and `[ai] read #3 done in 2.1 s: changed
e2 W->., e4 .->W`, or why a read was dropped or failed; each move seen is printed with what read
the board: `[game] move e2e4 seen on the board (read by ai)`.
The LEDs go off for a moment while the picture is taken (their light tints the pieces). A board
that matches no move is read once more by itself (`[game] asked the camera to read the board
again`). Every picture the AI was sent is in `/tmp/checkmate-ai/read_00003.jpg`, with its answer
in `read_00003.txt` (`camera.ai.save_dir`): look there when a move was misread.

**Check the devices:**

```bash
curl -s localhost:8000/api/health                    # {"ok": true, "devices": {"camera": "ok", "engine": "ok", "led": "ok"}}
curl -s localhost:8000/api/camera.jpg -o board.jpg   # what the camera sees, with the grid and the detections
curl -s localhost:8000/api/frame.jpg -o frame.jpg    # the camera frame after the configured flip
curl -s localhost:8000/api/ai.jpg -o ai.jpg          # that frame straightened and labelled for a vision model (after calibration)
```

Or open http://127.0.0.1:8000/api/live: the camera and what it reads (the straightened board with each square's class) as live video, up to 10 frames a second (`?fps=` to lower it), with the AI pictures below, refreshed every 0.5 s. Watching the second picture while touching a piece shows whether its square changes.

To aim the camera before starting the server, use `.venv/bin/python scripts/camera/preview.py` (c = calibrate, q = quit). Stop the server first: only one program can hold the camera.

### Reading the squares with an AI (DeepSeek)

By default the camera tells empty, white and black squares apart by their colors (`camera.classifier` `"opencv"`). With `"ai"`, a vision model reads them instead: each time the board is still and looks different from the last read, the camera sends the straightened board with every square's name written in it to DeepSeek's `deepseek-flash`, and reports the 64 squares it answers. Calibration, which side is white, when the board is still, and the move itself stay as they are. Contract section 2.8 has the details.

1. Get an API key at platform.deepseek.com and put it in a `.env` file at the repository root, which git ignores (never in `config.json`, which is in git):
   ```bash
   cp .env.example .env   # then write the key after DEEPSEEK_API_KEY=
   ```
   A `DEEPSEEK_API_KEY` set in the shell's environment is used instead, if there is one.
2. Try one photo first. It prints the 64 squares the model read and writes `PHOTO_ai.jpg`, the picture it was sent (one paid request):
   ```bash
   .venv/bin/python scripts/camera/try_ai_reader.py board.jpg
   ```
   `board.jpg` from `/api/camera.jpg` before calibrating is the raw frame, or use a test board from `scripts/camera/make_test_board.py`.
3. Switch to the AI while the server runs, also in the middle of a game: **Read the board with AI** in the game screen's Settings, or the **OpenCV / AI** buttons at the top of http://127.0.0.1:8000/api/live. The model first reads the board as it is now (the game waits a few seconds for it); without a key, a toast says so and nothing changes. This lasts until the server restarts; to start with the AI every time, set `"classifier": "ai"` in the `camera` section of `config.json`. `/api/camera.jpg` then shows the board with the squares as the model read them, and http://127.0.0.1:8000/api/live shows the camera frame as live video, with the picture the model gets from it, refreshed every 0.5 s, plus the last picture it was actually sent. The page works with `"opencv"` too (after calibrating), so the straightening and the labels can be checked before switching.

Each move waits for the model's answer (a few seconds) before the game loop sees it. `camera.ai` holds the model, `thinking` (off), `temperature` (0, and `retry_temperature` for the up to `retries` new tries when an answer is unusable), `timeout_s` per request, `retry_s` between failed reads, and `give_up_s` before the camera reports the problem.

## When something is wrong

| You see | Why | What to do |
|---|---|---|
| phase `error`, "Camera problem: can't read the board with the AI: ..." | classifier `"ai"`: no network, `DEEPSEEK_API_KEY` not set or wrong, or the model's answers unusable | check the message; `try_ai_reader.py` on a photo shows the same error; Retry, or set `"classifier": "opencv"` |
| phase `error`, "Engine problem: could not start Stockfish at ..." | Stockfish isn't installed, or is at another path | install it; on a laptop use `CHECKMATE_CONFIG` (above); then Retry |
| phase `error`, "Camera problem: ..." | camera unplugged, or no frames for a few seconds | check the cable, then Retry; Calibrate if it moved |
| start screen: "The camera isn't calibrated" | no `calibration.json` yet | calibrate (above) |
| squares misread after calibrating: empty squares as `W` or `B` on `/api/camera.jpg` | a calibration made in another place or light (a failed calibration keeps the old one), or one small part of the board lit differently (a shadow, glare); the whole picture getting brighter or darker is corrected by the markers | keep the markers in view; remove `calibration.json`, restart and calibrate again |
| `devices.led` is `"error"`, the game goes on | Pico USB disconnected, serial permission missing, firmware outdated, or matrix unpowered | check the Pico USB cable, `dialout` group, `led.port`, firmware, and matrix power. It reconnects by itself within about 2 s; until then the UI shows the computer's moves |
| the setup check never ends | the board isn't in the starting position (`board_problem.squares` says where); with the fake camera, the last game's position | fix those squares; with the fake camera, send the start FEN to `/api/fake/board` |
| `/` returns 404 | no `ui/dist/` | build the UI, or use the API directly |
| `address already in use` | another server is on port 8000 | stop it, or use `--port` |
| a command gets `400 NOT_ALLOWED` | not allowed in the current phase (contract section 5.4); "(starting)" means the game loop is still opening the devices | check `phase` in `/api/state`; right after starting, wait until `/api/state` answers |

Retry from a terminal:

```bash
curl -X POST localhost:8000/api/command -H 'Content-Type: application/json' -d '{"type": "retry"}'
```

## Tests

```bash
.venv/bin/pytest
```

None of them need the hardware. The tests that use the real Stockfish are skipped when it isn't installed.
