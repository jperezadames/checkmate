"""Vision pipeline on synthetic images: calibration, classification, ArUco. No camera needed."""

import itertools

import chess
import cv2
import numpy as np
import pytest

from checkmate.camera import START_FEN, detect_move, occupancy_from_fen
from checkmate.camera.aruco import (ARUCO_IDS, board_corners, board_corners_from_three, corners_from_markers,
                                   find_aruco_corners, find_aruco_markers, find_markers, marker_levels)
from checkmate.camera.vision import analyze_frame, calibrate_from_frame, square_rect
from tests.camera import synthetic
from tests.camera.synthetic import AFTER_E4, SKIN, START_OCC, expected_corners, render


def _close(a, b, tol=3.0):
    return np.allclose(np.array(a), np.array(b), atol=tol)


def _calibrate(frame):
    """Calibrate like Camera.calibrate() does with the markers."""
    markers = find_aruco_markers(frame)
    return calibrate_from_frame(frame, board_corners(markers), markers)


def _cover(frame, marker):
    """A hand over one marker."""
    cv2.fillConvexPoly(frame, np.int32(marker), SKIN)
    return frame


def test_calibrate_and_classify_start():
    calib = calibrate_from_frame(render(START_OCC), expected_corners())
    assert calib is not None
    assert calib["occupancy"] == START_OCC
    assert _close(calib["corners_px"], expected_corners())
    assert calib["markers_px"] is None and calib["levels"] is None  # manual corners: no markers


@pytest.mark.parametrize("shift", [1, 2, 3])
def test_calibrate_fixes_orientation(shift):
    corners = expected_corners()
    calib = calibrate_from_frame(render(START_OCC), corners[shift:] + corners[:shift])
    assert calib is not None
    assert _close(calib["corners_px"], corners)
    assert calib["occupancy"] == START_OCC


@pytest.mark.parametrize("shift", [0, 1, 2, 3])
def test_calibrate_fixes_mirrored_corners(shift):
    # Corners listed the wrong way round (a1, a8, h8, h1): a diagonal mirror keeps the square colors.
    a1, h1, h8, a8 = expected_corners()
    mirrored = [a1, a8, h8, h1]
    calib = calibrate_from_frame(render(START_OCC), mirrored[shift:] + mirrored[:shift])
    assert calib is not None
    assert _close(calib["corners_px"], expected_corners())
    assert calib["occupancy"] == START_OCC


@pytest.mark.parametrize("ids", list(itertools.permutations(range(4))))
def test_markers_in_any_corner(monkeypatch, ids):
    # People can't read a marker's number, so any marker may sit at any corner; the pieces say
    # which corner is a1.
    monkeypatch.setattr(synthetic, "ARUCO_IDS", dict(zip(["a1", "h1", "h8", "a8"], ids)))
    calib = _calibrate(render(START_OCC))
    assert calib["occupancy"] == START_OCC
    assert _close(calib["corners_px"], expected_corners(), tol=4.0)


def test_calibrate_rejects_empty_board():
    assert calibrate_from_frame(render("." * 64), expected_corners()) is None


def test_move_detected_from_image():
    calib = calibrate_from_frame(render(START_OCC), expected_corners())
    _, occ, _ = analyze_frame(render(occupancy_from_fen(AFTER_E4)), calib)
    assert occ == occupancy_from_fen(AFTER_E4)
    assert detect_move(START_FEN, occ) == {"ok": True, "status": "move", "move": "e2e4"}


def test_find_aruco_corners():
    corners = find_aruco_corners(render(START_OCC))
    assert corners is not None
    assert _close(corners, expected_corners(), tol=4.0)


def test_find_aruco_corners_missing():
    assert find_aruco_corners(render(START_OCC, markers=False)) is None
    assert find_aruco_markers(render(START_OCC, markers=False)) is None


def test_find_aruco_markers():
    markers = find_aruco_markers(render(START_OCC))
    assert len(markers) == 4 and all(len(m) == 4 for m in markers)
    assert _close(board_corners(markers), expected_corners(), tol=4.0)


def test_marker_levels_follow_the_light():
    markers = find_aruco_markers(render(START_OCC))
    black, white = marker_levels(render(START_OCC), markers)
    dim_black, dim_white = marker_levels(render(START_OCC, light=0.6), markers)
    assert white - black > 150
    assert dim_white < white - 50 and dim_black <= black + 5


def test_marker_levels_skip_covered_markers():
    markers = find_aruco_markers(render(START_OCC))
    one_covered = _cover(render(START_OCC), markers[0])
    assert marker_levels(one_covered, markers) == pytest.approx(marker_levels(render(START_OCC), markers), abs=3)
    all_covered = render(START_OCC)
    for marker in markers:
        _cover(all_covered, marker)
    assert marker_levels(all_covered, markers) is None


CORNERS = ["a1", "h1", "h8", "a8"]


@pytest.mark.parametrize("missing", CORNERS)
def test_board_corners_from_three_markers(missing):
    found = find_markers(render(START_OCC, missing=[missing]))
    assert len(found) == 3
    # whatever order the 3 markers come in
    for quads in itertools.permutations(found.values()):
        corners = board_corners_from_three(list(quads))
        assert _close(sorted(corners), sorted(expected_corners()), tol=2.5)


@pytest.mark.parametrize("missing", CORNERS)
def test_board_corners_from_three_markers_seen_steeply(monkeypatch, missing):
    # The near side of the board looks longer than its diagonal: the markers farthest apart in the
    # picture aren't the diagonal ones.
    monkeypatch.setattr(synthetic, "CANVAS_IN_FRAME", np.float32([[400, 20], [880, 20], [1250, 700], [30, 700]]))
    found = find_markers(render(START_OCC, missing=[missing]))
    assert len(found) == 3
    corners = board_corners_from_three(list(found.values()))
    assert _close(sorted(corners), sorted(expected_corners()), tol=4.0)


def test_three_markers_out_of_place_are_refused():
    found = find_markers(render(START_OCC, missing=["a1"]))
    quads = [np.array(q) for q in found.values()]
    quads[0] = quads[0] + [150, 60]   # one marker moved off its corner
    assert board_corners_from_three([q.tolist() for q in quads]) is None


def test_corners_from_markers_uses_the_inner_corners_when_all_4_are_seen():
    found = find_markers(render(START_OCC))
    corners, markers = corners_from_markers(found)
    assert corners == board_corners(find_aruco_markers(render(START_OCC)))
    assert len(markers) == 4 and all(m is not None for m in markers)


def test_corners_from_markers_needs_3():
    found = find_markers(render(START_OCC, missing=["a1", "h8"]))
    assert len(found) == 2
    assert corners_from_markers(found) == (None, None)


@pytest.mark.parametrize("missing", [(), ("a8",)])
def test_board_inset_skips_a_border_around_the_squares(missing):
    """Markers at the outer edge of a border 0.4 squares wide: the squares start that far in."""
    frame = render(START_OCC, rim=0.4, missing=missing)
    corners, markers = corners_from_markers(find_markers(frame), inset=0.4)
    calib = calibrate_from_frame(frame, corners, markers)
    assert calib["occupancy"] == START_OCC
    assert _close(calib["corners_px"], expected_corners(), tol=3.0)


@pytest.mark.parametrize("missing", CORNERS)
def test_calibrate_with_3_markers(missing):
    frame = render(START_OCC, missing=[missing])
    corners, markers = corners_from_markers(find_markers(frame))
    calib = calibrate_from_frame(frame, corners, markers)
    assert calib["occupancy"] == START_OCC
    assert _close(calib["corners_px"], expected_corners(), tol=2.5)
    gone = ARUCO_IDS[missing]
    assert calib["markers_px"][gone] is None and calib["levels"] is not None
    # the 3 markers still correct the light
    _, occ, _ = analyze_frame(render(occupancy_from_fen(AFTER_E4), light=0.6, missing=[missing]), calib)
    assert occ == occupancy_from_fen(AFTER_E4)


@pytest.mark.parametrize("ids", list(itertools.permutations(range(4)))[::5])
def test_3_markers_in_any_corner(monkeypatch, ids):
    monkeypatch.setattr(synthetic, "ARUCO_IDS", dict(zip(CORNERS, ids)))
    frame = render(START_OCC, missing=["h1"])
    calib = calibrate_from_frame(frame, *corners_from_markers(find_markers(frame)))
    assert calib["occupancy"] == START_OCC
    assert _close(calib["corners_px"], expected_corners(), tol=2.5)


def test_calibration_keeps_the_markers():
    calib = _calibrate(render(START_OCC))
    assert calib["occupancy"] == START_OCC
    assert len(calib["markers_px"]) == 4 and len(calib["levels"]) == 2


@pytest.mark.parametrize("calibrated, now", [
    ({}, {"light": 0.6}),                  # the room got darker
    ({"light": 0.7}, {"light": 0.95}),     # ... or brighter (without saturating)
    ({}, {"light": 0.75, "glare": 40}),    # washed out: glare on a screen
])
def test_move_detected_after_the_light_changes(calibrated, now):
    calib = _calibrate(render(START_OCC, **calibrated))
    _, occ, _ = analyze_frame(render(occupancy_from_fen(AFTER_E4), **now), calib)
    assert occ == occupancy_from_fen(AFTER_E4)
    assert detect_move(START_FEN, occ)["move"] == "e2e4"


def test_light_change_with_a_marker_covered():
    calib = _calibrate(render(START_OCC))
    frame = _cover(render(occupancy_from_fen(AFTER_E4), light=0.6), calib["markers_px"][0])
    _, occ, _ = analyze_frame(frame, calib)
    assert occ == occupancy_from_fen(AFTER_E4)


def test_no_clear_marker_leaves_the_squares_as_they_are():
    calib = _calibrate(render(START_OCC))
    frame = render(occupancy_from_fen(AFTER_E4))
    for marker in calib["markers_px"]:
        _cover(frame, marker)
    _, occ, _ = analyze_frame(frame, calib)
    assert occ == occupancy_from_fen(AFTER_E4)


def test_square_names_match_warp_layout():
    # a8 is top-left, h1 bottom-right in the warped image.
    assert square_rect(chess.A8)[:2] == (0, 0)
    assert square_rect(chess.H1)[2:] == (640, 640)


# -- colored pieces (camera.white_pieces / black_pieces) -----------------------------------------

RED_BLUE = {**synthetic.BLACK_AND_WHITE, "white": synthetic.RED, "black": synthetic.BLUE}
AFTER_E4_E5 = occupancy_from_fen("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")


def _calibrate_colored(frame, pieces):
    corners, markers = corners_from_markers(find_markers(frame))
    return calibrate_from_frame(frame, corners, markers, pieces)


def test_square_features_measure_the_color():
    from checkmate.camera.vision import square_features, warp_board
    feats = square_features(warp_board(render(START_OCC, colors=RED_BLUE), expected_corners()))
    assert feats.shape == (64, 4)
    e1, e8, e4 = (chess.parse_square(s) for s in ("e1", "e8", "e4"))
    assert feats[e1, 2] > 25            # red: a is well above gray
    assert feats[e8, 3] < -25           # blue: b is well below gray
    assert abs(feats[e4, 2]) < 5 and abs(feats[e4, 3]) < 5   # an empty black or white square: gray


def test_red_white_pieces_on_a_black_and_white_board():
    frame = render(START_OCC, colors=RED_BLUE)
    calib = _calibrate_colored(frame, ("red", "blue"))
    assert _close(calib["corners_px"], expected_corners(), tol=2.5)   # a1 where it is
    assert calib["occupancy"] == START_OCC
    _, occ, _ = analyze_frame(render(AFTER_E4_E5, colors=RED_BLUE), calib)
    assert occ == AFTER_E4_E5


def test_lightness_alone_would_put_white_on_the_wrong_side():
    # This red is darker than this blue: told nothing, calibration takes blue for White.
    frame = render(START_OCC, colors=RED_BLUE)
    a1, h1, h8, a8 = expected_corners()
    assert _close(_calibrate_colored(frame, ("white", "black"))["corners_px"], [h8, a8, a1, h1], tol=2.5)


@pytest.mark.parametrize("white, black, colors", [
    ("blue", "red", {**synthetic.BLACK_AND_WHITE, "white": synthetic.BLUE, "black": synthetic.RED}),
    ("red", "green", {**synthetic.BLACK_AND_WHITE, "white": synthetic.RED, "black": synthetic.GREEN}),
    ("green", "red", {**synthetic.BLACK_AND_WHITE, "white": synthetic.GREEN, "black": synthetic.RED}),
])
def test_the_configured_color_decides_which_side_is_white(white, black, colors):
    calib = _calibrate_colored(render(START_OCC, colors=colors), (white, black))
    assert _close(calib["corners_px"], expected_corners(), tol=2.5)
    _, occ, _ = analyze_frame(render(AFTER_E4_E5, colors=colors), calib)
    assert occ == AFTER_E4_E5


@pytest.mark.parametrize("ids", list(itertools.permutations(range(4)))[::6])
def test_colored_pieces_with_the_markers_in_any_corner(monkeypatch, ids):
    monkeypatch.setattr(synthetic, "ARUCO_IDS", dict(zip(["a1", "h1", "h8", "a8"], ids)))
    calib = _calibrate_colored(render(START_OCC, colors=RED_BLUE), ("red", "blue"))
    assert _close(calib["corners_px"], expected_corners(), tol=2.5)


def test_colored_pieces_after_the_light_changes():
    calib = _calibrate_colored(render(START_OCC, colors=RED_BLUE), ("red", "blue"))
    _, occ, _ = analyze_frame(render(AFTER_E4_E5, colors=RED_BLUE, light=0.7), calib)
    assert occ == AFTER_E4_E5


@pytest.mark.parametrize("squares", [
    None,                                                           # beige and brown
    synthetic.BLACK_AND_WHITE,
    {"light": (215, 195, 160), "dark": (60, 150, 50)},              # light blue and green, like the printed board
])
def test_pieces_that_arent_the_configured_colors_fail_calibration(squares):
    # White and black pieces, but the config says red and blue: no side looks red.
    assert _calibrate_colored(render(START_OCC, colors=squares), ("red", "blue")) is None


def test_check_pieces():
    from checkmate.camera.vision import check_pieces
    assert check_pieces("red", "blue") == ("red", "blue")
    with pytest.raises(ValueError, match="must differ"):
        check_pieces("red", "red")
    with pytest.raises(ValueError, match="one of"):
        check_pieces("crimson", "blue")


# -- calibrating again mid-game ------------------------------------------------------------------

MID_GAME = "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4"


def _bumped(monkeypatch, shift):
    """The camera knocked: the board lands `shift` pixels further in the frame."""
    monkeypatch.setattr(synthetic, "CANVAS_IN_FRAME", synthetic.CANVAS_IN_FRAME + np.float32(shift))


def test_recalibrate_mid_game_after_a_bump(monkeypatch):
    from checkmate.camera.vision import recalibrate_from_frame
    first = render(START_OCC)
    previous = calibrate_from_frame(first, *corners_from_markers(find_markers(first)))
    occ = occupancy_from_fen(MID_GAME)
    _bumped(monkeypatch, [25, -15])
    frame = render(occ)
    calib = recalibrate_from_frame(frame, *corners_from_markers(find_markers(frame)), occ, previous)
    assert calib["occupancy"] == occ
    assert _close(calib["corners_px"], expected_corners(), tol=3.0)   # a1 is still a1
    _, seen, _ = analyze_frame(frame, calib)
    assert seen == occ


def test_recalibrate_refuses_a_board_that_isnt_the_games(monkeypatch):
    from checkmate.camera.vision import recalibrate_from_frame
    first = render(START_OCC)
    previous = calibrate_from_frame(first, *corners_from_markers(find_markers(first)))
    _bumped(monkeypatch, [10, 10])
    occ = occupancy_from_fen(MID_GAME)
    flipped = occ[::-1].translate(str.maketrans("WB", "BW"))   # the game's position, turned round
    frame = render(flipped)
    assert recalibrate_from_frame(frame, *corners_from_markers(find_markers(frame)), occ, previous) is None
