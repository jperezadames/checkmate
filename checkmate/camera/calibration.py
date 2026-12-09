"""Calibration file: what calibrate() saves and start() loads."""

import json

from checkmate.camera.vision import CLASSES

FEATURES = 4  # per square: lightness mean and spread, color a and b (vision.square_features)

SAVED_KEYS = ("corners_px", "frame_size", "centroids", "markers_px", "levels")


def mirror_calibration(calib):
    """Reflect frame coordinates horizontally, preserving square and marker identities.

    Calibration files stay in native sensor coordinates. Applying this on load and save
    lets the capture flip change without invalidating existing calibration files.
    Reflection is its own inverse; the input dict is never changed.
    """
    width = calib["frame_size"][0]

    def points(values):
        return [[width - 1 - x, y] for x, y in values]

    mirrored = dict(calib, corners_px=points(calib["corners_px"]))
    if calib["markers_px"] is not None:
        mirrored["markers_px"] = [None if marker is None else points(marker)
                                   for marker in calib["markers_px"]]
    return mirrored


def save_calibration(path, calib) -> dict:
    """Write the fields analyze_frame() needs to `path`; returns them."""
    saved = {k: calib[k] for k in SAVED_KEYS}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(saved, f, indent=2)
    return saved


def load_calibration(path):
    """Saved calibration, or None if the file is missing, unreadable or from an older format.

    None makes start() report "calibrated": false, so main runs calibrate() and overwrites it.
    """
    try:
        with open(path, encoding="utf-8") as f:
            calib = json.load(f)
        _check(calib)
        return calib
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _check(calib):
    """Raise ValueError unless `calib` has the shape save_calibration() writes."""
    corners, size, centroids, markers, levels = (calib[k] for k in SAVED_KEYS)
    ok = (
        len(corners) == 4 and all(len(p) == 2 for p in corners)
        and len(size) == 2
        # files from before the color was measured have 2 numbers per class: calibrate again
        and all(len(centroids[shade][cls]) == FEATURES for shade in ("dark", "light") for cls in CLASSES)
        # markers and their levels: both, or neither (manual corners)
        and (markers is None) == (levels is None)
        # one per marker id, None for a marker not seen at calibration
        and (markers is None or len(markers) == 4 and all(
            m is None or len(m) == 4 and all(len(p) == 2 for p in m) for m in markers))
        and (levels is None or len(levels) == 2)
    )
    if not ok:
        raise ValueError("calibration file has the wrong shape")
