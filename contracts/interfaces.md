# CheckMate Interface Contracts (v1)

This file defines **what each module takes in, what it gives back, and how it behaves when something goes wrong**, so that everyone can build and test their part alone and plug it together later.

If you need to change anything here (a field name, a function, a message), tell the people whose module uses it **before** you change your code, then update this file.

---

## 0. Overview

### 0.1 Who owns what

| Module | Owner | Runs on | Language | Delivers |
|---|---|---|---|---|
| Camera + move detection | Harry | Raspberry Pi | Python 3 + OpenCV | `checkmate/camera/`: class `Camera`, `FakeCamera`, functions `detect_move`, `occupancy_from_fen` |
| Engine / game state | Joel | Raspberry Pi | Python 3 + python-chess + Stockfish | `checkmate/engine/`: class `GameEngine`, `FakeGameEngine` |
| LED + hardware controls | Hsin-Chen / Jayden | Pi + Pico | Python 3 + pyserial / MicroPython | Shared USB link in `checkmate/led/`, firmware in `pico/main.py` |
| UI | Jayden | Chromium (kiosk) on the screen beside the board | HTML/JS or TS (any frontend framework) | built static files in `ui/dist/`, talking to the backend over the API in section 5 |
| Backend server + main loop | everyone | Raspberry Pi | Python 3 + **FastAPI** + uvicorn | `checkmate/server/` (FastAPI app), `checkmate/game/` (game loop) |

### 0.2 How the pieces connect

```
                    UI (Jayden): web page in Chromium kiosk
                         ▲
                         │ HTTP + WebSocket, http://127.0.0.1:8000  (section 5)
                         ▼
                         ┌──────────────────────────────┐
                         │  server/ (FastAPI/uvicorn)   │
                         │  game/ (game loop thread)    │
                         │  holds phase, calls modules  │
                         └──┬──────────┬──────────┬─────┘
             function calls │          │          │ function calls
            ┌───────────────┘          │          └───────────────┐
            ▼                          ▼                          ▼
   Camera (Harry)              GameEngine (Joel)          LedController (Hsin-Chen)
   OpenCV, USB webcam          python-chess +                    │ USB serial (LEDs + controls)
                               /usr/games/stockfish              ▼
                                                          Pico + Grove Shield
                                                          D16 → WS2812 matrix
                                                          A0 ← angle, D20 ← Select
```

Rules:
1. **Modules never call each other.** Only the game loop (`checkmate/game/`, called "main" in this file) calls them and passes data between them. For example, the camera never asks the engine for the FEN; main passes the FEN in.
2. **Everything that crosses a boundary is a plain `dict` / `list` / `str` / `int` / `float` / `bool` / `None`**, so it is JSON-serializable. No custom classes, no `chess.Board`, no numpy arrays.
3. **Module functions do not raise exceptions to main.** They return `{"ok": false, "error": CODE, "message": "..."}` instead (section 1.5). The only exception is `__init__`, which may raise if the config is invalid.
4. The engine module holds the **only** game state (`chess.Board`). The camera, LED and UI never keep their own copy of the position.

### 0.3 Lifecycle (same for every Python module)

```python
cam = Camera(config["camera"])          # must not touch hardware yet
cam.start()  -> {"ok": True} | error    # open camera / start Stockfish / open the Pico USB link
...
cam.close()  -> None                    # release hardware; safe to call twice
```
`GameEngine`, `LedController` follow the same `__init__(config) / start() / close()` pattern.

### 0.4 Code layout

Each Python module is a **package** (a folder) under `checkmate/`, split into small files by job. Its `__init__.py` re-exports the public names, so other code only imports from the package and never from the files inside it:
```python
from checkmate.camera import Camera, FakeCamera, detect_move, occupancy_from_fen
from checkmate.engine import GameEngine, FakeGameEngine
from checkmate.led import LedController, FakeLedController
```
- The fake for each module lives in that package as `fake.py`.
- Shared helpers: `checkmate/config.py` (`load_config()`), `checkmate/errors.py` (`err(code, message)` for section 1.5).
- Tests go in `tests/<module>/`, helper scripts (manual tools, not used at runtime) in `scripts/<module>/`.

---

## 1. Shared conventions

### 1.1 Basic formats

| Thing | Format | Example |
|---|---|---|
| Square | lowercase algebraic, `^[a-h][1-8]$` | `"e4"` |
| Move | UCI, lowercase | normal `"e2e4"`, capture `"e4d5"`, castling `"e1g1"` / `"e1c1"` / `"e8g8"` / `"e8c8"`, promotion `"e7e8q"` (`q r b n`) |
| SAN | standard notation, for display only | `"Nf3"`, `"exd5"`, `"O-O"`, `"e8=Q+"` |
| Position | full FEN (6 fields) | `"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"` |
| Color | `"white"` / `"black"` | |
| Occupancy | 64-char string, see 1.2 | |
| Timestamp | `float` seconds from `time.monotonic()` | `1532.41` |
| Elo | `int`, 1320–3190 | `1500` |

`START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"`

### 1.2 Occupancy string

The camera can see **whether a square has a piece and whether it's white or black**, but not which piece it is. So the board is a 64-character string:

- character `i` is square `i` in python-chess order: **a1, b1, …, h1, a2, …, h8** (`chess.square_name(i)`; a1 = 0, h1 = 7, a2 = 8, a8 = 56, h8 = 63)
- `W` = white piece, `B` = black piece, `.` = empty
- always exactly 64 chars, uppercase, nothing else

Starting position:
```
WWWWWWWWWWWWWWWW................................BBBBBBBBBBBBBBBB
└── a1 … h1 ──┘└── a2 … h2 ──┘                  └ a7 … h7 ┘└ a8 … h8 ┘
```
Square `e2` is index `4 + 8*1 = 12`, square `e4` is index `4 + 8*3 = 28`. In general `index = file + 8 * (rank - 1)`, with file a=0 … h=7.

### 1.3 Moves on the physical board

| Move type | Squares that change in occupancy | Example (UCI) |
|---|---|---|
| Normal | 2: from → empty, to → mover's color | `e2e4` |
| Capture | 2: from → empty, to changes from opponent's color to mover's | `e4d5` |
| Castling | 4: king from/to and rook from/to | `e1g1` (rook `h1→f1`), `e1c1` (rook `a1→d1`), `e8g8` (rook `h8→f8`), `e8c8` (rook `a8→d8`) |
| En passant | 3: from → empty, to → mover's, captured pawn's square → empty | `e5f6` removes the pawn on `f5` |
| Promotion | 2 (same as normal or capture), but the pawn is swapped for a new piece | `e7e8q` |

### 1.4 Shared helper: `occupancy_from_fen(fen: str) -> str` (owner: Harry)

Converts a FEN to the occupancy string the camera should see. Everyone uses this in tests and fakes.
```python
occupancy_from_fen(START_FEN)
# "WWWWWWWWWWWWWWWW................................BBBBBBBBBBBBBBBB"
```
It is a plain helper, not a device call: it returns the string directly and raises `ValueError` on a bad FEN. Only pass it `START_FEN` or FENs from the engine.

### 1.5 Errors

Every function returns either its normal result (which includes `"ok": true`) or:
```json
{ "ok": false, "error": "ILLEGAL_MOVE", "message": "e2e5 is not legal in this position" }
```
`message` is for humans and logs; code must only check `error`.

| Code | Returned by | Meaning |
|---|---|---|
| `BAD_REQUEST` | any | wrong argument type or format (e.g. square `"z9"`, occupancy of length 63) |
| `NOT_ALLOWED` | server | UI command not allowed in the current phase (5.4) |
| `NOT_STARTED` | any | `start()` was not called or failed |
| `CAMERA_NOT_READY` | camera | no frames, or not calibrated yet |
| `CALIBRATION_FAILED` | camera | couldn't find the board corners |
| `ILLEGAL_MOVE` | engine | move is not legal in the current position |
| `GAME_OVER` | engine | game has ended; no more moves accepted |
| `NO_GAME` | engine | `new_game` hasn't been called |
| `ENGINE_ERROR` | engine | Stockfish crashed, didn't start, or timed out |
| `LED_DISCONNECTED` | led | Pico USB link unavailable, wrong firmware, serial permission missing, or a timeout |

### 1.6 Config file: `config.json`

One file, one section per module. Each module only reads its own section.
```json
{
  "camera": {
    "backend": "v4l2",
    "device_index": "auto",
    "width": 1280,
    "height": 720,
    "flip_horizontal": false,
    "white_pieces": "red",
    "black_pieces": "blue",
    "calibration_file": "calibration.json",
    "stable_time_s": 0.5,
    "board_inset": 0.41,
    "manual_corners": null,
    "classifier": "opencv",
    "ai": {"model": "deepseek-flash", "thinking": false, "temperature": 0, "retry_temperature": 0.5,
           "retries": 2, "timeout_s": 15, "retry_s": 2, "give_up_s": 15}
  },
  "engine": {
    "stockfish_path": "/usr/games/stockfish",
    "threads": 1,
    "hash_mb": 64,
    "think_time_s": 1.0
  },
  "led": {
    "port": "/dev/serial/by-id/usb-MicroPython_*-if00",
    "reply_timeout_s": 0.5,
    "brightness": 40,
    "max_brightness": 50,
    "size": 16,
    "serpentine": true,
    "rotation": 0,
    "mirror": false
  },
  "server": {
    "host": "127.0.0.1",
    "port": 8000,
    "static_dir": "ui/dist"
  }
}
```
`camera.backend`: `"picamera2"` for the Raspberry Pi camera module, `"v4l2"` for a USB webcam.
`camera.device_index` (`"v4l2"`): a number for `/dev/videoN`, or `"auto"` for the first USB camera in `/dev/v4l/by-id/` (its number changes when it is plugged in again or the Pi restarts; its by-id name doesn't). `"auto"` with no USB camera found, or not on Linux, opens camera 0. The server prints the camera it opened (`[camera] opened /dev/video1`).
`camera.white_pieces`, `camera.black_pieces`: the colors of White's and Black's pieces, one of `white`, `black`, `red`, `orange`, `yellow`, `green`, `blue`, `purple`, `pink`; they must differ. Defaults `"white"` and `"black"`. Calibration finds which side White sits on from them (2.2), and the vision model is told which color is which (2.8). With two of white and black, the sides are told apart by lightness; otherwise by color.
`camera.calibration_file`: a relative path is relative to the repo root.
`camera.flip_horizontal`: boolean, default `false`. When `true`, captured images are reflected left-to-right before previewing or processing them. Saved calibration and `manual_corners` remain in native, unflipped sensor coordinates; the camera reflects their points in memory so toggling the option preserves square identities. Restart to apply a config change; no recalibration is needed solely for the flip. ArUco detection also tries the native frame when a software flip mirrors the marker codes.
`camera.classifier`: `"opencv"` tells empty, white and black squares apart by their colors; `"ai"` has a vision model read them (2.8). This is the one the server starts with; `set_classifier` (5.5) switches it while running, until the next restart. `camera.ai` is only read with `"ai"`; the API key comes from the environment variable `DEEPSEEK_API_KEY`, or else from the git-ignored `.env` file in the repo root, never from this file.
`camera.board_inset`: how far in from the markers' corners the 8×8 squares start, in squares (the width of a border around the squares divided by a square's side), from 0 to under 2, default `0`. The markers sit at the board's outer edge; calibration moves the corners they give this far in, in perspective, before warping. The current board has a 0.325" border and 0.794" squares: `0.41`. It is a proportion of the board, so it stays the same with another camera, resolution or distance; change it only when the board is reprinted. Not applied to `manual_corners`, which are the squares' corners.

`camera.manual_corners`: `null` to find the board with 4 ArUco markers (`DICT_4X4_50`, ids 0, 1, 2, 3, one just outside each board corner in any order, its sides along the board's edges; print them with `scripts/camera/make_aruco_markers.py`; calibration needs at least 3 of them in view: with all 4 their inner corners are the board corners, with 3 the 4th corner is worked out from where the 3 markers' corners are), or 4 `[x, y]` frame pixels of the board corners, in any order, to use instead of markers. Calibration decides which corner is a1 from the pieces (2.2).

---

## 2. Camera: Harry

The camera module turns frames into an occupancy string. It does **not** know chess rules, except inside `detect_move`, which uses python-chess only to list legal moves.

### 2.1 `Camera.start() -> dict`
Opens the camera and starts a background thread that reads frames continuously, so `get_observation()` returns immediately. Loads `calibration_file` if it exists.

| Result | When |
|---|---|
| `{"ok": true, "calibrated": true}` | camera open, calibration loaded |
| `{"ok": true, "calibrated": false}` | camera open, no usable calibration file yet (missing or unreadable); main must call `calibrate()` |
| `{"ok": false, "error": "CAMERA_NOT_READY", ...}` | camera couldn't be opened |

Calling `start()` again while frames are arriving does nothing. If no frame has arrived for 2 s, it closes and reopens the camera (this is what `retry` relies on, section 6).

### 2.2 `Camera.calibrate(occupancy=None) -> dict`
Finds the board in the current frame (e.g. the ArUco markers on the board corners, at least 3 of the 4, or a fixed manual corner list), computes the perspective warp to a top-down 8×8 grid, works out which corner is a1, and saves everything to `calibration_file`. Takes ≤ 5 s. **The board should be in the starting position** while calibrating, so the module can check orientation: White's pieces (`camera.white_pieces`) must be on ranks 1–2. With white and black pieces, White's are the lighter ones; with a colored set, the side whose pieces are closer in color to `camera.white_pieces` is White's, and calibration fails if neither side clearly is (`CALIBRATION_FAILED` names the colors set).

**Mid-game** (the camera was bumped), `occupancy` (1.2) is where the game has the pieces: the board is found the same way, the corner closest to the last calibration's a1 is a1 again, and the squares' colors are learned from `occupancy` instead of the starting position (a class missing on one shade keeps its old color). As a check, the squares must fit `occupancy` best that way round; else `CALIBRATION_FAILED` (the board isn't as the game says, or the camera moved too far: start a new game). Needs a calibration from before (`CALIBRATION_FAILED` otherwise).

Output:
```json
{
  "ok": true,
  "corners_px": [[102, 88], [1180, 95], [1175, 690], [98, 684]],
  "frame_size": [1280, 720],
  "occupancy": "WWWWWWWWWWWWWWWW................................BBBBBBBBBBBBBBBB"
}
```
| Field | Type | Meaning |
|---|---|---|
| `corners_px` | `[[x,y] ×4]` | outer board corners in the raw frame, order: **a1 corner, h1 corner, h8 corner, a8 corner** |
| `frame_size` | `[w, h]` | resolution the calibration was made at |
| `occupancy` | str | what the camera sees right after calibrating, so main/UI can check it |

Errors: `CAMERA_NOT_READY`, `CALIBRATION_FAILED`.

### 2.3 `Camera.get_observation() -> dict`
Returns the latest processed board. Must return in **< 50 ms** (it just reads the result of the background thread).

```json
{
  "ok": true,
  "ts": 1532.41,
  "seq": 1841,
  "stable": true,
  "occupancy": "WWWWWWWWWWWW.WWW............W...................BBBBBBBBBBBBBBBB",
  "low_confidence": ["d5"]
}
```
| Field | Type | Meaning |
|---|---|---|
| `ts` | float | `time.monotonic()` when the frame was taken |
| `seq` | int | frame counter, increases by 1 per processed frame |
| `stable` | bool | `true` only if nothing in the board area has moved for `stable_time_s` (default 0.5 s), i.e. no hand over the board. **Main only uses stable observations.** |
| `occupancy` | str | 64-char string (1.2). When `stable` is `false`, this is the last frame's best guess and must not be trusted. |
| `low_confidence` | list of squares | squares where the classifier isn't sure. Can be empty. |

`stable` is checked square by square, so a hand over even one or two squares makes it `false`. A hand that stays completely still for `stable_time_s` can't be told apart from a piece; `detect_move` then usually returns `invalid`, and the next stable observation is checked again.

Errors: `CAMERA_NOT_READY` (not started, not calibrated, calibrated at a different resolution than the camera now gives, or no frames for 2 s).

### 2.4 `Camera.get_debug_image() -> bytes | None` (optional, nice to have)
JPEG of the warped top-down board with the grid and detected colors drawn on. The UI can show it on a "camera check" screen. Before calibration it is the raw camera frame, so the camera can be aimed. `None` if there's no frame.

`Camera.get_frame_image() -> bytes | None`: JPEG of the latest camera frame after `flip_horizontal` is applied. `None` before the first frame.

`Camera.get_ai_image(sent=False) -> bytes | None`: JPEG of the picture the vision model gets (2.8), made from the current frame: straightened, edges grayed, squares labelled. `None` before calibration. With `sent=True`, the last picture actually sent with `classifier` `"ai"` (`None` if none). `FakeCamera` returns `None` for both.

`Camera.set_classifier(classifier) -> dict`: switches between `"opencv"` and `"ai"` while running, also in the middle of a game, from the next frame on; `Camera.classifier` is the one in use. Switching to `"ai"` makes the model read the board as it is now before the next stable observation. Returns `{"ok": true, "classifier": "ai"}`; errors: `AI_UNAVAILABLE` (switching to `"ai"` without `DEEPSEEK_API_KEY`), `BAD_REQUEST` (another name). `FakeCamera` only remembers it.

### 2.5 `detect_move(fen: str, occupancy: str) -> dict` (pure function)
Works out what move was made, given the **position before the move** and a **stable** occupancy after it. No camera or hardware access, so it can be unit-tested on a laptop.

How it should work: for every legal move in `fen`, compute the occupancy after that move (push it on a copy of the board, then `occupancy_from_fen`), and compare with the given occupancy.

| `status` | When | Other fields |
|---|---|---|
| `"move"` | exactly one legal move matches | `move`: UCI string |
| `"promotion"` | a pawn reached the last rank; all 4 promotion moves give the same occupancy | `candidates`: 4 UCI strings, `from`, `to` |
| `"no_change"` | occupancy equals `occupancy_from_fen(fen)` | none |
| `"invalid"` | no legal move matches | `changed_squares`: list of squares that differ from `occupancy_from_fen(fen)` |

```json
{ "ok": true, "status": "move", "move": "e2e4" }
{ "ok": true, "status": "promotion", "from": "e7", "to": "e8", "candidates": ["e7e8q", "e7e8r", "e7e8b", "e7e8n"] }
{ "ok": true, "status": "no_change" }
{ "ok": true, "status": "invalid", "changed_squares": ["e2", "e5"] }
```
Errors: `BAD_REQUEST` (bad FEN, or occupancy not 64 chars of `W B .`).

Main uses it in two places:
- **Human's move:** `detect_move(engine.state()["fen"], obs["occupancy"])`
- **Checking the human played the engine's move:** same call; it's correct if `status == "move"` and `move == engine_move["move"]`, or (engine promotion) `status == "promotion"` and `engine_move["move"] in candidates`.

### 2.6 Test cases for `detect_move` (all generated and checked with python-chess 1.11.2)

| Case | `fen` (before) | `occupancy` (after) | Expected |
|---|---|---|---|
| Normal | `rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1` | `WWWWWWWWWWWW.WWW............W...................BBBBBBBBBBBBBBBB` | `move`, `e2e4` |
| Capture | `rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2` | `WWWWWWWWWWWW.WWW...................W............BBB.BBBBBBBBBBBB` | `move`, `e4d5` |
| Castling | `r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4` | `WWWW.WW.WWWW.WWW.....W....W.W.....B.B.....B.....BBBB.BBBB.BBB.BB` | `move`, `e1g1` |
| En passant | `rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3` | `WWWWWWWWWWWW.WWW...................B.........W..BBB.B.BBBBBBBBBB` | `move`, `e5f6` |
| Promotion | `8/4P1k1/8/8/8/8/6K1/8 w - - 0 1` | `..............W.......................................B.....W...` | `promotion`, `e7e8q/r/b/n` |
| No change | `START_FEN` | `WWWWWWWWWWWWWWWW................................BBBBBBBBBBBBBBBB` | `no_change` |
| Invalid (pawn put on e5) | `START_FEN` | `WWWWWWWWWWWW.WWW....................W...........BBBBBBBBBBBBBBBB` | `invalid`, `changed_squares: ["e2","e5"]` |

### 2.7 Fake camera (for teammates without hardware)
`FakeCamera` has the same methods. Tests set `fake.occupancy = "..."` and `fake.stable = True/False`, and `get_observation()` returns them. `calibrate()` always succeeds.

### 2.8 Technical notes (from official docs)
- Raspberry Pi OS uses libcamera. For the Pi camera module, capture with **Picamera2** (`picam2.capture_array()`); `cv2.VideoCapture(0)` usually does **not** work with it. USB webcams work with `cv2.VideoCapture(0, cv2.CAP_V4L2)`.
- In Picamera2, format `"RGB888"` gives pixels in **B, G, R** order, which is what OpenCV expects. The default preview format `XBGR8888` has 4 channels.
- `apt install python3-opencv` on Bookworm gives OpenCV 4.6 (old ArUco API, `cv2.aruco.detectMarkers`). `cv2.aruco.ArucoDetector` needs ≥ 4.7 (pip `opencv-python` in a venv created with `--system-site-packages`, so Picamera2 stays visible).
- Lock exposure and white balance after warm-up (`AeEnable`/`AwbEnable` = False), so the classification doesn't drift when lighting changes.
- Each square is measured in the middle half of it (the base of a tall piece stands there; its top leans away): the lightness's mean and spread, and the mean color (LAB `a`, `b`). Calibration learns what an empty square, a White piece and a Black piece look like there from the starting position, separately for dark and light squares, and later frames are matched to the nearest. The color tells apart pieces of similar lightness (red and green) and a dark piece on a dark square. Calibration files from before the color was measured are ignored (`"calibrated": false`), so calibrate again.
- Every frame, the squares' brightness is matched to the calibration frame through the black and white of the ArUco markers seen at calibration (their places and levels are saved with the calibration), so the whole picture getting brighter or darker (room light, a screen's brightness) doesn't change the classes. A change in one place only (a shadow, an LED lighting a square) isn't corrected, and neither is anything with `manual_corners` (no markers). Calibration files from before this are ignored (`"calibrated": false`), so calibrate again.
- With `camera.classifier` `"ai"`, a vision model reads the squares instead of the color classification (`checkmate/camera/ai_reader.py`). The camera still finds the board, which side is white and when the board is still; `get_observation()` keeps its shape. When the board has been still for `stable_time_s` and looks different from the board last read, the camera sends one picture: the board straightened with a1 at the bottom left, half a square of the frame around it, a grid, and each square's name in its top-left corner. The model answers `"."`, `"W"` or `"B"` for each of the 64 squares, and whether a hand or another object hides the board. Until the board as it is now has been read, `stable` is `false`, so the game loop waits as it does while a hand is over the board; an answer is dropped if anything moved meanwhile, and an obstructed picture waits for the next motion. `low_confidence` is empty. DeepSeek's JSON mode only promises valid JSON, so the answer is checked (all 64 squares, known values) and asked again when unusable. Reads failing for `camera.ai.give_up_s` make `get_observation()` return `CAMERA_NOT_READY` ("can't read the board with the AI: ...") until a read works again. The prompt names the pieces by `camera.white_pieces` and `black_pieces` ("W": a red piece), and an answer of a color's name counts as that side. Each read prints a line in the server's terminal: `[ai] read #3 sent (the board is still and changed)`, then `done in 2.1 s: changed e2 W->., e4 .->W`, or why it was dropped, waited (a hand) or failed; and the game loop prints each move it sees with what read the board (`[game] move e2e4 seen on the board (read by ai)`). The LEDs are turned off while the picture is taken (the game loop gives the camera `set_lights()`): a lit square washes out the piece on it and tints its neighbours. Turning them off and on isn't taken for motion. When what was read matches no legal move, or not the computer's move, the game loop asks the camera to read the same board once more (`Camera.reread()`, at `retry_temperature`), so a misread doesn't wait for someone to touch a piece. Every picture sent is saved with the answer as `read_00042.jpg` and `.txt` in `camera.ai.save_dir` (default `/tmp/checkmate-ai`, the last 200; `null` to not save).

---

## 3. Engine / game state: Joel

`GameEngine` wraps one `chess.Board` (the **only** game state in the system) and a local Stockfish started with `chess.engine.SimpleEngine.popen_uci(config["stockfish_path"])`.

### 3.1 `GameEngine.start() -> dict`
Starts Stockfish and sets `Threads` and `Hash` from config.
```json
{ "ok": true, "engine_name": "Stockfish 17", "elo_min": 1320, "elo_max": 3190 }
```
`elo_min` / `elo_max` are read from `engine.options["UCI_Elo"]` (they depend on the Stockfish version: 1320–3190 from Stockfish 16 on). The UI uses them for the difficulty slider.
Errors: `ENGINE_ERROR` (binary not found or didn't start).

### 3.2 `GameEngine.new_game(human_color: str, elo: int, mode: str = "play") -> dict`

| Param | Type | Meaning |
|---|---|---|
| `human_color` | `"white"` / `"black"` | color the human plays |
| `elo` | int | engine strength; clamped to `[elo_min, elo_max]`. Sets `UCI_LimitStrength = true`, `UCI_Elo = elo`. |
| `mode` | `"play"` / `"practice"` | both modes provide position evaluation and latest-move ratings; `practice` is the training experience (conversational trainer API to be agreed separately) |

Resets the board to `START_FEN`. Returns `state()`. Errors: `BAD_REQUEST`, `ENGINE_ERROR`.

Suggested difficulty presets for the UI:

| Label | Elo |
|---|---|
| Beginner | 1320 |
| Casual | 1500 |
| Club | 1800 |
| Strong | 2200 |
| Max | 3190 |

### 3.3 `GameEngine.state() -> dict`
Never fails once a game exists (otherwise `NO_GAME`). Cheap: no Stockfish call.
```json
{
  "ok": true,
  "fen": "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1",
  "turn": "black",
  "human_color": "white",
  "elo": 1500,
  "mode": "play",
  "fullmove_number": 1,
  "moves_uci": ["e2e4"],
  "moves_san": ["e4"],
  "last_move": "e2e4",
  "in_check": false,
  "check_square": null,
  "game_over": false,
  "result": null,
  "termination": null
}
```
| Field | Type | Meaning |
|---|---|---|
| `fen` | str | current position |
| `turn` | color | side to move |
| `moves_uci` / `moves_san` | list | full move history, same length |
| `last_move` | UCI or `null` | last move played |
| `in_check` | bool | side to move is in check |
| `check_square` | square or `null` | square of the king in check (for the `check` LED) |
| `game_over` | bool | from `board.outcome(claim_draw=True)` or resignation |
| `result` | `"1-0"` / `"0-1"` / `"1/2-1/2"` / `null` | |
| `termination` | str or `null` | `"CHECKMATE"`, `"STALEMATE"`, `"INSUFFICIENT_MATERIAL"`, `"THREEFOLD_REPETITION"`, `"FIFTY_MOVES"`, `"FIVEFOLD_REPETITION"`, `"SEVENTYFIVE_MOVES"`, `"RESIGNATION"` (python-chess `Termination` names, plus `RESIGNATION`) |

Use `claim_draw=True` so threefold and fifty-move draws end the game automatically; nobody can press "claim draw" on a physical board.

### 3.4 `GameEngine.push_move(uci: str) -> dict`
Applies a move to the board: the human's move, or the engine's move **after** the camera confirmed it was played.
```json
{ "ok": true, "san": "e4", "state": { "...": "same as state()" } }
{ "ok": false, "error": "ILLEGAL_MOVE", "message": "e2e5 is not legal" }
```
Errors: `BAD_REQUEST` (not UCI), `ILLEGAL_MOVE`, `GAME_OVER`, `NO_GAME`.

### 3.5 `GameEngine.get_engine_move() -> dict`
Asks Stockfish for its move in the current position, using `chess.engine.Limit(time=think_time_s)`. **Does not apply it.** Blocks for about `think_time_s` (≤ `think_time_s + 2` s worst case).
```json
{
  "ok": true,
  "move": "e1g1",
  "san": "O-O",
  "from": "e1",
  "to": "g1",
  "rook_from": "h1",
  "rook_to": "f1",
  "capture_square": null,
  "promotion": null
}
```
| Field | Type | Meaning |
|---|---|---|
| `move` | UCI | the move |
| `from` / `to` | square | where the moving piece starts and ends (for castling, the king) |
| `rook_from` / `rook_to` | square or `null` | only for castling |
| `capture_square` | square or `null` | square of the captured piece. Equals `to` for a normal capture; for en passant it's the pawn's actual square (e.g. `e5f6` → `"f5"`) |
| `promotion` | `"q"`/`"r"`/`"b"`/`"n"`/`null` | piece the pawn becomes; the human must swap the pawn for that piece |

Errors: `ENGINE_ERROR` (crash or timeout; main may call `start()` again and retry), `GAME_OVER`, `NO_GAME`.
Note: python-chess's built-in timeout only applies when `Limit.time` is set, so **always** set it.

### 3.6 `GameEngine.get_hint() -> dict`
Best move for the side to move (the human). Same fields as `get_engine_move()`. Blocks ≤ `think_time_s`. Uses full strength (not the limited Elo).

### 3.7 `GameEngine.rate_last_move() -> dict`
Rates the last confirmed move played, by either the human or the bot, in both `play` and `practice` modes. Run only after `push_move()` succeeds; a suggested bot move is not yet a played move. Use full-strength analysis, independent of the bot's selected playing Elo. Scores are in centipawns from **White's point of view**.
```json
{
  "ok": true,
  "played": "f2f3",
  "played_san": "f3",
  "best": "g1f3",
  "best_san": "Nf3",
  "score_before": 30,
  "score_after": -45,
  "mate_before": null,
  "mate_in": null,
  "cp_loss": 75,
  "rating": "inaccuracy"
}
```
| Field | Meaning |
|---|---|
| `score_before` / `score_after` | evaluation before and after the move (White's POV); `null` if it's a forced mate |
| `mate_before` | signed int if there was a forced mate before the move (positive = White mates), else `null`. When this or `mate_in` is set, describe the mate from these fields and do not show `cp_loss` (a mate is scored as ±100000 cp internally, so `cp_loss` is huge). |
| `mate_in` | signed int if there is a forced mate after the move (positive = White mates), else `null` |
| `cp_loss` | how much worse the move was than the best move, from the mover's side, ≥ 0 |
| `rating` | `"best"` (≤ 10), `"good"` (≤ 50), `"inaccuracy"` (≤ 100), `"mistake"` (≤ 300), `"blunder"` (> 300). Thresholds on `cp_loss`; Joel may tune them. |

Blocks ≤ 2 × `think_time_s`. Errors: `NO_GAME`, `ENGINE_ERROR`, `BAD_REQUEST` (no moves yet).

### 3.8 `GameEngine.resign(color: str) -> dict`
Ends the game: `result` = the other side wins, `termination` = `"RESIGNATION"`. Returns `state()`.

### 3.9 Fake engine
`FakeGameEngine` uses python-chess with no Stockfish: `get_engine_move()` and `get_hint()` return the first legal move (or a random one), and `rate_last_move()` always returns `"good"`. Everything else behaves the same.

### 3.10 Technical notes
- `sudo apt install stockfish` → `/usr/games/stockfish`. Bookworm ships Stockfish 15.1 (Elo range 1350–2850); Trixie ships 17 (1320–3190). That's why the range is read at start.
- Pi defaults: `Threads` 2 (leave cores for OpenCV), `Hash` 64 MB, think time 1–2 s.
- Don't set `MultiPV` or `Ponder` with `configure()`; python-chess manages them.
- `SimpleEngine` is thread-safe, but don't modify a `Board` while a call using it is running.

---

## 4. LED: Hsin-Chen

The Pico drives the WS2812 matrix on the Grove shield D16 (GP16) and samples the angle sensor on A0 (GP26/ADC0) plus Select on D20 (GP20). One USB serial connection carries LED commands and controls between the Pi and Pico. The camera, screen, Stockfish, and game loop run on the Pi.

### 4.1 Pi side: `LedController`

| Method | Returns | Meaning |
|---|---|---|
| `start()` | `{"ok": true, "fw": "checkmate-pico 2.0"}` or `LED_DISCONNECTED` | opens the Pico USB connection and verifies the firmware. If it fails, the controller keeps retrying in the background; the game works without LEDs. |
| `show(squares: list)` | `{"ok": true}` / error | **replaces** everything lit with this list |
| `clear()` | `{"ok": true}` / error | all LEDs off |
| `set_brightness(percent: int)` | `{"ok": true}` / error | 0–100 |
| `self_test()` | `{"ok": true}` / error | lights a1, h1, h8, a8 one by one (about 2 s), to check orientation |
| `is_connected()` | bool | the Pico is answering USB requests |
| `close()` | None | |

**Every method returns quickly and never raises.** If the Pico is unavailable or a request times out, they return `LED_DISCONNECTED` and the game continues.

`squares` items:
```python
led.show([
    {"sq": "e7", "role": "engine_from"},
    {"sq": "e5", "role": "engine_to"},
])
```
| Field | Type | Meaning |
|---|---|---|
| `sq` | square | which square |
| `role` | role name (table below) | why it's lit; the role decides the color |

The same square must not appear twice.

### 4.2 Roles → colors

`checkmate/led/matrix.py` owns this table and is uploaded as `matrix.py` to the Pico beside `main.py`. The Pi sends role names and the Pico renders them. Colored light tints the pieces on its square, and the camera tells the sides apart by color, so with `camera.classifier` `"ai"` the camera turns the LEDs off while it takes the picture to read (2.8); with `"opencv"` a lit square can be misread. On a single-color matrix every role is just "on". Nothing blinks: the camera takes a blinking square for motion and would never see the board still, so it couldn't read the fix of a wrong move.

| Role | Used for | Color (R,G,B) | Effect |
|---|---|---|---|
| `engine_from` | square the computer's piece moves from; also a piece the human must remove (en passant pawn) | `0, 0, 255` blue | steady |
| `engine_to` | square the computer's piece moves to | `0, 255, 0` green | steady |
| `hint_from` | hint source | `0, 255, 255` cyan | steady |
| `hint_to` | hint destination | `255, 255, 0` yellow | steady |
| `error` | squares that don't match (wrong move, wrong setup) | `255, 0, 0` red | steady |
| `check` | king in check | `255, 128, 0` orange | steady |
| `last_move` | last move played | `40, 40, 40` dim white | steady |

What main sends for the computer's move (`m = engine.get_engine_move()`):

| Move | Squares sent |
|---|---|
| Normal / capture | `m.from` → `engine_from`, `m.to` → `engine_to` |
| Castling | `m.from`, `m.rook_from` → `engine_from`; `m.to`, `m.rook_to` → `engine_to` |
| En passant | `m.from`, `m.capture_square` → `engine_from`; `m.to` → `engine_to` |
| Promotion | same as normal; UI tells the human which piece to put down |

### 4.3 Pico USB protocol and wiring

- Seeed Grove Shield for Pi Pico uses D16/GP16 for matrix data, D20/GP20 for Grove Button, and A0/GP26/ADC0 for the Grove Rotary Angle Sensor. Set the shield to 3.3 V for Pico-safe analog input. Power the 16×16 WS2812 matrix from its external 5 V supply with a shared ground and suitable data level shifting.
- The matrix remains 256 LEDs, four per chess square. `matrix.py` maps each square through the configured serpentine/rotation/mirror layout. Host LED config is sent on every connection. Firmware accepts size 16 and caps brightness at 50% even if a higher maximum is requested.
- The Pi opens `led.port` (glob or explicit USB serial path), falling back to `/dev/ttyACM0` when present. Exactly one backend process owns that port. The Pi GPIO input service is disabled during migration, as described in `pi-setup.txt`.
- USB CDC uses 115200 baud in pyserial, one JSON object per line. Commands carry an integer `id`; replies echo it and contain `ok`, or `error` and `message`. Request timeout defaults to 0.5 s, with one retry using the same id. The link reconnects every 2 s and restores layout, brightness, and the last pattern.

| Command | Additional fields | Reply fields beyond `id` and `ok` |
|---|---|---|
| `ping` | none | `fw: "checkmate-pico 2.0"` |
| `configure` | `size`, `serpentine`, `rotation`, `mirror`, `max_brightness` (optional, defaults apply) | none |
| `set` | `squares: [{sq, role}, ...]` | none |
| `clear` | none | none |
| `brightness` | `value` (integer 0–100) | none |
| `test` | none | none |
| `inputs` | none | `adc` (integer 0–65535), `presses` (integer wrapping at 2^30) |

The firmware samples inputs continuously, including while processing LED commands. The Grove Button is active HIGH with 30 ms debounce and one counter increment per press. `inputs` does not reset that counter, so a retry cannot duplicate a click. The host polls at 20 Hz and seeds the counter on reconnect, avoiding stale Select events. Angle filtering and UI hysteresis suppress noise. Physical controls are active when the real LED/Pico module is active, including `CHECKMATE_FAKE=camera`. Faking `led` also disables this USB link.

`LedController.set_input_callback(callback)` is installed by the server before `start()`. The callback publishes `{type: "input", position: 0..1, select: boolean}` to the UI WebSocket when the angle changes or a press arrives. On client connection the hub sends the latest angle with `select: false`. The UI maps the full bounded knob travel across the active screen's enabled controls, or across the move-history scroll range while browsing. Select follows the existing Enter handler. Keyboard Left/Right navigation still cycles through controls.

LED rendering runs on the Pico. Self-test lights a1 red, h1 green, h8 blue, and a8 white for 0.5 s each. Upload `pico/main.py` and the shared `checkmate/led/matrix.py` (as `matrix.py`) using the steps in `pico/README.md`.

### 4.4 Fake LED
`FakeLedController` has the same methods, always returns `{"ok": true}`, and prints the board as an 8×8 text grid (rank 8 on top) with role letters, so teammates can see what would be lit.

### 4.5 Technical notes
- A data-capable USB cable and the Pi user's `dialout` membership are required. Stop the backend before firmware upload, Thonny, or standalone serial diagnostics.
- Use the same serial port for LEDs and controls. `LedController` serializes requests with one lock and polls inputs from its background thread.
- Power the matrix from its external supply. At full white, 256 WS2812 LEDs can draw approximately 15 A. Keep the firmware brightness cap and shared ground, and size the supply for the actual load.

---

## 5. UI: Jayden

The UI **shows state and sends commands**. It never decides anything about the game itself: no legal-move checking, no clock, no game state of its own.

**Input is a bounded Grove Rotary Angle Sensor and one Grove Button on the Pico shield.** Angle/Select messages arrive over the shared USB link and UI WebSocket (4.3). Turn to move focus and press Select to activate, including Back, Close, and Flip display. Keyboard Left/Right/Enter remains available for laptop testing. See [the Pi setup](../pi-setup.txt).

### 5.1 Backend: FastAPI server (`checkmate/server/`)

The backend is a **FastAPI** app run by uvicorn on the Pi:
```
uvicorn checkmate.server:app --host 127.0.0.1 --port 8000
```
Chromium opens `http://127.0.0.1:8000/` in kiosk mode. The server only listens on `127.0.0.1`, so it's not reachable from the network (change `host` to `0.0.0.0` only for debugging from a laptop).

| Method | Path | Request | Response | Purpose |
|---|---|---|---|---|
| `GET` | `/` and `/assets/...` | none | the UI's built files from `static_dir` (`ui/dist`) | serves the frontend (FastAPI `StaticFiles`, `html=True`) |
| `WS` | `/ws` | UI → server: command messages (5.5) | server → UI: `info`, `state`, `toast` messages (5.2, 5.3, 5.6) | **main channel**: live updates and commands |
| `GET` | `/api/info` | none | the `info` object (5.2) | same data as over WebSocket, for debugging |
| `GET` | `/api/state` | none | the current `state` object (5.3) | same data as over WebSocket, for debugging / first load |
| `POST` | `/api/command` | JSON body = one command (5.5) | `200 {"ok": true}` or `400 {"ok": false, "error": "BAD_REQUEST" \| "NOT_ALLOWED", "message": "..."}` | send a command without WebSocket (testing with `curl`) |
| `GET` | `/api/camera.jpg` | none | `image/jpeg` from `camera.get_debug_image()`, or `404` if no frame | camera-check screen |
| `GET` | `/api/frame.jpg` | none | `image/jpeg` from `camera.get_frame_image()`, or `404` if no frame | the camera frame as it is |
| `GET` | `/api/ai.jpg` | `?sent=1` optional | `image/jpeg` from `camera.get_ai_image()` (the current frame as the vision model would get it), with `?sent=1` the last picture sent; `404` before calibration / if none | the picture the vision model gets (2.8) |
| `GET` | `/api/live` | none | an HTML page | the camera frame and what the camera reads (`camera.jpg`) as live video over `/api/live/video` (`?fps=`, 1 to 10), and `ai.jpg` plus the last picture sent to the model, refreshed every 0.5 s (`?ms=` to change) |
| `WS` | `/api/live/video` | `?kind=frame\|board\|ai` (default `frame`; `board` is the `camera.jpg` picture), `?fps=` (1 to 10, default 10) | one binary message per JPEG, as `frame.jpg` / `camera.jpg` / `ai.jpg` would return it; nothing while there is no picture; an unknown `kind` is closed with code 1008 | live video for `/api/live`; at most 10 fps, since the game loop answers picture requests once per step |
| `GET` | `/api/health` | none | `{"ok": true, "devices": {"camera": "ok", "engine": "ok", "led": "error"}}` | quick device check |

Example with curl:
```
curl -X POST http://127.0.0.1:8000/api/command -H 'Content-Type: application/json' \
     -d '{"type": "start_game", "human_color": "white", "elo": 1500, "mode": "play"}'
```

**WebSocket rules (`/ws`)**
- Each text message is one JSON object with a `"type"` field.
- On connect, the server immediately sends `info`, then the current `state`. After that it sends a new full `state` **every time anything changes**. The UI always renders the newest `state` and never merges partial updates.
- Several clients may connect (e.g. the screen plus a laptop for debugging); all get the same messages.
- If the connection drops, the UI reconnects every 1 s and shows "Connecting…" meanwhile.

**Threads inside the backend**
- uvicorn runs the FastAPI app (asyncio) in the main thread.
- The game loop (section 6) runs in **one background thread**, started in FastAPI's `lifespan` handler at startup and stopped at shutdown. That thread is the only one that calls `Camera`, `GameEngine` and `LedController`, so module code doesn't need locks.
- Commands from `/ws` or `/api/command` are checked for format, then put into a `queue.Queue`; the game loop takes them out.
- When the game loop builds a new `state`, it sends it to all WebSocket clients with `asyncio.run_coroutine_threadsafe(broadcast(state), loop)`. Never call module functions from `async` route handlers (they block).

**Frontend development (Jayden)**
- Develop on a laptop with the frontend's own dev server (e.g. Vite at `http://localhost:5173`), connecting to `ws://<pi-or-fake-server>:8000/ws`. The server enables CORS for `http://localhost:5173` in development.
- For the Pi, build the UI (`npm run build`) into `ui/dist/`; FastAPI serves it, so no Node.js is needed on the Pi.

### 5.2 Main → UI: `info` (once per connection)
```json
{ "type": "info", "version": "1", "elo_min": 1320, "elo_max": 3190, "engine_name": "Stockfish 17" }
```

### 5.3 Main → UI: `state`
```json
{
  "type": "state",
  "phase": "engine_move_pending",
  "mode": "play",
  "fen": "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
  "human_color": "black",
  "turn": "white",
  "elo": 1500,
  "moves_san": ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5"],
  "last_move": "f8c5",
  "in_check": false,
  "engine_move": {
    "move": "e1g1", "san": "O-O", "from": "e1", "to": "g1",
    "rook_from": "h1", "rook_to": "f1", "capture_square": null, "promotion": null
  },
  "promotion": null,
  "hint": null,
  "rating": null,
  "evaluation": null,
  "board_problem": null,
  "result": null,
  "termination": null,
  "message": "Play the computer's move: O-O (e1→g1, rook h1→f1)",
  "devices": { "camera": "ok", "engine": "ok", "led": "ok" },
  "classifier": "opencv"
}
```
| Field | Type | Meaning |
|---|---|---|
| `phase` | str | see 5.4 |
| `mode` | `"play"` / `"practice"` / `null` | `null` before a game starts |
| `fen` | str or `null` | authoritative position (draw the board from this). `null` before a game starts |
| `human_color`, `turn` | color or `null` | |
| `elo` | int or `null` | |
| `moves_san` | list | move list for display |
| `last_move` | UCI or `null` | highlight on the on-screen board |
| `in_check` | bool | |
| `engine_move` | dict or `null` | set only in `engine_move_pending`; same fields as `get_engine_move()` (3.5) without `ok` |
| `promotion` | dict or `null` | set only in `promotion_choice`: `{"from": "e7", "to": "e8", "choices": ["q","r","b","n"]}` |
| `hint` | dict or `null` | last requested hint, same fields as `get_hint()` without `ok`; cleared after the next move |
| `rating` | dict or `null` | both modes: rating of the latest confirmed move (human or bot), same fields as `rate_last_move()` (3.7) without `ok`; `played` must match `last_move` |
| `evaluation` | dict or `null` | both modes: evaluation of the current confirmed position; see 5.3.1 |
| `board_problem` | dict or `null` | physical board doesn't match: `{"squares": ["e2","e5"], "text": "Board doesn't match. Put the pieces back."}` |
| `result`, `termination` | | same as `engine.state()` |
| `message` | str | one short line to show the user |
| `devices` | dict | each of `camera`, `engine`, `led` is `"ok"` or `"error"` |
| `classifier` | `"opencv"` / `"ai"` | how the camera reads the squares now (2.8); changed by `set_classifier` |

### 5.3.1 Position evaluation and move feedback (both modes)

**Integration addition agreed with Jayden:** engine owner Joel and the backend/game-loop owners need to implement this behavior. This contract update does not mean the engine or server already supplies it.

```json
{
  "fen": "rnbqkbnr/pppppppp/8/8/8/5P2/PPPPP1PP/RNBQKBNR b KQkq - 0 1",
  "score_cp": -45,
  "mate_in": null
}
```

- `fen` identifies the position evaluated and must equal the enclosing `state.fen`.
- `score_cp` is an integer in centipawns from White's point of view. Positive favors White; negative favors Black. The UI divides by 100 for a signed pawn-unit label (e.g. `-45` → `−0.45`). It is not a win percentage or a move-quality rating.
- `mate_in` is a signed integer for a forced mate, positive for White mating and negative for Black mating; `score_cp` is then `null`. Check for `null` explicitly rather than truthiness; a terminal mate may be zero, in which case use `result`/`termination` for the winner.
- Main derives `evaluation` from a successful `rate_last_move()` result: current `fen`, `score_after` → `score_cp`, and `mate_in`. No additional engine method is required for this first version.
- Before the first move, evaluation and rating may be `null`. After every successful `push_move`, clear the previous evaluation and rating before publishing the new position, then publish the new analysis when available. Do not display an old score against a new position. Initial-position analysis can be added later.
- If move analysis fails, keep these fields `null`, optionally send a warning toast, and continue the game if move generation and other required functions still work. The UI shows “Analysis unavailable” or a neutral unavailable marker, never a fabricated `0.00`.
- The UI labels feedback as the **latest move**, includes `played_san`, and identifies the mover from the confirmed move history. Ratings are engine-based categories from 3.7, not Chess.com's proprietary classifications or a percentage accuracy score.
- Display preferences may hide the evaluation bar or move feedback locally; this does not change the backend game mode or require a command.

### 5.4 Phases: what the UI shows and which commands it may send

| `phase` | Meaning | UI shows | Commands allowed |
|---|---|---|---|
| `idle` | no game | start screen: color (white / black / random), difficulty (slider `elo_min`–`elo_max` or presets), mode (play / practice) | `start_game`, `calibrate` |
| `calibrating` | camera calibration running | spinner, "Put the pieces in the starting position" | none |
| `setup_check` | game created; waiting until the physical board matches the start position | "Set up the board"; wrong squares from `board_problem` | `cancel`, `recheck` |
| `human_turn` | waiting for the human's move | "Your move", hint button | `hint`, `resign`, `cancel`, `recheck`, `calibrate` |
| `engine_thinking` | Stockfish is computing | "Bot's turn — thinking…" with spinner | `resign`, `cancel` |
| `engine_move_pending` | LEDs show the computer's move; waiting for the human to play it on the board | "Bot's turn — play the bot's move"; `engine_move` big and clear (SAN + from→to, rook for castling, removed pawn for en passant, new piece for promotion) | `resign`, `cancel`, `recheck`, `calibrate` |
| `promotion_choice` | human promoted a pawn; camera can't tell which piece | Q / R / B / N buttons | `promote`, `cancel` |
| `game_over` | game ended | `result`, `termination`, move list | `start_game`, `cancel` |
| `error` | camera or engine failed | `message`, `devices` | `retry`, `calibrate`, `cancel` |

`set_classifier` is also allowed in every phase but `calibrating`, so the board reading can be switched in the middle of a game; the phase doesn't change.

`board_problem` can also be set in `human_turn` and `engine_move_pending` (illegal move or the computer's move played wrong), once the board has stayed that way for 2.5 s: a capture or castling passes through positions that are no move yet. The phase stays the same; the UI shows a warning until it goes back to `null`. Its `text` says what to do on each wrong square to get to the expected board, naming the pieces by their color (`camera.white_pieces` / `black_pieces`): "That's not the computer's move. Fix the marked squares. Put the blue bishop on f1. Take the piece off d2." (up to 4 squares; the rest are listed). A board that matches no move is read once more by the camera by itself; if the board is right but still marked, the UI's **Check again** button sends `recheck`.

The main instruction follows `phase`, not a UI timer or locally predicted move. Only show “Your turn” in `human_turn`. Keep the confirmed board position visible during `engine_move_pending`; highlight the requested move without moving the on-screen pieces ahead of camera confirmation. Setup, promotion, connection loss, errors, and game-over instructions take priority over ordinary turn text.

### 5.5 UI → Main: commands

| `type` | Fields | Meaning |
|---|---|---|
| `start_game` | `human_color`: `"white"`/`"black"`/`"random"`, `elo`: int, `mode`: `"play"`/`"practice"` | new game → `setup_check` |
| `hint` | none | ask for a hint → `state.hint` is set and the hint squares light up |
| `promote` | `piece`: `"q"`/`"r"`/`"b"`/`"n"` | answer in `promotion_choice` |
| `resign` | none | human resigns → `game_over` |
| `cancel` | none | abandon the current game → `idle` |
| `calibrate` | none | run camera calibration → `calibrating` → back to the phase it came from. In `human_turn` and `engine_move_pending` it calibrates with the game's position (`Camera.calibrate(occupancy)`, 2.2): the pieces must be as on the screen; in `engine_move_pending` the computer's move may be played already or not. UI: **Recalibrate camera** in the game settings |
| `retry` | none | in `error`: restart the failed device and continue |
| `recheck` | none | while `board_problem` is shown (`setup_check`, `human_turn`, `engine_move_pending`): the player says the board is right; the camera reads it again (`Camera.reread()`), and it is checked again even if it reads the same |
| `set_classifier` | `classifier`: `"opencv"`/`"ai"` | switch how the camera reads the squares (`Camera.set_classifier`, 2.4), also mid-game; a toast says it switched or why not (no `DEEPSEEK_API_KEY`); `state.classifier` follows |

```json
{ "type": "start_game", "human_color": "white", "elo": 1500, "mode": "practice" }
{ "type": "hint" }
{ "type": "promote", "piece": "q" }
{ "type": "resign" }
{ "type": "cancel" }
{ "type": "calibrate" }
{ "type": "retry" }
{ "type": "recheck" }
{ "type": "set_classifier", "classifier": "ai" }
```

### 5.6 Main → UI: `toast` (short notification)
For a command that isn't allowed or is malformed, or a one-off event:
```json
{ "type": "toast", "level": "error", "text": "Hint is not available while the computer is thinking" }
```
`level`: `"info"`, `"warning"`, `"error"`. Show it for ~3 s. A rejected command does **not** change `state`. (Over `/api/command`, the same rejection comes back as HTTP `400` with `NOT_ALLOWED` or `BAD_REQUEST`.)

### 5.7 Fake backend
The FastAPI server can run with **fake modules** (`FakeCamera`, `FakeGameEngine`, `FakeLedController`) on any laptop: `CHECKMATE_FAKE=all` (or some of `camera,engine,led`) before `uvicorn`. It exposes the same endpoints (5.1) and runs the real game loop. In addition, these debug-only endpoints exist only in that mode:

| Method | Path | Request | Purpose |
|---|---|---|---|
| `GET` | `/api/fake` | none | `{"ok": true, "modules": ["camera", "led"]}`: which modules are fake. With a fake camera, the UI lets you click moves on its board (they go to `/api/fake/board`); a 404 means nothing is fake |
| `POST` | `/api/fake/state` | a `state` object | broadcasts that state as-is, so Jayden can show every phase in 5.4 (including `board_problem`, `promotion`, `rating`, `game_over`) without playing a game; the loop's next change replaces it |
| `POST` | `/api/fake/board` | `{"move": "e2e4"}`, `{"fen": "..."}` or `{"occupancy": "..."}`, optionally with `"stable": false` | what the fake camera sees: the position in `state.fen` after that move (in `engine_move_pending` that plays the computer's move), a whole position (e.g. `START_FEN` before a new game), or any occupancy (e.g. a wrong board) |

The server logs every command it receives.

---

## 6. Main loop (how it's all glued together)

The game loop runs in its own thread inside the FastAPI backend (5.1), at about **10 Hz**. UI commands arrive from `/ws` or `/api/command` through a `queue.Queue`; the loop processes them at the top of each iteration. After any change, it builds a new `state` (5.3) and broadcasts it to all WebSocket clients.

```
idle
  start_game ─▶ engine.new_game(color, elo, mode) ─▶ setup_check

setup_check
  every stable observation:
    obs.occupancy == occupancy_from_fen(START_FEN)?
      yes ─▶ led.clear() ─▶ human_turn (human is white) / engine_thinking (human is black)
      no  ─▶ board_problem = differing squares, led.show(those squares as "error")

human_turn
  wait for a stable observation whose occupancy differs from the last one processed
  r = detect_move(engine.state().fen, obs.occupancy)
    move       ─▶ engine.push_move(r.move); led.clear()
                  both modes: clear old analysis, rate confirmed move, update rating/evaluation (5.3.1)
                  game over? ─▶ game_over, else ─▶ engine_thinking
    promotion  ─▶ promotion_choice
    no_change  ─▶ clear board_problem, stay
    invalid    ─▶ if the board stays like this for 2.5 s (a capture or castling in two steps
                  passes through such positions): board_problem = r.changed_squares,
                  led.show(… "error"), stay; a problem already shown is updated at once
                  (the human fixes the board; the next stable observation is checked again)
  hint ─▶ hint = engine.get_hint(); led.show(hint_from / hint_to)

promotion_choice
  promote(piece) ─▶ engine.push_move(from + to + piece) ─▶ same as "move" above

engine_thinking
  m = engine.get_engine_move()                       (blocks ~1 s)
    ok    ─▶ led.show(squares from table 4.2) ─▶ engine_move_pending
    error ─▶ error phase (retry restarts engine and asks again)

engine_move_pending
  r = detect_move(engine.state().fen, obs.occupancy) on each new stable observation
    r is m.move (or promotion candidates contain m.move)
          ─▶ engine.push_move(m.move); led.clear()
             both modes: clear old analysis, rate confirmed move, update rating/evaluation (5.3.1)
             game over? ─▶ game_over, else ─▶ human_turn
    no_change ─▶ stay (human hasn't moved yet)
    anything else ─▶ after the same 2.5 s: board_problem = wrong squares, LEDs keep showing m
                     plus "error" squares, stay

game_over
  led.clear(); wait for start_game or cancel
```

Device failures:
- **Camera** `CAMERA_NOT_READY` → `error` phase. `retry` calls `camera.start()` again; `calibrate` runs calibration.
- **Engine** `ENGINE_ERROR` → `error` phase. `retry` calls `engine.close()`, `engine.start()`, then retries the same step. The board state is kept by python-chess, so nothing is lost.
- **LED** `LED_DISCONNECTED` → **not** an error phase. `devices.led = "error"`; the game continues and the UI shows the computer's move on screen.
