"""Draw a synthetic chessboard photo for tests: board in perspective, optional ArUco markers and hand."""

import cv2
import numpy as np

from checkmate.camera import START_FEN, occupancy_from_fen
from checkmate.camera.aruco import ARUCO_IDS, marker_image

BOARD = 640
SQ = BOARD // 8
MARKER = 100
MARGIN = 140
CANVAS = BOARD + 2 * MARGIN
FRAME_W, FRAME_H = 1280, 720

LIGHT = (181, 217, 240)
DARK = (99, 136, 181)
SKIN = (140, 170, 220)

# Other boards and piece sets for render(colors=...), BGR: a black and white board, red and blue
# pieces. This red is darker than this blue, so lightness alone puts White on the wrong side.
BLACK_AND_WHITE = {"light": (235, 235, 235), "dark": (40, 40, 40)}
RED, BLUE, GREEN = (40, 40, 210), (220, 120, 40), (40, 150, 40)

# Where the canvas corners land in the camera frame (a slightly tilted view).
CANVAS_IN_FRAME = np.float32([[300, 20], [990, 50], [1060, 700], [230, 690]])  # TL, TR, BR, BL

AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"


def _canvas_to_frame_matrix():
    src = np.float32([[0, 0], [CANVAS, 0], [CANVAS, CANVAS], [0, CANVAS]])
    return cv2.getPerspectiveTransform(src, CANVAS_IN_FRAME)


def expected_corners():
    """Board corners a1, h1, h8, a8 in frame pixels."""
    m = MARGIN
    pts = np.float32([[[m, m + BOARD]], [[m + BOARD, m + BOARD]], [[m + BOARD, m]], [[m, m]]])
    return cv2.perspectiveTransform(pts, _canvas_to_frame_matrix()).reshape(4, 2).tolist()


def render(occupancy, markers=True, hand=False, light=1.0, glare=0, missing=(), colors=None, rim=0.0):
    """Camera frame of the board. `hand` adds a hand-sized blob over e2-e3 (about 1.5 squares).
    `missing` lists board corners ("a1", ...) left without their marker. `colors` replaces the
    squares' ("light", "dark") and the pieces' ("white", "black": solid discs) BGR colors. `rim`
    adds a light border this many squares wide around the squares, the markers outside it.

    `light` scales the brightness of everything on the board (a dimmer room), `glare` adds to it
    (a washed-out picture).
    """
    canvas = np.full((CANVAS, CANVAS, 3), 255, np.uint8)
    colors = colors or {}
    border = round(rim * SQ)
    if border:
        cv2.rectangle(canvas, (MARGIN - border, MARGIN - border),
                      (MARGIN + BOARD + border - 1, MARGIN + BOARD + border - 1), (215, 215, 215), -1)
    for i in range(64):
        file, rank = i % 8, i // 8
        x0, y0 = MARGIN + file * SQ, MARGIN + (7 - rank) * SQ
        dark = (file + rank) % 2 == 0
        square = colors.get("dark", DARK) if dark else colors.get("light", LIGHT)
        cv2.rectangle(canvas, (x0, y0), (x0 + SQ - 1, y0 + SQ - 1), square, -1)
        center = (x0 + SQ // 2, y0 + SQ // 2)
        if occupancy[i] == "W":
            if "white" in colors:
                cv2.circle(canvas, center, 28, colors["white"], -1)
            else:
                cv2.circle(canvas, center, 28, (235, 235, 235), -1)
                cv2.circle(canvas, center, 28, (60, 60, 60), 2)
        elif occupancy[i] == "B":
            cv2.circle(canvas, center, 28, colors.get("black", (30, 30, 30)), -1)

    if hand:
        center = (MARGIN + 4 * SQ + SQ // 2, MARGIN + 6 * SQ)  # e-file, between ranks 2 and 3
        cv2.ellipse(canvas, center, (SQ // 2, SQ * 3 // 4), 0, 0, 360, SKIN, -1)

    if markers:
        lo, hi = MARGIN - MARKER - border, MARGIN + BOARD + border
        # a1 bottom-left, h1 bottom-right, h8 top-right, a8 top-left
        positions = {"a1": (lo, hi), "h1": (hi, hi), "h8": (hi, lo), "a8": (lo, lo)}
        for corner, marker_id in ARUCO_IDS.items():
            if corner in missing:
                continue
            x, y = positions[corner]
            img = marker_image(marker_id, MARKER)
            canvas[y:y + MARKER, x:x + MARKER] = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)

    canvas = np.clip(canvas.astype(np.float32) * light + glare, 0, 255).astype(np.uint8)
    return cv2.warpPerspective(canvas, _canvas_to_frame_matrix(), (FRAME_W, FRAME_H),
                               borderValue=(90, 90, 90))


START_OCC = occupancy_from_fen(START_FEN)
