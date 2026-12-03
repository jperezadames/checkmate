"""Calibration file save / load."""

from copy import deepcopy

import numpy as np
import pytest

from checkmate.camera.aruco import find_aruco_markers
from checkmate.camera.calibration import load_calibration, mirror_calibration, save_calibration
from checkmate.camera.vision import calibrate_from_frame
from tests.camera.synthetic import START_OCC, expected_corners, render


@pytest.mark.parametrize("with_markers", [True, False])
def test_round_trip(tmp_path, with_markers):
    frame = render(START_OCC)
    calib = calibrate_from_frame(frame, expected_corners(), find_aruco_markers(frame) if with_markers else None)
    path = tmp_path / "c.json"
    saved = save_calibration(path, calib)
    assert set(saved) == {"corners_px", "frame_size", "centroids", "markers_px", "levels"}
    assert (saved["levels"] is not None) == with_markers
    assert load_calibration(path) == saved


def test_round_trip_with_a_marker_not_seen(tmp_path):
    frame = render(START_OCC)
    markers = find_aruco_markers(frame)
    markers[2] = None
    calib = calibrate_from_frame(frame, expected_corners(), markers)
    path = tmp_path / "c.json"
    saved = save_calibration(path, calib)
    assert saved["markers_px"][2] is None and saved["levels"] is not None
    assert load_calibration(path) == saved


@pytest.mark.parametrize("content", [
    "{not json",
    "[]",
    '{"corners_px": [[0, 0]], "frame_size": [1280, 720], "centroids": {}}',
    # older format: no markers_px / levels (before the lighting correction)
    '{"corners_px": [[0,0],[1,0],[1,1],[0,1]], "frame_size": [1280, 720], "centroids": '
    '{"dark": {".": [0, 0], "W": [0, 0], "B": [0, 0]}, "light": {".": [0, 0], "W": [0, 0], "B": [0, 0]}}}',
    # older format: classes named "empty" instead of "."
    '{"corners_px": [[0,0],[1,0],[1,1],[0,1]], "frame_size": [1280, 720], "centroids": '
    '{"dark": {"empty": [0, 0], "W": [0, 0], "B": [0, 0]}, "light": {"empty": [0, 0], "W": [0, 0], "B": [0, 0]}}}',
])
def test_bad_file_is_ignored(tmp_path, content):
    path = tmp_path / "c.json"
    path.write_text(content)
    assert load_calibration(path) is None


def test_missing_file(tmp_path):
    assert load_calibration(tmp_path / "missing.json") is None


@pytest.mark.parametrize("with_markers", [True, False])
def test_reflecting_calibration_preserves_marker_ids_and_is_reversible(with_markers):
    frame = render(START_OCC)
    markers = find_aruco_markers(frame) if with_markers else None
    if markers is not None:
        markers[2] = None
    calib = calibrate_from_frame(frame, expected_corners(), markers)
    original = deepcopy(calib)
    mirrored = mirror_calibration(calib)
    width = calib["frame_size"][0]
    assert mirrored["corners_px"] == [[width - 1 - x, y] for x, y in calib["corners_px"]]
    if with_markers:
        assert mirrored["markers_px"][2] is None
        assert mirrored["markers_px"][0] == [[width - 1 - x, y] for x, y in calib["markers_px"][0]]
    restored = mirror_calibration(mirrored)
    assert np.allclose(restored.pop("corners_px"), original["corners_px"])
    restored_markers = restored.pop("markers_px")
    if with_markers:
        for restored_marker, marker in zip(restored_markers, original["markers_px"]):
            if marker is None:
                assert restored_marker is None
            else:
                assert np.allclose(restored_marker, marker)
    else:
        assert restored_markers is None
    assert restored == {k: v for k, v in original.items() if k not in ("corners_px", "markers_px")}
    assert calib == original
