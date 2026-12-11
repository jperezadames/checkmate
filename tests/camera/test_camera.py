"""Camera class with a fake frame source that returns synthetic images."""

import time

import cv2
import numpy as np
import pytest

import checkmate.camera.camera as camera_module
from checkmate.camera import Camera, occupancy_from_fen, sources
from checkmate.camera.ai_reader import AI_SIZE
from tests.camera.synthetic import AFTER_E4, FRAME_H, FRAME_W, START_OCC, expected_corners, render


class _FakeSource:
    frame = None
    opened = 0

    def __init__(self, *args):
        _FakeSource.opened += 1

    def read(self):
        time.sleep(0.01)
        return _FakeSource.frame

    def close(self):
        pass


def _wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = cond()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("timed out")


def _stable_obs(cam, occupancy):
    return _wait_for(lambda: (o := cam.get_observation())["ok"] and o["stable"]
                     and o["occupancy"] == occupancy and o)


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "V4l2Source", _FakeSource)
    _FakeSource.frame = render(START_OCC)
    return {"backend": "v4l2", "width": FRAME_W, "height": FRAME_H,
            "calibration_file": str(tmp_path / "calibration.json"), "stable_time_s": 0.2}


def test_camera_end_to_end(config):
    cam = Camera(config)
    assert cam.get_observation()["error"] == "CAMERA_NOT_READY"
    assert cam.start() == {"ok": True, "calibrated": False}
    _wait_for(lambda: cam.get_debug_image())  # raw frame available
    assert cam.get_observation()["error"] == "CAMERA_NOT_READY"

    r = cam.calibrate()
    assert r["ok"], r
    assert r["occupancy"] == START_OCC
    assert r["frame_size"] == [FRAME_W, FRAME_H]
    _stable_obs(cam, START_OCC)

    # Hand over the board: unstable, then stable again with the new position.
    _FakeSource.frame = render(START_OCC, hand=True)
    _wait_for(lambda: cam.get_observation()["stable"] is False)
    _FakeSource.frame = render(occupancy_from_fen(AFTER_E4))
    obs = _stable_obs(cam, occupancy_from_fen(AFTER_E4))
    assert obs["seq"] > 1

    # The room gets darker: the same position, corrected by the markers' black and white.
    _FakeSource.frame = render(occupancy_from_fen(AFTER_E4), light=0.6)
    _stable_obs(cam, occupancy_from_fen(AFTER_E4))
    assert isinstance(cam.get_debug_image(), bytes)
    cam.close()
    cam.close()

    # Calibration is loaded from the file on the next start.
    cam2 = Camera(config)
    assert cam2.start() == {"ok": True, "calibrated": True}
    cam2.close()


def test_camera_manual_corners(config):
    _FakeSource.frame = render(START_OCC, markers=False)
    cam = Camera({**config, "manual_corners": expected_corners()})
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    r = cam.calibrate()
    assert r["ok"] and r["occupancy"] == START_OCC
    cam.close()


def test_camera_unmirrors_capture_before_calibration_and_observation(config):
    original = render(START_OCC)
    _FakeSource.frame = cv2.flip(original, 1)
    cam = Camera({**config, "flip_horizontal": True})
    try:
        cam.start()
        jpeg = _wait_for(cam.get_frame_image)
        decoded = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert np.abs(decoded.astype(float) - original).mean() < 3
        assert cam.calibrate()["ok"]  # ArUco markers are readable again after unmirroring.
        _stable_obs(cam, START_OCC)
        _FakeSource.frame = cv2.flip(render(occupancy_from_fen(AFTER_E4)), 1)
        _stable_obs(cam, occupancy_from_fen(AFTER_E4))
        assert cam.get_ai_image() is not None
    finally:
        cam.close()


def test_capture_flip_preserves_existing_calibration_and_square_mapping(config):
    cam = Camera(config)
    try:
        cam.start()
        _wait_for(cam.get_frame_image)
        assert cam.calibrate()["ok"]
    finally:
        cam.close()
    saved = cam.calibration_file.read_bytes()

    cam = Camera({**config, "flip_horizontal": True})
    try:
        assert cam.start() == {"ok": True, "calibrated": True}
        _stable_obs(cam, START_OCC)
        assert cam.calibration_file.read_bytes() == saved
        assert cam.calibrate()["ok"]  # Still detects markers when a native image is flipped.
        _FakeSource.frame = render(occupancy_from_fen(AFTER_E4))
        _stable_obs(cam, occupancy_from_fen(AFTER_E4))
    finally:
        cam.close()

    # Switching the flip back off also uses the same untouched calibration file.
    cam = Camera(config)
    try:
        assert cam.start() == {"ok": True, "calibrated": True}
        _stable_obs(cam, occupancy_from_fen(AFTER_E4))
    finally:
        cam.close()


def test_capture_flip_accepts_manual_corners_in_native_sensor_coordinates(config):
    _FakeSource.frame = cv2.flip(render(START_OCC, markers=False), 1)
    corners = [[FRAME_W - 1 - x, y] for x, y in expected_corners()]
    cam = Camera({**config, "flip_horizontal": True, "manual_corners": corners})
    try:
        cam.start()
        _wait_for(cam.get_frame_image)
        assert cam.calibrate()["ok"]
        _stable_obs(cam, START_OCC)
    finally:
        cam.close()


@pytest.mark.parametrize("value", ["false", "true", 0, 1, None])
def test_capture_flip_requires_a_boolean(config, value):
    with pytest.raises(ValueError, match="flip_horizontal"):
        Camera({**config, "flip_horizontal": value})


@pytest.mark.parametrize("flipped", [False, True])
def test_camera_calibrates_with_3_markers(config, flipped):
    _FakeSource.frame = render(START_OCC, missing=["a8"])
    cam = Camera({**config, "flip_horizontal": flipped})
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    r = cam.calibrate()
    assert r["ok"] and r["occupancy"] == START_OCC
    _stable_obs(cam, START_OCC)
    cam.close()


def test_camera_needs_3_markers(config):
    _FakeSource.frame = render(START_OCC, missing=["a8", "h1"])
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    r = cam.calibrate()
    assert r["error"] == "CALIBRATION_FAILED" and "found 2 of the 4" in r["message"]
    cam.close()


def test_camera_calibration_failed(config):
    _FakeSource.frame = render(START_OCC, markers=False)
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["error"] == "CALIBRATION_FAILED"
    cam.close()


def test_camera_stopped_sending_frames(config, monkeypatch):
    monkeypatch.setattr("checkmate.camera.camera.FRAME_TIMEOUT_S", 0.3)
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["ok"]
    _stable_obs(cam, START_OCC)

    # start() while frames arrive does nothing.
    opened = _FakeSource.opened
    assert cam.start() == {"ok": True, "calibrated": True}
    assert _FakeSource.opened == opened

    _FakeSource.frame = None
    _wait_for(lambda: "no frames" in cam.get_observation().get("message", ""))
    assert cam.calibrate()["error"] == "CAMERA_NOT_READY"

    # retry (section 6): start() reopens the camera.
    _FakeSource.frame = render(START_OCC)
    assert cam.start() == {"ok": True, "calibrated": True}
    assert _FakeSource.opened == opened + 1
    _stable_obs(cam, START_OCC)
    cam.close()


def test_camera_corrupt_calibration_file(config, tmp_path):
    (tmp_path / "calibration.json").write_text("{not json")
    cam = Camera(config)
    assert cam.start() == {"ok": True, "calibrated": False}
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["ok"]
    _stable_obs(cam, START_OCC)
    cam.close()


def test_camera_resolution_changed(config):
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["ok"]
    cam.close()

    _FakeSource.frame = cv2.resize(render(START_OCC), (FRAME_W // 2, FRAME_H // 2))
    cam = Camera(config)
    assert cam.start() == {"ok": True, "calibrated": True}
    r = _wait_for(lambda: "calibrate again" in cam.get_observation().get("message", "") and cam.get_observation())
    assert r["error"] == "CAMERA_NOT_READY"
    cam.close()


def test_camera_bad_config():
    with pytest.raises(ValueError):
        Camera({"backend": "nope"})
    with pytest.raises(ValueError):
        Camera({"backend": "v4l2", "classifier": "magic"})
    for inset in (-0.1, 2, "wide"):
        with pytest.raises(ValueError):
            Camera({"backend": "v4l2", "board_inset": inset})


def test_camera_calibrates_inside_the_board_border(config):
    _FakeSource.frame = render(START_OCC, rim=0.41)
    cam = Camera({**config, "board_inset": 0.41})
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    r = cam.calibrate()
    assert r["ok"] and r["occupancy"] == START_OCC
    _stable_obs(cam, START_OCC)
    cam.close()


class _FakeAiReader:
    """Stands in for DeepSeekReader: answers with `occupancy`, which a test sets with the frame."""
    occupancy = None
    calls = 0
    error = None

    def __init__(self, config, pieces=("white", "black")):
        _FakeAiReader.pieces = pieces

    def read(self, jpeg):
        _FakeAiReader.calls += 1
        _FakeAiReader.last_jpeg = jpeg
        if _FakeAiReader.error:
            return {"ok": False, "error": "AI_UNAVAILABLE", "message": _FakeAiReader.error}
        return {"ok": True, "occupancy": _FakeAiReader.occupancy, "obstructed": False}


@pytest.fixture
def ai_config(config, monkeypatch):
    monkeypatch.setattr(camera_module, "DeepSeekReader", _FakeAiReader)
    _FakeAiReader.occupancy, _FakeAiReader.calls, _FakeAiReader.error = START_OCC, 0, None
    return {**config, "classifier": "ai", "ai": {"retry_s": 0.05, "give_up_s": 0.3}}


def test_ai_image_without_the_ai(config):
    # classifier "opencv": the picture the model would get, made from the current frame
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    frame = cv2.imdecode(np.frombuffer(cam.get_frame_image(), np.uint8), cv2.IMREAD_COLOR)
    assert frame.shape == (FRAME_H, FRAME_W, 3)  # the frame as the camera took it
    assert cam.get_ai_image() is None  # not calibrated: no board to straighten
    assert cam.calibrate()["ok"]
    img = cv2.imdecode(np.frombuffer(_wait_for(cam.get_ai_image), np.uint8), cv2.IMREAD_COLOR)
    assert img.shape == (AI_SIZE, AI_SIZE, 3)
    assert cam.get_ai_image(sent=True) is None  # nothing is sent with classifier "opencv"
    cam.close()


def test_camera_reads_the_board_with_the_ai(ai_config):
    cam = Camera(ai_config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["ok"]
    assert _stable_obs(cam, START_OCC)["low_confidence"] == []
    assert cam.get_ai_image(sent=True) == _FakeAiReader.last_jpeg  # the picture actually sent
    calls = _FakeAiReader.calls

    # A move: a hand over the board, then the new position, read once it is still.
    after = occupancy_from_fen(AFTER_E4)
    _FakeAiReader.occupancy = after
    _FakeSource.frame = render(START_OCC, hand=True)
    _wait_for(lambda: cam.get_observation()["stable"] is False)
    _FakeSource.frame = render(after)
    _stable_obs(cam, after)
    assert calls < _FakeAiReader.calls <= calls + 2  # maybe the hand too, if it stayed still

    # Nothing moves: no more reads.
    calls = _FakeAiReader.calls
    time.sleep(0.4)
    assert _FakeAiReader.calls == calls and cam.get_observation()["stable"]
    cam.close()


def test_camera_switches_between_opencv_and_ai_while_running(config, monkeypatch, tmp_path):
    monkeypatch.setattr(camera_module, "DeepSeekReader", _FakeAiReader)
    _FakeAiReader.calls, _FakeAiReader.error = 0, None
    # The model "reads" a different board than the picture shows, so its answer is recognizable.
    after = occupancy_from_fen(AFTER_E4)
    _FakeAiReader.occupancy = after
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["ok"]
    _stable_obs(cam, START_OCC)

    # No API key: refused, and the colors keep reading the board.
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr("checkmate.camera.ai_reader.ENV_FILE", tmp_path / "missing.env")
    assert cam.set_classifier("ai")["error"] == "AI_UNAVAILABLE"
    assert cam.classifier == "opencv" and _FakeAiReader.calls == 0
    assert cam.set_classifier("magic")["error"] == "BAD_REQUEST"

    # With a key: the model reads the still board at once, without waiting for motion.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    assert cam.set_classifier("ai") == {"ok": True, "classifier": "ai"}
    _stable_obs(cam, after)
    assert _FakeAiReader.calls == 1 and cam.get_ai_image(sent=True) is not None

    # And back: the colors again, nothing more is sent.
    assert cam.set_classifier("opencv") == {"ok": True, "classifier": "opencv"}
    _stable_obs(cam, START_OCC)
    assert cam.get_ai_image(sent=True) is None
    time.sleep(0.3)
    assert _FakeAiReader.calls == 1
    cam.close()


def test_camera_says_so_when_the_ai_cant_be_reached(ai_config):
    _FakeAiReader.error = "no route to api.deepseek.com"
    cam = Camera(ai_config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["ok"]
    obs = _wait_for(lambda: "AI" in (o := cam.get_observation()).get("message", "") and o)
    assert obs == {"ok": False, "error": "CAMERA_NOT_READY",
                   "message": "can't read the board with the AI: no route to api.deepseek.com"}
    assert _FakeAiReader.calls > 1  # it kept trying

    _FakeAiReader.error = None  # back online
    _stable_obs(cam, START_OCC)
    cam.close()


def test_camera_open_failure(tmp_path):
    cam = Camera({"backend": "v4l2", "device_index": 99, "calibration_file": str(tmp_path / "c.json")})
    r = cam.start()
    assert r["ok"] is False and r["error"] == "CAMERA_NOT_READY"
    cam.close()


def test_device_index_auto_opens_the_usb_camera(monkeypatch):
    found = ["/dev/v4l/by-id/usb-046d_0825_41E6DD50-video-index0"]
    monkeypatch.setattr(sources.glob, "glob", lambda pattern: found)
    monkeypatch.setattr(sources.os.path, "realpath", lambda path: "/dev/video1")
    assert sources.find_usb_camera() == ("/dev/video1", "usb-046d_0825_41E6DD50-video-index0")
    assert sources.resolve_device("auto") == "/dev/video1"
    assert sources.resolve_device(2) == 2
    found.clear()                                  # no USB camera: try the first one
    assert sources.resolve_device("auto") == 0


def test_camera_config_checks_the_piece_colors(config):
    assert Camera({**config, "white_pieces": "red", "black_pieces": "blue"}).pieces == ("red", "blue")
    assert Camera(config).pieces == ("white", "black")
    with pytest.raises(ValueError, match="must differ"):
        Camera({**config, "white_pieces": "red", "black_pieces": "red"})
    assert Camera({**config, "device_index": "auto"}).device_index == "auto"


def test_calibration_failed_names_the_piece_colors(config):
    cam = Camera({**config, "white_pieces": "red", "black_pieces": "blue"})   # white and black on the board
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    r = cam.calibrate()
    assert r["error"] == "CALIBRATION_FAILED" and "red pieces are White's" in r["message"]
    cam.close()


def test_camera_calibrates_again_mid_game_after_a_bump(config, monkeypatch):
    from tests.camera import synthetic
    _FakeSource.frame = render(START_OCC)
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    assert cam.calibrate()["ok"]
    occ = occupancy_from_fen(AFTER_E4)
    monkeypatch.setattr(synthetic, "CANVAS_IN_FRAME", synthetic.CANVAS_IN_FRAME + np.float32([20, 12]))
    _FakeSource.frame = synthetic.render(occ)
    time.sleep(0.3)
    r = cam.calibrate(occupancy=occ)
    assert r["ok"] and r["occupancy"] == occ
    _stable_obs(cam, occ)
    cam.close()


def test_camera_mid_game_calibration_needs_a_first_one(config):
    _FakeSource.frame = render(START_OCC)
    cam = Camera(config)
    cam.start()
    _wait_for(lambda: cam.get_debug_image())
    r = cam.calibrate(occupancy=START_OCC)
    assert not r["ok"] and r["error"] == "CALIBRATION_FAILED"
    cam.close()
