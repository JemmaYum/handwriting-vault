"""Handwriting template geometry.

This module is the single source of truth for every pixel coordinate used by
template generation and, later, glyph ingestion.  Pillow-style bounding boxes
use an exclusive right and bottom edge.
"""

from __future__ import annotations

import os
from pathlib import Path

# Canvas
CANVAS_WIDTH = 3600
CANVAS_HEIGHT = 4800

# Grid
COLUMNS = 5
ROWS = 6
CELLS_PER_PAGE = COLUMNS * ROWS
CELL_WIDTH = 600
CELL_HEIGHT = 600

# Horizontal layout: 180 + (5 * 600) + (4 * 60) + 180 = 3600
LEFT_MARGIN = 180
RIGHT_MARGIN = 180
COLUMN_GAP = 60

# Vertical layout:
# 180 + (6 * 100) + (6 * 600) + (5 * 50) + 170 = 4800
TOP_MARGIN = 180
BOTTOM_MARGIN = 170
PROMPT_HEIGHT = 100
ROW_GAP = 50

# Drawing
BACKGROUND_COLOR = "#FFFFFF"
GRID_COLOR = "#C8C8C8"
TEXT_COLOR = "#777777"
GRID_LINE_WIDTH = 4
LATIN_GUIDE_LINE_WIDTH = 2
LATIN_BASELINE_WIDTH = 5
LATIN_TOP_OFFSET = 60
PROMPT_FONT_SIZE = 52
HEADER_FONT_SIZE = 48


def latin_guide_ys(top: int) -> tuple[int, int, int, int]:
    """Return top, cap, baseline and bottom guide y coordinates."""
    baseline = top + CELL_HEIGHT // 2
    top_line = top + LATIN_TOP_OFFSET
    cap_line = (top_line + baseline) // 2
    bottom_line = (baseline + top + CELL_HEIGHT) // 2
    return top_line, cap_line, baseline, bottom_line

# Asset grid: 160 + (4 * 760) + (3 * 80) + 160 = 3600
ASSET_COLUMNS = 4
ASSET_ROWS = 5
ASSET_CELLS_PER_PAGE = ASSET_COLUMNS * ASSET_ROWS
ASSET_CELL_WIDTH = 760
ASSET_CELL_HEIGHT = 760
ASSET_LEFT_MARGIN = 160
ASSET_RIGHT_MARGIN = 160
ASSET_COLUMN_GAP = 80

# 250 + (5 * 760) + (4 * 100) + 350 = 4800
ASSET_TOP_MARGIN = 250
ASSET_BOTTOM_MARGIN = 350
ASSET_ROW_GAP = 100
ASSET_GRID_COLOR = "#C8C8C8"
ASSET_GRID_LINE_WIDTH = 4

# Ingest detection. A pixel counts as handwriting when alpha is strictly
# greater than INK_ALPHA_THRESHOLD. A cell needs at least MIN_INK_PIXELS.
INK_ALPHA_THRESHOLD = 16
MIN_INK_PIXELS = 100

# Windows template font detection, in priority order after HF_FONT_PATH.
WINDOWS_RENDER_FONT_PATHS = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
)


def render_font_path() -> Path | None:
    """Return the first configured, existing template font path."""
    candidates = []
    environment_path = os.environ.get("HF_FONT_PATH")
    if environment_path:
        candidates.append(environment_path)
    candidates.extend(WINDOWS_RENDER_FONT_PATHS)
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file():
            return path
    return None


def cell_bbox(row: int, col: int) -> tuple[int, int, int, int]:
    """Return the exact Pillow crop bbox for a cell's 600x600 writing area."""
    if not 0 <= row < ROWS:
        raise ValueError(f"row must be in 0..{ROWS - 1}, got {row}")
    if not 0 <= col < COLUMNS:
        raise ValueError(f"col must be in 0..{COLUMNS - 1}, got {col}")

    left = LEFT_MARGIN + col * (CELL_WIDTH + COLUMN_GAP)
    top = TOP_MARGIN + PROMPT_HEIGHT + row * (
        PROMPT_HEIGHT + CELL_HEIGHT + ROW_GAP
    )
    return left, top, left + CELL_WIDTH, top + CELL_HEIGHT


def prompt_bbox(row: int, col: int) -> tuple[int, int, int, int]:
    """Return the prompt area immediately above a writing cell."""
    left, cell_top, right, _ = cell_bbox(row, col)
    return left, cell_top - PROMPT_HEIGHT, right, cell_top


def asset_cell_bbox(row: int, col: int) -> tuple[int, int, int, int]:
    """Return the exact Pillow crop bbox for an asset drawing cell."""
    if not 0 <= row < ASSET_ROWS:
        raise ValueError(
            f"asset row must be in 0..{ASSET_ROWS - 1}, got {row}"
        )
    if not 0 <= col < ASSET_COLUMNS:
        raise ValueError(
            f"asset col must be in 0..{ASSET_COLUMNS - 1}, got {col}"
        )
    left = ASSET_LEFT_MARGIN + col * (
        ASSET_CELL_WIDTH + ASSET_COLUMN_GAP
    )
    top = ASSET_TOP_MARGIN + row * (
        ASSET_CELL_HEIGHT + ASSET_ROW_GAP
    )
    return (
        left,
        top,
        left + ASSET_CELL_WIDTH,
        top + ASSET_CELL_HEIGHT,
    )


def validate_layout() -> None:
    """Fail early if edited configuration no longer fits the canvas."""
    if (
        LEFT_MARGIN
        + COLUMNS * CELL_WIDTH
        + (COLUMNS - 1) * COLUMN_GAP
        + RIGHT_MARGIN
        != CANVAS_WIDTH
    ):
        raise ValueError("horizontal layout does not add up to CANVAS_WIDTH")
    if (
        TOP_MARGIN
        + ROWS * PROMPT_HEIGHT
        + ROWS * CELL_HEIGHT
        + (ROWS - 1) * ROW_GAP
        + BOTTOM_MARGIN
        != CANVAS_HEIGHT
    ):
        raise ValueError("vertical layout does not add up to CANVAS_HEIGHT")
    if not 0 <= INK_ALPHA_THRESHOLD <= 254:
        raise ValueError("INK_ALPHA_THRESHOLD must be in 0..254")
    if MIN_INK_PIXELS < 1:
        raise ValueError("MIN_INK_PIXELS must be at least 1")
    if (
        ASSET_LEFT_MARGIN
        + ASSET_COLUMNS * ASSET_CELL_WIDTH
        + (ASSET_COLUMNS - 1) * ASSET_COLUMN_GAP
        + ASSET_RIGHT_MARGIN
        != CANVAS_WIDTH
    ):
        raise ValueError("asset horizontal layout does not fit the canvas")
    if (
        ASSET_TOP_MARGIN
        + ASSET_ROWS * ASSET_CELL_HEIGHT
        + (ASSET_ROWS - 1) * ASSET_ROW_GAP
        + ASSET_BOTTOM_MARGIN
        != CANVAS_HEIGHT
    ):
        raise ValueError("asset vertical layout does not fit the canvas")
