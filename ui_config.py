"""Local Web console configuration."""

from __future__ import annotations

import os

HOST = "127.0.0.1"
PORT = int(os.environ.get("HF_UI_PORT", "8787"))
OPEN_BROWSER = True
MAX_UPLOAD_BYTES = 512 * 1024 * 1024

