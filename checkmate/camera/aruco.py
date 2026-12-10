"""Find the board corners from the ArUco markers (all 4, or any 3), and measure how bright their
black and white are."""

import cv2
import numpy as np

ARUCO_DICT = cv2.aruco.DICT_4X4_50

# Marker id placed just outside each board corner, in corners_px order.
ARUCO_IDS = {"a1": 0, "h1": 1, "h8": 2, "a8": 3}

MODULES = 6          # a 4x4 marker is 6 x 6 modules with its black border
MODULE_PX = 8        # pixels per module when a marker is straightened to measure it
MIN_CONTRAST = 50    # lightness between a marker's black and white, below which it isn't trusted


def _dictionary():
    return cv2.aruco.getPredefinedDictionary(ARUCO_DICT)


def marker_image(marker_id, size):
    """Grayscale image of one marker, size x size pixels, without a white border."""
    if hasattr(cv2.aruco, "generateImageMarker"):  # OpenCV >= 4.7
        return cv2.aruco.generateImageMarker(_dictionary(), marker_id, size)
    return cv2.aruco.drawMarker(_dictionary(), marker_id, size)  # OpenCV 4.6 from apt on Bookworm


def find_markers(frame):
    """The corner markers seen in `frame`: {id: its 4 corners [x, y] as detected, starting at
    the marker's own top-left}, for ids in ARUCO_IDS only. Empty if none is seen.

    Corners are refined to a fraction of a pixel: a board corner worked out from 3 markers is
    8 squares away from the nearest marker, so a pixel off on a marker would be several there."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    if hasattr(cv2.aruco, "ArucoDetector"):  # OpenCV >= 4.7
        params = cv2.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        detector = cv2.aruco.ArucoDetector(_dictionary(), params)
        marker_corners, ids, _ = detector.detectMarkers(gray)
    else:  # OpenCV 4.6 from apt on Bookworm
        params = cv2.aruco.DetectorParameters_create()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        marker_corners, ids, _ = cv2.aruco.detectMarkers(gray, _dictionary(), parameters=params)
    if ids is None:
        return {}
    wanted = set(ARUCO_IDS.values())
    return {int(i): c.reshape(4, 2).tolist() for i, c in zip(ids.flatten(), marker_corners) if int(i) in wanted}


def find_aruco_markers(frame):
    """The 4 corner markers in ARUCO_IDS order (a1, h1, h8, a8): each its 4 corners [x, y] as
    detected, starting at the marker's own top-left. Returns None if any marker is missing.
    """
    found = find_markers(frame)
    if len(found) < len(ARUCO_IDS):
        return None
    return [found[i] for i in ARUCO_IDS.values()]


def board_corners(markers):
    """One board corner per marker, in the markers' order: of each marker, the corner closest to
    the middle of all 4. Which one is a1 is decided by calibrate_from_frame() from the pieces."""
    quads = [np.array(m, dtype=np.float32) for m in markers]
    center = np.mean([q.mean(axis=0) for q in quads], axis=0)
    result = []
    for pts in quads:
        nearest = pts[np.argmin(np.linalg.norm(pts - center, axis=1))]
        result.append([float(nearest[0]), float(nearest[1])])
    return result


def find_aruco_corners(frame):
    """The 4 board corners from the ArUco markers placed just outside them (see board_corners()).
    Returns None if any marker is missing.
    """
    markers = find_aruco_markers(frame)
    return None if markers is None else board_corners(markers)


# -- 3 markers: the 4th board corner worked out from them ------------------------------------

MIN_MARKERS = 3
MARKER_SIZES = np.linspace(0.3, 3.0, 55)   # marker side in squares, tried by board_corners_from_three()
FINE_STEP = 0.05                            # ... then around the best one, 10 times finer
MAX_FIT_ERROR = 0.12                        # px of fit error per px of marker side, above which it's refused


def _three_marker_layout(quads, m):
    """Where on the board each of 3 markers sits, for _paper_points(): per marker, the board
    corner it touches (in squares, the board from (0, 0) to (8, 8)), the 2 directions along the
    board's edges away from it, and for each of its 4 detected corners how many marker sides it
    is along each direction (0 or 1).

    Marker `m` is taken to be the middle one, next to the other two (a and b, on a diagonal).
    Mirroring the board along that diagonal gives the same 4 board corners, so which of a and b
    is which doesn't matter.
    """
    centers = [q.mean(axis=0) for q in quads]
    a, b = [k for k in range(3) if k != m]
    board_center = (centers[a] + centers[b]) / 2

    # The board corner each marker touches, and the 2 directions (in squares) along the board's
    # edges away from it, x then y. Each marker's side corner pointing away from its neighbour
    # (a marker next to it on the board) lies along that neighbour's edge: x or y.
    places = {m: ((0, 0), (-1, 0), (0, -1)),    # the middle marker: top-left
              a: ((8, 0), (1, 0), (0, -1)),     # top-right
              b: ((0, 8), (-1, 0), (0, 1))}     # bottom-left
    neighbour = {m: (centers[a], "x"), a: (centers[m], "x"), b: (centers[m], "y")}

    layout = []
    for k, quad in enumerate(quads):
        inner = int(np.argmin(np.linalg.norm(quad - board_center, axis=1)))
        outer, sides = (inner + 2) % 4, ((inner + 1) % 4, (inner + 3) % 4)
        other_center, axis = neighbour[k]
        away = min(sides, key=lambda i: float(np.dot(quad[i] - quad[inner], other_center - quad[inner])))
        other = sides[1] if away == sides[0] else sides[0]
        x_side, y_side = (away, other) if axis == "x" else (other, away)
        corner, out_x, out_y = places[k]
        layout.append((corner, out_x, out_y, {inner: (0, 0), x_side: (1, 0), y_side: (0, 1), outer: (1, 1)}))
    return layout


def _paper_points(layout, size):
    """The markers' corners on the board, in squares, for a marker side of `size` squares, and
    for each which (marker, detected corner) it is."""
    src, dst_index = [], []
    for k, (corner, out_x, out_y, steps) in enumerate(layout):
        for i, (sx, sy) in steps.items():
            src.append((corner[0] + size * (sx * out_x[0] + sy * out_y[0]),
                        corner[1] + size * (sx * out_x[1] + sy * out_y[1])))
            dst_index.append((k, i))
    return np.float32(src), dst_index


def board_corners_from_three(markers):
    """The 4 board corners from 3 markers (each its 4 corners, any order of markers), or None.

    Each marker touches its board corner from outside, its sides along the board's edges. That
    puts its 4 corners at known places on the board, but for the marker's size: the size that
    fits best is found by trying, with a perspective transform fitted through all 12 corners.
    The transform then gives the corner of the missing marker too. Which marker sits in which
    corner is worked out the same way, not from their ids: each of the 3 is tried as the one
    between the other two. None if the markers don't fit that layout (not along the board's
    edges, or a misdetection).
    """
    quads = [np.array(q, dtype=np.float32) for q in markers]
    if len(quads) != 3:
        return None

    def fit(layout, size):
        src, index = _paper_points(layout, size)
        dst = np.float32([quads[k][i] for k, i in index])
        H, _ = cv2.findHomography(src, dst, 0)
        if H is None:
            return None
        fitted = cv2.perspectiveTransform(src.reshape(-1, 1, 2), H).reshape(-1, 2)
        return float(np.sqrt(np.mean(np.sum((fitted - dst) ** 2, axis=1)))), float(size), H

    best = None
    for m in range(3):
        layout = _three_marker_layout(quads, m)
        fits = [f for f in (fit(layout, size) for size in MARKER_SIZES) if f is not None]
        if not fits:
            continue
        size = min(fits, key=lambda f: f[0])[1]
        fits += [f for f in (fit(layout, x) for x in np.linspace(size - FINE_STEP, size + FINE_STEP, 21))
                 if f is not None]
        candidate = min(fits, key=lambda f: f[0])
        if best is None or candidate[0] < best[0]:
            best = candidate
    if best is None:
        return None
    error, _, H = best
    side_px = np.mean([np.linalg.norm(q[i] - q[(i + 1) % 4]) for q in quads for i in range(4)])
    if error > MAX_FIT_ERROR * side_px:
        return None
    board = np.float32([[[0, 0]], [[8, 0]], [[8, 8]], [[0, 8]]])
    return [[float(x), float(y)] for x, y in cv2.perspectiveTransform(board, H).reshape(4, 2)]


def inset_corners(corners, inset):
    """The 4 corners moved `inset` squares in along both board edges, in perspective: from the
    corners where the markers sit (the board's outer edge) to those of the 8x8 squares inside a
    border (camera.board_inset). Returned in order around the board."""
    if not inset:
        return corners
    cx, cy = np.mean(corners, axis=0)
    around = sorted(corners, key=lambda p: np.arctan2(p[1] - cy, p[0] - cx))
    size = 8 + 2 * inset   # the outer edge, in squares
    H = cv2.getPerspectiveTransform(np.float32([[0, 0], [size, 0], [size, size], [0, size]]),
                                    np.float32(around))
    inner = np.float32([[[inset, inset]], [[size - inset, inset]], [[size - inset, size - inset]],
                        [[inset, size - inset]]])
    return [[float(x), float(y)] for x, y in cv2.perspectiveTransform(inner, H).reshape(4, 2)]


def corners_from_markers(found, inset=0.0):
    """(board corners, markers) from find_markers(): with all 4 markers, their inner corners
    (board_corners()); with 3, board_corners_from_three(). `inset` (camera.board_inset) moves them
    that many squares in, past a border around the squares (inset_corners()). `markers` is in
    ARUCO_IDS order, None for a marker not seen, for marker_levels(). (None, None) if that doesn't
    give the board.
    """
    if len(found) < MIN_MARKERS:
        return None, None
    markers = [found.get(i) for i in ARUCO_IDS.values()]
    seen = [m for m in markers if m is not None]
    corners = board_corners(seen) if len(seen) == 4 else board_corners_from_three(seen)
    if corners is None:
        return None, None
    return inset_corners(corners, inset), markers


def marker_levels(frame, markers):
    """(black, white): the lightness (LAB L, like the squares) of the markers' black and white
    modules in a BGR `frame`, at the places in `markers` (from find_aruco_markers(); a marker
    not seen at calibration is None).

    A marker whose modules don't match its own pattern (a hand over it, glare, out of the
    picture) is skipped. Returns None if no marker is clear.
    """
    side = MODULES * MODULE_PX
    square = np.float32([[0, 0], [side, 0], [side, side], [0, side]])
    blacks, whites = [], []
    for marker_id, quad in zip(ARUCO_IDS.values(), markers):
        if quad is None:
            continue
        matrix = cv2.getPerspectiveTransform(np.float32(quad), square)
        patch = cv2.warpPerspective(frame, matrix, (side, side))
        lightness = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.float32)
        # The middle of each module, away from its blurry edges.
        modules = lightness.reshape(MODULES, MODULE_PX, MODULES, MODULE_PX)[:, 2:-2, :, 2:-2].mean(axis=(1, 3))
        white = marker_image(marker_id, MODULES) > 127
        black_level, white_level = float(np.median(modules[~white])), float(np.median(modules[white]))
        middle = (black_level + white_level) / 2
        if (white_level - black_level >= MIN_CONTRAST
                and modules[white].min() > middle > modules[~white].max()):
            blacks.append(black_level)
            whites.append(white_level)
    if not blacks:
        return None
    return float(np.median(blacks)), float(np.median(whites))
