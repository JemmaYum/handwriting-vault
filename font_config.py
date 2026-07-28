"""Configuration for vectorization and TrueType font building."""

from __future__ import annotations

# Optional explicit path. The POTRACE_PATH environment variable takes priority,
# then this value, then potrace.exe on PATH. Keep this unset in version control
# so a clone does not depend on one developer's machine.
POTRACE_PATH: str | None = None
POTRACE_TURDSIZE = 2
POTRACE_TIMEOUT_SECONDS = 30
TRACE_ALPHA_THRESHOLD = 128

UNITS_PER_EM = 1000
ASCENDER = 880
DESCENDER = -120
SIDE_BEARING = 40
CJK_ADVANCE_MODE = "proportional"  # "fixed" or "proportional"
CJK_SIDE_BEARING = 70
PUNCT_SIDE_BEARING = 90
CJK_MIN_ADVANCE = 260
SPACE_ADVANCE_WIDTH = 500
CU2QU_MAX_ERROR = 1.0

FAMILY_NAME = "Jemma Handwriting"
STYLE_NAME = "Regular"
VERSION = "1.000"
OUTPUT_FILENAME = "JemmaHandwriting-Regular.ttf"

# CJK ideographs and fullwidth punctuation are classified separately so their
# proportional side bearings can be tuned independently.
CJK_IDEOGRAPH_RANGES = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0x20000, 0x2FA1F),
    (0x30000, 0x323AF),
)

FULLWIDTH_PUNCTUATION_RANGES = (
    (0x3000, 0x303F),
    (0xFE10, 0xFE1F),
    (0xFE30, 0xFE4F),
    (0xFF01, 0xFF0F),
    (0xFF1A, 0xFF20),
    (0xFF3B, 0xFF40),
    (0xFF5B, 0xFF60),
    (0xFFE0, 0xFFE6),
)
