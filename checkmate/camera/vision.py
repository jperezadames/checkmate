"""Board image processing: warp, per-square features, classification, calibration fit.

Pure functions on numpy images, so they can be tested with synthetic pictures.
"""

import chess
import cv2
import numpy as np

from checkmate.camera.aruco import MIN_CONTRAST, marker_levels
from checkmate.camera.occupancy import START_FEN, occupancy_from_fen

# Top-down board image: WARP_SIZE x WARP_SIZE pixels, a8 at top-left, h1 at bottom-right.
WARP_SIZE = 640
CELL = WARP_SIZE // 8

# Fraction of each square (centered) used for classification; edges are noisy.
PATCH_FRACTION = 0.5

# A square is "low confidence" if (nearest distance / second nearest distance) is above this.
LOW_CONFIDENCE_RATIO = 0.7

# Classes are the occupancy characters (section 1.2).
CLASSES = (".", "W", "B")

# What the board must show while calibrating.
START_OCC = occupancy_from_fen(START_FEN)

# Piece colors camera.white_pieces / camera.black_pieces may name (section 1.6): their color as
# OpenCV's LAB a, b (each minus 128: 0 is gray, + is red / yellow, - is green / blue). What a
# camera sees is duller than these, so they only say which way a color leans. White and black
# have none: two such sets are told apart by their lightness instead.
PIECE_COLORS = {
    "white": (0, 0), "black": (0, 0),
    "red": (55, 40), "orange": (30, 60), "yellow": (-5, 70), "green": (-50, 40),
    "blue": (10, -50), "purple": (40, -35), "pink": (45, -5),
}
NEUTRAL = ("white", "black")
DEFAULT_PIECES = ("white", "black")  # (White's color, Black's color)
# With colored pieces, the sides must be this much closer to their colors one way round than the
# other (LAB a, b units), or the pieces aren't the colors set and calibration fails.
MIN_COLOR_MARGIN = 6.0
# ... and each colored side's squares must lean at least this far from gray toward its color:
# white and black pieces on a colored board can make the comparison above come out by chance.
MIN_COLOR_LEAN = 6.0


def check_pieces(white, black):
    """(white, black) piece colors from the config, or ValueError."""
    for name in (white, black):
        if name not in PIECE_COLORS:
            raise ValueError(f"piece color must be one of {', '.join(PIECE_COLORS)}, got {name!r}")
    if white == black:
        raise ValueError("camera.white_pieces and camera.black_pieces must differ")
    return white, black


def square_rect(i):
    """Pixel rect (x0, y0, x1, y1) of square index i in the warped image."""
    file, rank = i % 8, i // 8
    x0, y0 = file * CELL, (7 - rank) * CELL
    return x0, y0, x0 + CELL, y0 + CELL


def is_dark_square(i):
    # a1 (file 0, rank 0) is dark.
    return (i % 8 + i // 8) % 2 == 0


def _shade(i):
    return "dark" if is_dark_square(i) else "light"


def warp_board(frame, corners_px):
    """Perspective-warp `frame` to a top-down board. corners_px order: a1, h1, h8, a8."""
    src = np.array(corners_px, dtype=np.float32)
    dst = np.array([[0, WARP_SIZE], [WARP_SIZE, WARP_SIZE], [WARP_SIZE, 0], [0, 0]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(frame, matrix, (WARP_SIZE, WARP_SIZE))


def square_features(warped):
    """64 x 4 array for the center patch of each square, in LAB: the lightness's mean and spread,
    and the mean color a, b (minus 128, so gray is 0). The color tells pieces of similar
    lightness apart (red and green), and pieces from squares as light or dark as they are."""
    lab = cv2.cvtColor(warped, cv2.COLOR_BGR2LAB).astype(np.float32)
    margin = int(CELL * (1 - PATCH_FRACTION) / 2)
    feats = np.zeros((64, 4), dtype=np.float32)
    for i in range(64):
        x0, y0, x1, y1 = square_rect(i)
        patch = lab[y0 + margin:y1 - margin, x0 + margin:x1 - margin]
        lightness = patch[:, :, 0]
        feats[i] = (lightness.mean(), lightness.std(),
                    patch[:, :, 1].mean() - 128, patch[:, :, 2].mean() - 128)
    return feats


def fit_centroids(feats, occupancy=START_OCC, fallback=None):
    """Class centroids from a board whose occupancy is known (the starting position, or the game's
    position mid-game), separately for light and dark squares. A class with no square on one shade
    (late in a game: no White piece on a dark square) keeps its centroid from `fallback`."""
    centroids = {}
    for shade in ("dark", "light"):
        centroids[shade] = {}
        for cls in CLASSES:
            idx = [i for i in range(64) if _shade(i) == shade and occupancy[i] == cls]
            if idx:
                centroids[shade][cls] = feats[idx].mean(axis=0).tolist()
            elif fallback is not None:
                centroids[shade][cls] = list(fallback[shade][cls])
            else:
                raise ValueError(f"no {cls!r} square on a {shade} square to learn its color from")
    return centroids


def classify(feats, centroids):
    """Nearest-centroid classification -> (occupancy string, list of low-confidence squares)."""
    chars, low_confidence = [], []
    for i in range(64):
        cents = centroids[_shade(i)]
        dists = sorted((float(np.linalg.norm(feats[i] - np.array(cents[c]))), c) for c in CLASSES)
        chars.append(dists[0][1])
        if dists[1][0] > 0 and dists[0][0] / dists[1][0] > LOW_CONFIDENCE_RATIO:
            low_confidence.append(chess.square_name(i))
    return "".join(chars), low_confidence


def match_lighting(feats, frame, calib):
    """Square features as if lit like the calibration frame.

    The markers' black and white in `frame` are mapped onto their lightness at calibration, and
    every square with them (a straight line through both), so the whole picture getting brighter
    or darker (room light, a screen's brightness) doesn't change the classes. A change in one
    place only (a shadow, a lit LED) isn't corrected. Unchanged when the calibration has no
    markers (manual corners) or no marker is clear in `frame`.
    """
    if calib["levels"] is None:
        return feats
    now = marker_levels(frame, calib["markers_px"])
    if now is None or now[1] - now[0] < MIN_CONTRAST:
        return feats
    (black0, white0), (black, white) = calib["levels"], now
    gain = (white0 - black0) / (white - black)
    matched = feats.copy()
    matched[:, 0] = black0 + (feats[:, 0] - black) * gain  # mean
    matched[:, 1] = feats[:, 1] * gain                       # spread
    return matched                                           # the color stays as it is


def _orientation_ok(feats, pieces=DEFAULT_PIECES):
    """Quick checks that the warped board could be the starting position the right way round.

    - empty dark squares must be darker than empty light squares (catches 90° turns and the
      mirror images that swap the square colors)
    - ranks 1-2 must hold White's pieces, ranks 7-8 Black's (catches 180° turns). White and black
      pieces are told apart by lightness (`pieces` says which set is the lighter one). With a
      colored set, by color: ranks 1-2 must be clearly closer to White's color, and 7-8 to
      Black's, than the other way round, and each colored side must clearly lean toward its
      color (white and black pieces with red and blue set must fail, also on a colored board).
    Mirror images along a diagonal pass both; calibrate_from_frame() rules them out.
    """
    empty = [i for i in range(64) if START_OCC[i] == "."]
    dark = np.mean([feats[i, 0] for i in empty if is_dark_square(i)])
    light = np.mean([feats[i, 0] for i in empty if not is_dark_square(i)])
    if not dark < light:
        return False
    near = [i for i in range(64) if START_OCC[i] == "W"]   # ranks 1-2
    far = [i for i in range(64) if START_OCC[i] == "B"]    # ranks 7-8
    white, black = pieces
    if white in NEUTRAL and black in NEUTRAL:
        near_l, far_l = np.mean(feats[near, 0]), np.mean(feats[far, 0])
        return near_l > far_l if white == "white" else near_l < far_l
    # Colors relative to the empty squares: a camera's color cast (e.g. yellowish) or a colored
    # board moves the squares and the pieces alike.
    board_ab = feats[empty, 2:].mean(axis=0)
    near_ab, far_ab = feats[near, 2:].mean(axis=0) - board_ab, feats[far, 2:].mean(axis=0) - board_ab
    want_w, want_b = np.array(PIECE_COLORS[white], float), np.array(PIECE_COLORS[black], float)
    this_way = np.linalg.norm(near_ab - want_w) + np.linalg.norm(far_ab - want_b)
    other_way = np.linalg.norm(near_ab - want_b) + np.linalg.norm(far_ab - want_w)
    if other_way - this_way < MIN_COLOR_MARGIN:
        return False
    # Each colored side must lean toward its color compared with the other side: a washed-out
    # picture (a bright room) makes light-blue pieces almost gray, but still bluer than the red.
    for side_ab, other_ab, want, name in ((near_ab, far_ab, want_w, white), (far_ab, near_ab, want_b, black)):
        if name not in NEUTRAL and np.dot(side_ab - other_ab, want / np.linalg.norm(want)) < MIN_COLOR_LEAN:
            return False
    return True


def _scatter(feats, centroids, occupancy=START_OCC):
    """How far the squares are from their class centroids (lower = better fit)."""
    return sum(float(np.sum((feats[i] - centroids[_shade(i)][occupancy[i]]) ** 2)) for i in range(64))


def _around_the_board(corners):
    """The 4 corners in order around their middle, so any marker can sit in any corner."""
    cx, cy = np.mean(corners, axis=0)
    return sorted(corners, key=lambda p: np.arctan2(p[1] - cy, p[0] - cx))


def _corner_orders(corners):
    """The 8 ways to read 4 corners as a1, h1, h8, a8: each rotation, as given and mirrored."""
    mirrored = [corners[0], corners[3], corners[2], corners[1]]
    for order in (corners, mirrored):
        for shift in range(4):
            yield order[shift:] + order[:shift]


def calibrate_from_frame(frame, corners_px, markers_px=None, pieces=DEFAULT_PIECES):
    """Fit a calibration from one frame of the board in the starting position.

    `pieces` is (White's color, Black's color) from the config: which side is White is told by
    them (section 1.6).

    `markers_px` (in ARUCO_IDS order, None for a marker not seen; None altogether with manual
    corners) is kept with their black and white lightness now, for match_lighting() on later frames.

    `corners_px` may come in any order. Tries the 8 ways they can map to a1, h1, h8, a8 going
    around the board. Among those that pass
    _orientation_ok(), keeps the one whose squares fit their starting-position class best: a board
    mirrored along a diagonal mixes pieces and empty squares in every class, so it fits badly.
    Returns a calibration dict, or None if no order fits.
    """
    corners = _around_the_board([list(map(float, c)) for c in corners_px])
    best = None
    for order in _corner_orders(corners):
        feats = square_features(warp_board(frame, order))
        if not _orientation_ok(feats, pieces):
            continue
        centroids = fit_centroids(feats)
        scatter = _scatter(feats, centroids)
        if best is None or scatter < best[0]:
            best = (scatter, order, feats, centroids)
    if best is None:
        return None

    _, order, feats, centroids = best
    occupancy, low_confidence = classify(feats, centroids)
    h, w = frame.shape[:2]
    levels = marker_levels(frame, markers_px) if markers_px is not None else None
    return {
        "corners_px": [[round(x, 1), round(y, 1)] for x, y in order],
        "frame_size": [w, h],
        "centroids": centroids,
        "markers_px": [None if m is None else [[round(x, 1), round(y, 1)] for x, y in m] for m in markers_px]
                      if levels else None,
        "levels": [round(levels[0], 1), round(levels[1], 1)] if levels else None,
        "occupancy": occupancy,
        "low_confidence": low_confidence,
    }


def recalibrate_from_frame(frame, corners_px, markers_px, occupancy, previous):
    """Calibrate again mid-game (the camera was bumped), with the pieces where the game says
    (`occupancy`) instead of the starting position.

    The corner closest to `previous`'s a1 is a1 again: a bump moves the board a little in the
    picture, not round. As a check, the squares must fit `occupancy` better that way round than
    any other; else None (moved too far, or the board isn't as the game says)."""
    corners = _around_the_board([list(map(float, c)) for c in corners_px])
    old = np.array(previous["corners_px"], dtype=float)
    orders = list(_corner_orders(corners))
    nearest = min(orders, key=lambda o: float(np.linalg.norm(np.array(o) - old, axis=1).sum()))
    fits = []
    for order in orders:
        feats = square_features(warp_board(frame, order))
        centroids = fit_centroids(feats, occupancy, fallback=previous["centroids"])
        fits.append((_scatter(feats, centroids, occupancy), order, feats, centroids))
    best = min(fits, key=lambda f: f[0])
    if best[1] is not nearest:
        return None
    _, order, feats, centroids = best
    occ, low_confidence = classify(feats, centroids)
    h, w = frame.shape[:2]
    levels = marker_levels(frame, markers_px) if markers_px is not None else None
    return {
        "corners_px": [[round(x, 1), round(y, 1)] for x, y in order],
        "frame_size": [w, h],
        "centroids": centroids,
        "markers_px": [None if m is None else [[round(x, 1), round(y, 1)] for x, y in m] for m in markers_px]
                      if levels else None,
        "levels": [round(levels[0], 1), round(levels[1], 1)] if levels else None,
        "occupancy": occ,
        "low_confidence": low_confidence,
    }


def analyze_frame(frame, calib):
    """Frame + calibration -> (warped image, occupancy, low-confidence squares)."""
    warped = warp_board(frame, calib["corners_px"])
    feats = match_lighting(square_features(warped), frame, calib)
    occupancy, low_confidence = classify(feats, calib["centroids"])
    return warped, occupancy, low_confidence


def draw_debug(warped, occupancy, low_confidence):
    """Warped board with grid lines and the detected color of each square."""
    img = warped.copy()
    for k in range(9):
        cv2.line(img, (k * CELL, 0), (k * CELL, WARP_SIZE), (0, 255, 0), 1)
        cv2.line(img, (0, k * CELL), (WARP_SIZE, k * CELL), (0, 255, 0), 1)
    low = set(low_confidence)
    for i, ch in enumerate(occupancy):
        x0, y0, _, _ = square_rect(i)
        name = chess.square_name(i)
        color = (0, 0, 255) if name in low else (0, 255, 0)
        cv2.putText(img, name, (x0 + 3, y0 + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, color, 1)
        if ch != ".":
            cv2.putText(img, ch, (x0 + CELL // 2 - 10, y0 + CELL // 2 + 10),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 2)
    return img
