"""Camera class (contracts/interfaces.md sections 2.1 - 2.4)."""

import threading
import time

import cv2

from checkmate.camera import sources
from checkmate.camera.ai_reader import (API_KEY_ENV, DEFAULT_SAVE_DIR, LIGHTS_SETTLE_S, AiClassifier,
                                        DeepSeekReader, annotate, api_key)
from checkmate.camera.aruco import MIN_MARKERS, corners_from_markers, find_markers
from checkmate.camera.calibration import load_calibration, mirror_calibration, save_calibration
from checkmate.camera.motion import MotionDetector, shrink
from checkmate.camera.vision import (analyze_frame, calibrate_from_frame, check_pieces, draw_debug,
                                     recalibrate_from_frame, warp_board)
from checkmate.config import REPO_ROOT
from checkmate.errors import err

# No new frame for this long means the camera stopped: get_observation() returns
# CAMERA_NOT_READY, and start() reopens the camera (section 6, "retry").
FRAME_TIMEOUT_S = 2.0

# What tells empty, white and black squares apart (section 2.8).
CLASSIFIERS = ("opencv", "ai")


# The occupancy shown before the model's first read (with "ai" the colors aren't classified);
# `stable` is false until then, so the game loop doesn't use it.
NOTHING_READ = "." * 64

def _frame_size(frame):
    h, w = frame.shape[:2]
    return [w, h]


def _stale(ts):
    return time.monotonic() - ts > FRAME_TIMEOUT_S


class Camera:
    def __init__(self, config: dict):
        if config.get("backend") not in sources.BACKENDS:
            raise ValueError(f"camera.backend must be one of {sources.BACKENDS}, got {config.get('backend')!r}")
        self.backend = config["backend"]
        # A number for /dev/videoN, or "auto": the first USB camera, whatever number it got.
        self.device_index = config.get("device_index", 0)
        if self.device_index != "auto":
            self.device_index = int(self.device_index)
        # The two sides' piece colors: the color of White's tells which side White sits on when
        # calibrating, and the AI is told which color is which (section 1.6).
        self.pieces = check_pieces(config.get("white_pieces", "white"), config.get("black_pieces", "black"))
        self.width = int(config.get("width", 1280))
        self.height = int(config.get("height", 720))
        self.flip_horizontal = config.get("flip_horizontal", False)
        if type(self.flip_horizontal) is not bool:
            raise ValueError("camera.flip_horizontal must be true or false")
        # A relative path is relative to the repo root, like config.json.
        self.calibration_file = REPO_ROOT / config.get("calibration_file", "calibration.json")
        # How far in from the markers' corners the squares start: the width of the board's border,
        # in squares (section 1.6).
        self.board_inset = float(config.get("board_inset", 0.0))
        if not 0 <= self.board_inset < 2:
            raise ValueError("camera.board_inset must be a number of squares from 0 to 2")
        self.manual_corners = config.get("manual_corners")
        if self.manual_corners is not None and len(self.manual_corners) != 4:
            raise ValueError("camera.manual_corners must be the 4 board corners as [x, y] points")
        self.classifier = config.get("classifier", "opencv")
        if self.classifier not in CLASSIFIERS:
            raise ValueError(f"camera.classifier must be one of {CLASSIFIERS}, got {self.classifier!r}")
        self._ai_config = config.get("ai") or {}
        self._lights = None  # set_lights()

        self._lock = threading.Lock()
        self._motion = MotionDetector(float(config.get("stable_time_s", 0.5)))
        self._ai = self._make_ai() if self.classifier == "ai" else None
        self._source = None
        self._thread = None
        self._stop = None
        self._calib = None
        self._frame = None
        self._frame_ts = 0.0
        self._warped = None
        self._obs = None
        self._seq = 0

    def _make_ai(self):
        ai = self._ai_config
        return AiClassifier(DeepSeekReader(ai, pieces=self.pieces), retry_s=float(ai.get("retry_s", 2.0)),
                            give_up_s=float(ai.get("give_up_s", 15.0)), lights=self._lights,
                            # the motion check settles stable_time_s after the LEDs come back on
                            quiet_s=LIGHTS_SETTLE_S + self._motion.stable_time_s + 0.2,
                            save_dir=ai.get("save_dir", DEFAULT_SAVE_DIR))

    def set_lights(self, lights):
        """The LEDs, for the AI's reads to turn off while the picture is taken (section 2.8):
        an object with off() -> bool (anything was lit) and on()."""
        with self._lock:
            self._lights = lights
            if self._ai is not None:
                self._ai.lights = lights

    def reread(self) -> bool:
        """With classifier "ai": read the board again although it hasn't changed, because what was
        read matched no move (the model may have misread it). Until then `stable` is false.
        False with "opencv", which reads every frame anyway."""
        with self._lock:
            if self._ai is None:
                return False
            self._ai.reread()
            return True

    def _orient_calibration(self, calib):
        # The same reflection converts sensor coordinates to capture coordinates and back.
        return mirror_calibration(calib) if self.flip_horizontal and calib is not None else calib

    # -- lifecycle --------------------------------------------------------

    def start(self) -> dict:
        if self._thread is not None and self._thread.is_alive() and not _stale(self._frame_ts):
            return {"ok": True, "calibrated": self._calib is not None}
        # Not started yet, or the camera stopped sending frames: (re)open it.
        self.close()
        try:
            self._source = sources.open_source(self.backend, self.device_index, self.width, self.height)
        except Exception as e:
            return err("CAMERA_NOT_READY", f"cannot open camera ({self.backend}): {e}")
        print(f"[camera] opened {getattr(self._source, 'name', self.backend)}", flush=True)
        with self._lock:
            self._calib = self._orient_calibration(load_calibration(self.calibration_file))
            self._frame = self._warped = self._obs = None
            self._frame_ts = time.monotonic()  # counts as a frame, so the timeout starts now
            self._motion.reset()
            if self._ai is not None:
                self._ai.reset()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._source, self._stop),
                                        name="camera", daemon=True)
        self._thread.start()
        return {"ok": True, "calibrated": self._calib is not None}

    def close(self) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._ai is not None:
            self._ai.close()
        self._release_source()

    def _release_source(self):
        if self._source is not None:
            try:
                self._source.close()
            except Exception:
                pass
            self._source = None

    # -- calibration ------------------------------------------------------

    def calibrate(self, occupancy=None) -> dict:
        """Calibrate in the starting position; or mid-game with the pieces where the game says
        (`occupancy`, section 1.2), after the camera was bumped: a1 stays the corner it was."""
        try:
            with self._lock:
                frame = self._frame
                previous = self._calib
                fresh = self._thread is not None and frame is not None and not _stale(self._frame_ts)
            if not fresh:
                return err("CAMERA_NOT_READY", "no frame from the camera")
            if occupancy is not None and previous is None:
                return err("CALIBRATION_FAILED", "calibrate in the starting position first")

            if self.manual_corners is not None:
                corners, markers = self.manual_corners, None
                if self.flip_horizontal:
                    corners = [[frame.shape[1] - 1 - x, y] for x, y in corners]
            else:
                found = find_markers(frame)
                if self.flip_horizontal and len(found) < MIN_MARKERS:
                    # A display flip mirrors the marker codes too. Detect them in the native
                    # image if needed, then reflect their coordinates into the corrected frame.
                    native = find_markers(cv2.flip(frame, 1))
                    if len(native) > len(found):
                        width = frame.shape[1]
                        found = {marker_id: [[width - 1 - x, y] for x, y in points]
                                 for marker_id, points in native.items()}
                if len(found) < MIN_MARKERS:
                    return err("CALIBRATION_FAILED",
                               f"found {len(found)} of the 4 ArUco markers (ids 0-3); at least {MIN_MARKERS} are needed")
                corners, markers = corners_from_markers(found, self.board_inset)
                if corners is None:
                    return err("CALIBRATION_FAILED",
                               "the 3 ArUco markers found don't sit just outside 3 corners of the board")

            if occupancy is not None:
                calib = recalibrate_from_frame(frame, corners, markers, occupancy, previous)
                if calib is None:
                    return err("CALIBRATION_FAILED",
                               "the board doesn't match the game, or the camera moved too far: put the "
                               "pieces as on the screen, or start a new game and calibrate in the "
                               "starting position")
            else:
                calib = calibrate_from_frame(frame, corners, markers, self.pieces)
            if calib is None:
                white, black = self.pieces
                return err("CALIBRATION_FAILED",
                           "board not recognized; put the pieces in the starting position "
                           f"({white} pieces are White's, {black} Black's: camera.white_pieces "
                           "and black_pieces in the config)")

            saved = save_calibration(self.calibration_file, self._orient_calibration(calib))
            with self._lock:
                self._calib = self._orient_calibration(saved)
                self._warped = self._obs = None
                self._motion.reset()
                if self._ai is not None:
                    self._ai.reset()
            return {
                "ok": True,
                "corners_px": calib["corners_px"],
                "frame_size": calib["frame_size"],
                "occupancy": calib["occupancy"],
            }
        except Exception as e:
            return err("CALIBRATION_FAILED", str(e))

    # -- classifier -------------------------------------------------------

    def set_classifier(self, classifier) -> dict:
        """Switch between "opencv" and "ai" while running, also in the middle of a game; it
        applies from the next frame. Switching to "ai" needs the API key, and the model first
        reads the board as it is now: until then `stable` is false and the game loop waits."""
        if classifier not in CLASSIFIERS:
            return err("BAD_REQUEST", f"classifier must be one of {', '.join(CLASSIFIERS)}")
        if classifier == "ai" and self.classifier != "ai" and api_key() is None:
            return err("AI_UNAVAILABLE", f"{API_KEY_ENV} is not set (in the environment or in .env)")
        replaced = None
        with self._lock:  # the camera thread uses self._ai under the lock, once per frame
            if classifier != self.classifier:
                replaced = self._ai
                self._ai = self._make_ai() if classifier == "ai" else None
                self.classifier = classifier
        if replaced is not None:
            replaced.close()  # a read still in flight is dropped
        return {"ok": True, "classifier": classifier}

    # -- background thread ------------------------------------------------

    def _run(self, source, stop):
        # `source` and `stop` belong to this thread, so a thread that close() gave up waiting
        # for can never read from the camera that start() opens next.
        while not stop.is_set():
            try:
                frame = source.read()
            except Exception:
                frame = None
            if stop.is_set():
                break
            if frame is None:
                time.sleep(0.05)
                continue
            if frame.ndim == 3 and frame.shape[2] == 4:
                frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
            if self.flip_horizontal:
                frame = cv2.flip(frame, 1)
            ts = time.monotonic()

            with self._lock:
                self._frame, self._frame_ts = frame, ts
                calib = self._calib
                reading_with_ai = self._ai is not None
            if calib is None or _frame_size(frame) != calib["frame_size"]:
                continue

            try:
                if reading_with_ai:
                    # The model's read replaces the color classification, so don't compute it:
                    # only the straightened board, for the motion check (less work for the Pi).
                    warped, occupancy, low_confidence = warp_board(frame, calib["corners_px"]), None, []
                else:
                    warped, occupancy, low_confidence = analyze_frame(frame, calib)
            except Exception:
                continue

            with self._lock:
                if self._calib is not calib:  # recalibrated while this frame was analyzed
                    continue
                if occupancy is None and self._ai is None:
                    continue  # switched to "opencv" while this frame was straightened
                stable = self._motion.update(warped, ts)
                if self._ai is not None:
                    # The model's read replaces the color classification; until it has read the
                    # board as it is now, the observation isn't stable.
                    read, current = self._ai.update(frame, calib["corners_px"], shrink(warped), stable, ts)
                    occupancy = read or occupancy or NOTHING_READ
                    stable, low_confidence = stable and current, []
                self._seq += 1
                self._warped = warped
                self._obs = {
                    "ok": True,
                    "ts": ts,
                    "seq": self._seq,
                    "stable": stable,
                    "occupancy": occupancy,
                    "low_confidence": low_confidence,
                }

    # -- observations -----------------------------------------------------

    def get_observation(self) -> dict:
        with self._lock:
            problem = self._not_ready()
            if problem:
                return err("CAMERA_NOT_READY", problem)
            obs = dict(self._obs)
        obs["low_confidence"] = list(obs["low_confidence"])
        return obs

    def _not_ready(self):
        """Why there is no observation to return, or None. Call with the lock held."""
        if self._thread is None:
            return "camera not started"
        if self._calib is None:
            return "camera not calibrated"
        if self._frame is not None and _frame_size(self._frame) != self._calib["frame_size"]:
            cw, ch = self._calib["frame_size"]
            fw, fh = _frame_size(self._frame)
            return f"calibrated at {cw}x{ch} but the camera gives {fw}x{fh}; calibrate again"
        if self._obs is None:
            return "no frame processed yet"
        if _stale(self._obs["ts"]):
            return f"no frames from the camera for {FRAME_TIMEOUT_S:g} s"
        if self._ai is not None:
            return self._ai.problem(time.monotonic())
        return None

    def get_frame_image(self):
        """JPEG of the latest frame after the configured flip, or None before the first frame."""
        try:
            with self._lock:
                frame = self._frame
            if frame is None:
                return None
            ok, buf = cv2.imencode(".jpg", frame)
            return buf.tobytes() if ok else None
        except Exception:
            return None

    def get_ai_image(self, sent=False):
        """JPEG of the picture the vision model gets (section 2.8): the current frame straightened,
        grayed and labelled, or with sent=True the last picture actually sent (classifier "ai").
        None before calibration, or if nothing was sent."""
        try:
            if sent:
                return self._ai.last_picture if self._ai is not None else None
            with self._lock:
                frame, calib = self._frame, self._calib
            if frame is None or calib is None or _frame_size(frame) != calib["frame_size"]:
                return None
            return annotate(frame, calib["corners_px"])
        except Exception:
            return None

    def get_debug_image(self):
        """JPEG of the warped board with the grid and detections; raw frame if not calibrated."""
        try:
            with self._lock:
                if self._warped is not None and self._obs is not None:
                    img = draw_debug(self._warped, self._obs["occupancy"], self._obs["low_confidence"])
                elif self._frame is not None:
                    img = self._frame
                else:
                    return None
            ok, buf = cv2.imencode(".jpg", img)
            return buf.tobytes() if ok else None
        except Exception:
            return None
