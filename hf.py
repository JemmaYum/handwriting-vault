#!/usr/bin/env python3
"""CLI for the personal handwriting font pipeline."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import unicodedata
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    print("错误：缺少 Pillow。请运行 python -m pip install Pillow", file=sys.stderr)
    raise SystemExit(1)

import layout

ROOT = Path(__file__).resolve().parent
TEMPLATES_DIR = ROOT / "templates"
INBOX_DIR = ROOT / "inbox"
GLYPHS_DIR = ROOT / "glyphs"
FONT_DIR = ROOT / "font"
SOURCES_DIR = ROOT / "sources"
ASSETS_DIR = ROOT / "assets"
ASSETS_REGISTRY_PATH = ROOT / "assets.json"
ASSETS_CSV_PATH = ROOT / "assets.csv"
ASSET_STAGING_DIR = INBOX_DIR / "asset_staging"
MANIFEST_PATH = ROOT / "manifest.json"
MANIFEST_CSV_PATH = ROOT / "manifest.csv"
MANIFEST_VERSION = 1
FONTSETS_VERSION = 1
DEFAULT_SET_ID = "default"
SET_ID_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,31}")

CSV_FIELDS = [
    "set_id",
    "char",
    "codepoint",
    "status",
    "page",
    "row",
    "col",
    "sources",
    "glyph_file",
    "rewrite",
    "history",
    "added_at",
    "updated_at",
]

# Unicode ranges whose members are overwhelmingly emoji or emoji components.
# Format controls such as the zero-width joiner are rejected by category;
# variation selectors and the enclosing keycap are covered below.
EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),
    (0x1FC00, 0x1FFFF),
    (0x2600, 0x26FF),
    (0x2700, 0x27BF),
    (0x2300, 0x23FF),
    (0xFE00, 0xFE0F),
    (0xE0100, 0xE01EF),
)
EMOJI_SINGLETONS = {
    0x00A9,
    0x00AE,
    0x203C,
    0x2049,
    0x2122,
    0x2139,
    0x20E3,
    0x25AA,
    0x25AB,
    0x25B6,
    0x25C0,
    0x25FB,
    0x25FC,
    0x25FD,
    0x25FE,
    0x2B50,
    0x2B55,
    0x3030,
    0x303D,
    0x3297,
    0x3299,
}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def fontsets_path() -> Path:
    return ROOT / "fontsets.json"


def migration_backup_path() -> Path:
    return ROOT / "manifest.pre-fontsets.backup.json"


def validate_set_id(set_id: str) -> str:
    normalized = str(set_id).strip().lower()
    if SET_ID_PATTERN.fullmatch(normalized) is None:
        raise ValueError(
            "set_id 必须以小写英文字母开头，且只包含小写字母、数字、"
            "短横线或下划线（最长 32 个字符）"
        )
    return normalized


def default_fontset() -> dict[str, str]:
    import font_config

    return {
        "set_id": DEFAULT_SET_ID,
        "display_name": "默认字体集",
        "family_name": font_config.FAMILY_NAME,
        "grid_style": "mi",
        "created_at": now_iso(),
    }


def normalize_fontsets(data: Any) -> dict[str, Any]:
    if isinstance(data, list):
        data = {"version": FONTSETS_VERSION, "fontsets": data}
    if not isinstance(data, dict) or not isinstance(
        data.get("fontsets"), list
    ):
        raise RuntimeError("fontsets.json 必须包含 fontsets 列表")
    data.setdefault("version", FONTSETS_VERSION)
    if data["version"] != FONTSETS_VERSION:
        raise RuntimeError(
            f"不支持的 fontsets 版本: {data['version']!r}"
        )
    seen: set[str] = set()
    for item in data["fontsets"]:
        if not isinstance(item, dict):
            raise RuntimeError("fontsets.json 中的字体集必须是对象")
        set_id = validate_set_id(str(item.get("set_id", "")))
        if set_id in seen:
            raise RuntimeError(f"fontsets.json 中 set_id 重复：{set_id}")
        seen.add(set_id)
        item["set_id"] = set_id
        for field in ("display_name", "family_name", "created_at"):
            if not str(item.get(field, "")).strip():
                raise RuntimeError(f"字体集 {set_id} 缺少 {field}")
            item[field] = str(item[field]).strip()
        item.setdefault("grid_style", "mi")
        if item["grid_style"] not in {"mi", "latin"}:
            raise RuntimeError(
                f"字体集 {set_id} 的 grid_style 必须是 mi 或 latin"
            )
    return data


def load_fontsets() -> dict[str, Any]:
    path = fontsets_path()
    if not path.exists():
        data = {
            "version": FONTSETS_VERSION,
            "fontsets": [default_fontset()],
        }
        atomic_write_text(
            path, json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        )
        return data
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"无法读取 fontsets.json: {exc}") from exc
    raw_items = (
        data
        if isinstance(data, list)
        else data.get("fontsets", [])
        if isinstance(data, dict)
        else []
    )
    missing_grid_style = any(
        isinstance(item, dict) and "grid_style" not in item
        for item in raw_items
    )
    normalized = normalize_fontsets(data)
    if not any(
        item["set_id"] == DEFAULT_SET_ID
        for item in normalized["fontsets"]
    ):
        normalized["fontsets"].insert(0, default_fontset())
        write_fontsets(normalized)
    elif missing_grid_style:
        write_fontsets(normalized)
    return normalized


def write_fontsets(data: dict[str, Any]) -> None:
    normalized = normalize_fontsets(data)
    atomic_write_text(
        fontsets_path(),
        json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
    )


def get_fontset(set_id: str = DEFAULT_SET_ID) -> dict[str, str]:
    normalized = validate_set_id(set_id)
    for item in load_fontsets()["fontsets"]:
        if item["set_id"] == normalized:
            return item
    raise ValueError(f"字体集 {normalized!r} 不存在")


def create_fontset(
    set_id: str,
    display_name: str,
    family_name: str,
    grid_style: str = "mi",
) -> dict[str, str]:
    ensure_project_dirs()
    normalized = validate_set_id(set_id)
    display_name = str(display_name).strip()
    family_name = str(family_name).strip()
    if not display_name or not family_name:
        raise ValueError("显示名和 family name 不能为空")
    if grid_style not in {"mi", "latin"}:
        raise ValueError("grid_style 必须是 mi 或 latin")
    data = load_fontsets()
    if any(item["set_id"] == normalized for item in data["fontsets"]):
        raise ValueError(f"字体集 {normalized!r} 已存在")
    item = {
        "set_id": normalized,
        "display_name": display_name,
        "family_name": family_name,
        "grid_style": grid_style,
        "created_at": now_iso(),
    }
    data["fontsets"].append(item)
    write_fontsets(data)
    template_set_dir(normalized).mkdir(parents=True, exist_ok=True)
    glyph_set_dir(normalized).mkdir(parents=True, exist_ok=True)
    (glyph_set_dir(normalized) / "history").mkdir(
        parents=True, exist_ok=True
    )
    return item


def template_set_dir(set_id: str) -> Path:
    return TEMPLATES_DIR / validate_set_id(set_id)


def glyph_set_dir(set_id: str) -> Path:
    return GLYPHS_DIR / validate_set_id(set_id)


def template_filename(set_id: str, page_number: int) -> str:
    set_id = validate_set_id(set_id)
    prefix = "" if set_id == DEFAULT_SET_ID else f"{set_id}_"
    return f"{prefix}page_{page_number:03d}.png"


def parse_page_filename(filename: str) -> tuple[str, int] | None:
    match = re.fullmatch(
        r"(?:(?P<set>[a-z][a-z0-9_-]{0,31})_)?page_(?P<page>\d+)\.png",
        Path(filename).name,
        flags=re.IGNORECASE,
    )
    if match is None:
        return None
    set_id = (match.group("set") or DEFAULT_SET_ID).lower()
    return validate_set_id(set_id), int(match.group("page"))


def _move_legacy_file(source: Path, destination: Path) -> bool:
    if not source.exists():
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if source.is_file() and destination.is_file():
            if source.read_bytes() == destination.read_bytes():
                source.unlink()
                return True
        raise RuntimeError(
            f"迁移冲突：{source} 与目标 {destination} 同时存在"
        )
    source.replace(destination)
    return True


def migrate_legacy_structure() -> bool:
    """Move pre-fontset data into default. Safe to call repeatedly."""
    fontsets_was_missing = not fontsets_path().exists()
    load_fontsets()
    changed = False
    manifest: dict[str, Any] | None = None
    legacy_manifest = False
    if MANIFEST_PATH.exists():
        try:
            manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"无法读取 manifest.json: {exc}") from exc
        characters = manifest.get("characters", [])
        pages = manifest.get("pages", [])
        legacy_manifest = fontsets_was_missing or any(
            isinstance(item, dict) and "set_id" not in item
            for item in [*pages, *characters]
        )
        if legacy_manifest:
            backup = migration_backup_path()
            if not backup.exists():
                shutil.copy2(MANIFEST_PATH, backup)
            for item in pages:
                if isinstance(item, dict):
                    item.setdefault("set_id", DEFAULT_SET_ID)
            for item in characters:
                if isinstance(item, dict):
                    item.setdefault("set_id", DEFAULT_SET_ID)
            changed = True

    default_glyphs = glyph_set_dir(DEFAULT_SET_ID)
    default_templates = template_set_dir(DEFAULT_SET_ID)
    for source in list(GLYPHS_DIR.glob("*.png")):
        changed |= _move_legacy_file(source, default_glyphs / source.name)
    legacy_history = GLYPHS_DIR / "history"
    if legacy_history.is_dir():
        for source in list(legacy_history.iterdir()):
            if source.is_file():
                changed |= _move_legacy_file(
                    source, default_glyphs / "history" / source.name
                )
        try:
            legacy_history.rmdir()
        except OSError:
            pass
    for source in list(TEMPLATES_DIR.glob("page_*.png")):
        changed |= _move_legacy_file(source, default_templates / source.name)

    if changed and manifest is not None:
        write_manifest(manifest)
    return changed


def ensure_project_dirs() -> None:
    for directory in (
        TEMPLATES_DIR,
        INBOX_DIR,
        INBOX_DIR / "processed",
        GLYPHS_DIR,
        FONT_DIR,
        SOURCES_DIR,
        ASSETS_DIR,
        ASSET_STAGING_DIR,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    migrate_legacy_structure()
    for item in load_fontsets()["fontsets"]:
        template_set_dir(item["set_id"]).mkdir(parents=True, exist_ok=True)
        (glyph_set_dir(item["set_id"]) / "history").mkdir(
            parents=True, exist_ok=True
        )


def empty_manifest() -> dict[str, Any]:
    return {"version": MANIFEST_VERSION, "pages": [], "characters": []}


def normalize_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Add backwards-compatible character fields in memory."""
    characters = manifest.get("characters")
    if not isinstance(characters, list):
        return manifest
    for record in characters:
        if not isinstance(record, dict):
            continue
        record.setdefault("rewrite", False)
        record.setdefault("history", [])
        record.setdefault("set_id", DEFAULT_SET_ID)
        if not isinstance(record["rewrite"], bool):
            record["rewrite"] = bool(record["rewrite"])
        if not isinstance(record["history"], list):
            record["history"] = []
    pages = manifest.get("pages")
    if isinstance(pages, list):
        for page in pages:
            if isinstance(page, dict):
                page.setdefault("set_id", DEFAULT_SET_ID)
    return manifest


def load_manifest() -> dict[str, Any]:
    ensure_project_dirs()
    if not MANIFEST_PATH.exists():
        return empty_manifest()
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"无法读取 {MANIFEST_PATH.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("manifest.json 顶层必须是 JSON 对象")
    if data.get("version") != MANIFEST_VERSION:
        raise RuntimeError(
            f"不支持的 manifest 版本: {data.get('version')!r}，"
            f"当前版本为 {MANIFEST_VERSION}"
        )
    if not isinstance(data.get("pages"), list) or not isinstance(
        data.get("characters"), list
    ):
        raise RuntimeError("manifest.json 缺少 pages 或 characters 列表")
    return normalize_manifest(data)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def write_manifest(manifest: dict[str, Any]) -> None:
    normalize_manifest(manifest)
    json_content = json.dumps(
        manifest, ensure_ascii=False, indent=2
    ) + "\n"
    atomic_write_text(MANIFEST_PATH, json_content)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{MANIFEST_CSV_PATH.name}.",
        suffix=".tmp",
        dir=MANIFEST_CSV_PATH.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for record in manifest["characters"]:
                row = {field: record.get(field) for field in CSV_FIELDS}
                row["sources"] = ";".join(record.get("sources", []))
                row["history"] = json.dumps(
                    record.get("history", []), ensure_ascii=False
                )
                writer.writerow(row)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(MANIFEST_CSV_PATH)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def is_emoji(char: str) -> bool:
    codepoint = ord(char)
    return codepoint in EMOJI_SINGLETONS or any(
        start <= codepoint <= end for start, end in EMOJI_RANGES
    )


def extract_characters(text: str) -> list[str]:
    """Return eligible characters once each, preserving first-seen order."""
    result: list[str] = []
    seen: set[str] = set()
    for char in text:
        category = unicodedata.category(char)
        if (
            char in seen
            or char.isspace()
            or category[0] in {"C", "Z"}
            or is_emoji(char)
        ):
            continue
        seen.add(char)
        result.append(char)
    return result


def codepoint_label(char: str) -> str:
    return f"U+{ord(char):04X}"


def source_archive_name(text: str, input_path: Path | None) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    if input_path is None:
        stem = "text"
    else:
        stem = "".join(
            char if char.isalnum() or char in {"-", "_"} else "_"
            for char in input_path.stem
        ).strip("_") or "source"
    return f"{stem}_{digest}.txt"


def archive_source(text: str, input_path: Path | None) -> str:
    filename = source_archive_name(text, input_path)
    destination = SOURCES_DIR / filename
    if not destination.exists():
        atomic_write_text(destination, text)
    return filename


def load_render_fonts() -> tuple[ImageFont.FreeTypeFont, ImageFont.FreeTypeFont]:
    path = layout.render_font_path()
    if path is None:
        raise RuntimeError(
            "找不到可用的中文渲染字体。已按顺序检查 HF_FONT_PATH、"
            "C:/Windows/Fonts/msyh.ttc、C:/Windows/Fonts/simhei.ttf、"
            "C:/Windows/Fonts/simsun.ttc。\n"
            "请在 Windows PowerShell 中设置："
            '\n$env:HF_FONT_PATH = "C:\\路径\\到\\中文字体.ttf"'
        )
    try:
        prompt = ImageFont.truetype(str(path), layout.PROMPT_FONT_SIZE)
        header = ImageFont.truetype(str(path), layout.HEADER_FONT_SIZE)
    except OSError as exc:
        raise RuntimeError(f"无法加载渲染字体 {path}: {exc}") from exc
    return prompt, header


def draw_centered_text(
    draw: ImageDraw.ImageDraw,
    bbox: tuple[int, int, int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: str,
) -> None:
    text_bbox = draw.textbbox((0, 0), text, font=font)
    text_width = text_bbox[2] - text_bbox[0]
    text_height = text_bbox[3] - text_bbox[1]
    x = bbox[0] + (bbox[2] - bbox[0] - text_width) // 2 - text_bbox[0]
    y = bbox[1] + (bbox[3] - bbox[1] - text_height) // 2 - text_bbox[1]
    draw.text((x, y), text, font=font, fill=fill)


def draw_grid(
    draw: ImageDraw.ImageDraw,
    bbox: tuple[int, int, int, int],
    grid_style: str = "mi",
) -> None:
    left, top, right_exclusive, bottom_exclusive = bbox
    right = right_exclusive - 1
    bottom = bottom_exclusive - 1
    draw.rectangle(
        (left, top, right, bottom),
        outline=layout.GRID_COLOR,
        width=layout.GRID_LINE_WIDTH,
    )
    if grid_style == "latin":
        top_line, cap_line, baseline, bottom_line = (
            layout.latin_guide_ys(top)
        )
        for y in (top_line, cap_line, bottom_line):
            draw.line(
                (left, y, right, y),
                fill=layout.GRID_COLOR,
                width=layout.LATIN_GUIDE_LINE_WIDTH,
            )
        draw.line(
            (left, baseline, right, baseline),
            fill=layout.GRID_COLOR,
            width=layout.LATIN_BASELINE_WIDTH,
        )
    elif grid_style == "mi":
        middle_x = left + layout.CELL_WIDTH // 2
        middle_y = top + layout.CELL_HEIGHT // 2
        options = {
            "fill": layout.GRID_COLOR,
            "width": layout.GRID_LINE_WIDTH,
        }
        draw.line((middle_x, top, middle_x, bottom), **options)
        draw.line((left, middle_y, right, middle_y), **options)
        draw.line((left, top, right, bottom), **options)
        draw.line((right, top, left, bottom), **options)
    else:
        raise ValueError(f"未知 grid_style：{grid_style}")


def render_page(
    page_number: int,
    characters: Sequence[str],
    generated_at: str,
    output_path: Path,
    fonts: tuple[ImageFont.FreeTypeFont, ImageFont.FreeTypeFont],
    rewrite: bool = False,
    set_id: str = DEFAULT_SET_ID,
    grid_style: str = "mi",
) -> None:
    prompt_font, header_font = fonts
    image = Image.new(
        "RGB",
        (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
        layout.BACKGROUND_COLOR,
    )
    draw = ImageDraw.Draw(image)
    set_label = validate_set_id(set_id).upper()
    label = f"{set_label} PAGE {page_number:03d}"
    if rewrite:
        label += "    REWRITE"
    header = f"{label}    {generated_at[:10]}"
    draw.text(
        (layout.LEFT_MARGIN, 55),
        header,
        font=header_font,
        fill=layout.TEXT_COLOR,
    )

    for index in range(layout.CELLS_PER_PAGE):
        row, col = divmod(index, layout.COLUMNS)
        writing_bbox = layout.cell_bbox(row, col)
        draw_grid(draw, writing_bbox, grid_style=grid_style)
        if index < len(characters):
            draw_centered_text(
                draw,
                layout.prompt_bbox(row, col),
                characters[index],
                prompt_font,
                layout.TEXT_COLOR,
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.stem}.", suffix=".png", dir=output_path.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        image.save(temporary, format="PNG")
        temporary.replace(output_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def next_page_number(
    manifest: dict[str, Any], set_id: str = DEFAULT_SET_ID
) -> int:
    set_id = validate_set_id(set_id)
    page_numbers = [
        int(page["page"])
        for page in manifest["pages"]
        if page.get("set_id", DEFAULT_SET_ID) == set_id
    ]
    return max(page_numbers, default=0) + 1


def add_text(
    text: str,
    input_path: Path | None = None,
    set_id: str = DEFAULT_SET_ID,
) -> dict[str, Any]:
    """Add text to the project and return a UI/CLI-neutral result."""
    layout.validate_layout()
    ensure_project_dirs()
    fontset = get_fontset(set_id)
    set_id = fontset["set_id"]
    manifest = load_manifest()
    candidates = extract_characters(text)
    existing = {
        record["char"]: record
        for record in manifest["characters"]
        if record.get("set_id", DEFAULT_SET_ID) == set_id
    }
    new_characters = [char for char in candidates if char not in existing]

    # Stable content-addressed names make repeated identical inputs idempotent.
    source_id = source_archive_name(text, input_path)
    generated_at = now_iso()
    sources_changed = False
    for char in candidates:
        record = existing.get(char)
        if record is not None and source_id not in record["sources"]:
            record["sources"].append(source_id)
            record["updated_at"] = generated_at
            sources_changed = True

    if not new_characters:
        archive_source(text, input_path)
        if sources_changed:
            write_manifest(manifest)
        return {
            "new_count": 0,
            "new_characters": [],
            "template_files": [],
            "pages": [],
            "source_file": source_id,
            "set_id": set_id,
        }

    fonts = load_render_fonts()
    archive_source(text, input_path)
    page_number = next_page_number(manifest, set_id)
    generated_files: list[str] = []
    new_records: list[dict[str, Any]] = []
    new_pages: list[dict[str, Any]] = []

    try:
        for offset in range(0, len(new_characters), layout.CELLS_PER_PAGE):
            page_characters = new_characters[
                offset : offset + layout.CELLS_PER_PAGE
            ]
            filename = template_filename(set_id, page_number)
            output_path = template_set_dir(set_id) / filename
            if output_path.exists():
                raise RuntimeError(
                    f"拒绝覆盖已有模板 {output_path}；"
                    "请检查 manifest 与 templates"
                )
            render_page(
                page_number,
                page_characters,
                generated_at,
                output_path,
                fonts,
                set_id=set_id,
                grid_style=fontset["grid_style"],
            )
            generated_files.append(filename)
            new_pages.append(
                {
                    "page": page_number,
                    "set_id": set_id,
                    "generated_at": generated_at,
                    "template_file": filename,
                }
            )
            for index, char in enumerate(page_characters):
                row, col = divmod(index, layout.COLUMNS)
                new_records.append(
                    {
                        "char": char,
                        "set_id": set_id,
                        "codepoint": codepoint_label(char),
                        "status": "pending",
                        "page": page_number,
                        "row": row,
                        "col": col,
                        "sources": [source_id],
                        "glyph_file": None,
                        "rewrite": False,
                        "history": [],
                        "added_at": generated_at,
                        "updated_at": generated_at,
                    }
                )
            page_number += 1

        manifest["pages"].extend(new_pages)
        manifest["characters"].extend(new_records)
        write_manifest(manifest)
    except Exception:
        for filename in generated_files:
            (template_set_dir(set_id) / filename).unlink(missing_ok=True)
        raise
    return {
        "new_count": len(new_characters),
        "new_characters": new_characters,
        "template_files": generated_files,
        "pages": [page["page"] for page in new_pages],
        "source_file": source_id,
        "set_id": set_id,
    }


def find_character(
    manifest: dict[str, Any],
    codepoint: str,
    set_id: str = DEFAULT_SET_ID,
) -> dict[str, Any]:
    normalized = codepoint.strip().upper()
    set_id = validate_set_id(set_id)
    for record in manifest["characters"]:
        if (
            record.get("set_id", DEFAULT_SET_ID) == set_id
            and str(record.get("codepoint", "")).upper() == normalized
        ):
            return record
    raise ValueError(f"字符 {codepoint} 未在 manifest 中登记")


def set_rewrite_marker(
    codepoint: str,
    enabled: bool,
    set_id: str = DEFAULT_SET_ID,
) -> dict[str, Any]:
    """Mark or unmark one archived character for a rewrite page."""
    ensure_project_dirs()
    manifest = load_manifest()
    set_id = get_fontset(set_id)["set_id"]
    record = find_character(manifest, codepoint, set_id)
    if record.get("status") != "archived":
        raise ValueError("只有已归档字形可以标记重写")
    enabled = bool(enabled)
    if bool(record.get("rewrite")) != enabled:
        record["rewrite"] = enabled
        write_manifest(manifest)
    return {
        "char": record["char"],
        "codepoint": record["codepoint"],
        "rewrite": bool(record["rewrite"]),
        "rewrite_count": sum(
            bool(item.get("rewrite"))
            for item in manifest["characters"]
            if item.get("set_id", DEFAULT_SET_ID) == set_id
        ),
        "set_id": set_id,
    }


def create_rewrite_pages(
    set_id: str = DEFAULT_SET_ID,
) -> dict[str, Any]:
    """Create fresh template pages for every marked archived character."""
    layout.validate_layout()
    ensure_project_dirs()
    fontset = get_fontset(set_id)
    set_id = fontset["set_id"]
    manifest = load_manifest()
    records = [
        record
        for record in manifest["characters"]
        if (
            record.get("set_id", DEFAULT_SET_ID) == set_id
            and record.get("status") == "archived"
            and record.get("rewrite")
        )
    ]
    if not records:
        return {
            "character_count": 0,
            "characters": [],
            "template_files": [],
            "pages": [],
            "set_id": set_id,
        }

    fonts = load_render_fonts()
    generated_at = now_iso()
    page_number = next_page_number(manifest, set_id)
    generated_files: list[str] = []
    new_pages: list[dict[str, Any]] = []
    previous_states = [
        (
            record,
            {
                "page": record["page"],
                "row": record["row"],
                "col": record["col"],
                "rewrite": record["rewrite"],
                "updated_at": record["updated_at"],
                "rewrite_source": deepcopy(record.get("rewrite_source")),
            },
        )
        for record in records
    ]

    try:
        for offset in range(0, len(records), layout.CELLS_PER_PAGE):
            page_records = records[offset : offset + layout.CELLS_PER_PAGE]
            filename = template_filename(set_id, page_number)
            output_path = template_set_dir(set_id) / filename
            if output_path.exists():
                raise RuntimeError(
                    f"拒绝覆盖已有模板 {output_path}；"
                    "请检查 manifest 与 templates"
                )
            render_page(
                page_number,
                [record["char"] for record in page_records],
                generated_at,
                output_path,
                fonts,
                rewrite=True,
                set_id=set_id,
                grid_style=fontset["grid_style"],
            )
            generated_files.append(filename)
            new_pages.append(
                {
                    "page": page_number,
                    "set_id": set_id,
                    "generated_at": generated_at,
                    "template_file": filename,
                    "type": "rewrite",
                }
            )
            for index, record in enumerate(page_records):
                if not isinstance(record.get("rewrite_source"), dict):
                    record["rewrite_source"] = {
                        "page": int(record["page"]),
                        "row": int(record["row"]),
                        "col": int(record["col"]),
                        "glyph_file": record.get("glyph_file"),
                        "archived_at": record.get("updated_at"),
                    }
                row, col = divmod(index, layout.COLUMNS)
                record["page"] = page_number
                record["row"] = row
                record["col"] = col
                record["rewrite"] = False
                record["updated_at"] = generated_at
            page_number += 1

        manifest["pages"].extend(new_pages)
        write_manifest(manifest)
    except Exception:
        for filename in generated_files:
            (template_set_dir(set_id) / filename).unlink(missing_ok=True)
        for record, state in previous_states:
            record["page"] = state["page"]
            record["row"] = state["row"]
            record["col"] = state["col"]
            record["rewrite"] = state["rewrite"]
            record["updated_at"] = state["updated_at"]
            if state["rewrite_source"] is None:
                record.pop("rewrite_source", None)
            else:
                record["rewrite_source"] = state["rewrite_source"]
        raise

    return {
        "character_count": len(records),
        "characters": [record["char"] for record in records],
        "template_files": generated_files,
        "pages": [page["page"] for page in new_pages],
        "set_id": set_id,
    }


def read_input(args: argparse.Namespace) -> tuple[str, Path | None]:
    if args.text is not None:
        return args.text, None
    input_path = Path(args.file)
    try:
        return input_path.read_text(encoding="utf-8-sig"), input_path
    except OSError as exc:
        raise RuntimeError(f"无法读取文本文件 {input_path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"文本文件必须为 UTF-8 编码：{input_path}") from exc


def command_add(args: argparse.Namespace) -> int:
    text, input_path = read_input(args)
    result = add_text(text, input_path, args.set_id)
    if result["new_count"] == 0:
        print("没有新字符：未生成模板页。")
        return 0
    print(f"新增 {result['new_count']} 个字符。")
    print(
        "生成模板："
        + "、".join(
            f"templates/{name}" for name in result["template_files"]
        )
    )
    print(
        "完成手写后，请只导出透明手写图层，并保持文件名与模板一致"
        "（例如 page_001.png），放入 inbox/。"
    )
    return 0


def glyph_filename(char: str) -> str:
    return f"u{ord(char):04X}.png"


def ink_pixel_count(image: Image.Image) -> int:
    alpha_histogram = image.getchannel("A").histogram()
    return sum(alpha_histogram[layout.INK_ALPHA_THRESHOLD + 1 :])


def save_png_atomic(image: Image.Image, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.stem}.",
        suffix=".png",
        dir=output_path.parent,
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        image.save(temporary, format="PNG")
        temporary.replace(output_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def processed_destination(source: Path) -> Path:
    processed_dir = INBOX_DIR / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    destination = processed_dir / f"{timestamp}_{source.name}"
    counter = 1
    while destination.exists():
        destination = processed_dir / f"{timestamp}_{counter}_{source.name}"
        counter += 1
    return destination


def glyph_history_destination(
    filename: str, set_id: str = DEFAULT_SET_ID
) -> Path:
    history_dir = glyph_set_dir(set_id) / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().astimezone().strftime(
        "%Y%m%d_%H%M%S_%f"
    )
    destination = history_dir / f"{timestamp}_{Path(filename).name}"
    counter = 1
    while destination.exists():
        destination = (
            history_dir
            / f"{timestamp}_{counter}_{Path(filename).name}"
        )
        counter += 1
    return destination


def page_cell_label(record: dict[str, Any]) -> str:
    return (
        f"{record['char']}（第{int(record['row']) + 1}行"
        f"第{int(record['col']) + 1}列）"
    )


def ingest_pages(
    input_paths: Sequence[Path] | None = None,
    set_id: str | None = None,
) -> dict[str, Any]:
    """Ingest selected pages, or every matching inbox page when omitted."""
    layout.validate_layout()
    ensure_project_dirs()
    selected_set = (
        get_fontset(set_id)["set_id"] if set_id is not None else None
    )
    manifest = load_manifest()
    page_metadata = {
        (
            page.get("set_id", DEFAULT_SET_ID),
            int(page["page"]),
        ): page
        for page in manifest["pages"]
    }
    if input_paths is None:
        known_sets = {
            item["set_id"] for item in load_fontsets()["fontsets"]
        }
        input_files = []
        for path in sorted(INBOX_DIR.glob("*page_*.png")):
            parsed = parse_page_filename(path.name)
            if parsed is None or parsed[0] not in known_sets:
                continue
            if selected_set is None or parsed[0] == selected_set:
                input_files.append(path)
    else:
        input_files = sorted(
            (Path(path) for path in input_paths), key=lambda path: path.name
        )
    results: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for input_path in input_files:
        changed_records: list[dict[str, Any]] = []
        manifest_committed = False
        parsed = parse_page_filename(input_path.name)
        if parsed is None:
            skipped.append(
                {
                    "file": input_path.name,
                    "reason": (
                        "文件名格式必须为 page_001.png 或 "
                        "set_page_001.png"
                    ),
                }
            )
            continue

        file_set_id, page_number = parsed
        if selected_set is not None and file_set_id != selected_set:
            skipped.append(
                {
                    "file": input_path.name,
                    "reason": f"页面属于字体集 {file_set_id}，当前选择 {selected_set}",
                }
            )
            continue
        metadata = page_metadata.get((file_set_id, page_number))
        expected_name = (
            str(metadata.get("template_file"))
            if metadata is not None
            else None
        )
        compatible_names = {expected_name}
        if file_set_id == DEFAULT_SET_ID:
            compatible_names.update(
                {
                    f"page_{page_number:03d}.png",
                    f"default_page_{page_number:03d}.png",
                }
            )
        if metadata is None or input_path.name not in compatible_names:
            skipped.append(
                {
                    "file": input_path.name,
                    "reason": "文件名或页码未在 manifest 中登记",
                }
            )
            continue

        try:
            with Image.open(input_path) as opened:
                opened.load()
                if opened.size != (
                    layout.CANVAS_WIDTH,
                    layout.CANVAS_HEIGHT,
                ):
                    skipped.append(
                        {
                            "file": input_path.name,
                            "reason": (
                                f"图片尺寸为 {opened.width}×{opened.height}，"
                                f"必须为 {layout.CANVAS_WIDTH}×"
                                f"{layout.CANVAS_HEIGHT}；请按整画布导出，不要裁剪"
                            ),
                        }
                    )
                    continue

                rgba = opened.convert("RGBA")
                alpha_min, _ = rgba.getchannel("A").getextrema()
                if alpha_min == 255:
                    skipped.append(
                        {
                            "file": input_path.name,
                            "reason": (
                                "图片完全没有透明像素，疑似连背景一起导出；"
                                "请只导出透明手写图层"
                            ),
                        }
                    )
                    continue

                records = sorted(
                    (
                        record
                        for record in manifest["characters"]
                        if (
                            record.get("set_id", DEFAULT_SET_ID)
                            == file_set_id
                            and int(record["page"]) == page_number
                        )
                    ),
                    key=lambda record: (
                        int(record["row"]),
                        int(record["col"]),
                    ),
                )
                newly_archived = 0
                overwritten = 0
                empty_cells: list[str] = []
                rewrite_empty: list[str] = []
                updated_at = now_iso()
                rewrite_page = metadata.get("type") == "rewrite"

                for record in records:
                    bbox = layout.cell_bbox(
                        int(record["row"]), int(record["col"])
                    )
                    glyph = rgba.crop(bbox)
                    if ink_pixel_count(glyph) < layout.MIN_INK_PIXELS:
                        label = page_cell_label(record)
                        empty_cells.append(label)
                        if (
                            rewrite_page
                            and record.get("status") == "archived"
                        ):
                            rewrite_empty.append(label)
                        continue

                    filename = glyph_filename(record["char"])
                    previous_status = str(record["status"])
                    previous_file = record.get("glyph_file")
                    output_path = glyph_set_dir(file_set_id) / filename
                    previous_state = {
                        "status": previous_status,
                        "glyph_file": previous_file,
                        "updated_at": str(record["updated_at"]),
                        "history": deepcopy(record.get("history", [])),
                        "rewrite_source": deepcopy(
                            record.get("rewrite_source")
                        ),
                    }
                    archived_path: Path | None = None
                    history_entry: dict[str, Any] | None = None
                    if previous_status == "archived" and previous_file:
                        previous_path = (
                            glyph_set_dir(file_set_id) / str(previous_file)
                        )
                        if previous_path.is_file():
                            archived_path = glyph_history_destination(
                                str(previous_file), file_set_id
                            )
                            previous_path.replace(archived_path)
                            source = record.get("rewrite_source")
                            if not isinstance(source, dict):
                                source = {
                                    "page": int(record["page"]),
                                    "row": int(record["row"]),
                                    "col": int(record["col"]),
                                    "archived_at": record.get(
                                        "updated_at"
                                    ),
                                }
                            history_entry = {
                                "page": int(source["page"]),
                                "row": int(source["row"]),
                                "col": int(source["col"]),
                                "glyph_file": archived_path.relative_to(
                                    glyph_set_dir(file_set_id)
                                ).as_posix(),
                                "archived_at": source.get(
                                    "archived_at"
                                )
                                or record.get("updated_at"),
                            }
                    try:
                        save_png_atomic(glyph, output_path)
                    except Exception:
                        if archived_path is not None:
                            archived_path.replace(output_path)
                        raise
                    changed_records.append(
                        {
                            "record": record,
                            "previous": previous_state,
                            "output_path": output_path,
                            "archived_path": archived_path,
                        }
                    )
                    if previous_status == "archived":
                        overwritten += 1
                    else:
                        newly_archived += 1
                    record["status"] = "archived"
                    record["glyph_file"] = filename
                    if history_entry is not None:
                        record["history"].append(history_entry)
                    record.pop("rewrite_source", None)
                    record["updated_at"] = updated_at

            if changed_records:
                write_manifest(manifest)
            manifest_committed = True

            destination = processed_destination(input_path)
            input_path.replace(destination)
            results.append(
                {
                    "file": input_path.name,
                    "page": page_number,
                    "set_id": file_set_id,
                    "new": newly_archived,
                    "overwritten": overwritten,
                    "empty": empty_cells,
                    "rewrite_empty": rewrite_empty,
                    "processed_file": destination.name,
                }
            )
        except (OSError, ValueError) as exc:
            if not manifest_committed:
                for changed in reversed(changed_records):
                    record = changed["record"]
                    previous = changed["previous"]
                    output_path = changed["output_path"]
                    archived_path = changed["archived_path"]
                    output_path.unlink(missing_ok=True)
                    if archived_path is not None and archived_path.exists():
                        archived_path.replace(output_path)
                    record["status"] = previous["status"]
                    record["glyph_file"] = previous["glyph_file"]
                    record["updated_at"] = previous["updated_at"]
                    record["history"] = previous["history"]
                    if previous["rewrite_source"] is None:
                        record.pop("rewrite_source", None)
                    else:
                        record["rewrite_source"] = previous[
                            "rewrite_source"
                        ]
            if manifest_committed:
                reason = (
                    f"字形和 manifest 已更新，但页面移动失败：{exc}；"
                    "文件仍留在 inbox，可再次执行以重试"
                )
            else:
                reason = f"无法处理图片：{exc}"
            skipped.append(
                {"file": input_path.name, "reason": reason}
            )

    return {
        "processed": results,
        "skipped": skipped,
        "input_count": len(input_files),
    }


def command_ingest(args: argparse.Namespace) -> int:
    ingest_result = ingest_pages(set_id=args.set_id)
    results = ingest_result["processed"]
    skipped = ingest_result["skipped"]
    if not results and not skipped:
        print("inbox/ 中没有可处理的 page_*.png。")
        return 0

    for result in results:
        print(
            f"{result['file']}：新增归档 {result['new']} 字，"
            f"覆盖更新 {result['overwritten']} 字。"
        )
        if result["empty"]:
            print("  未写：" + "、".join(result["empty"]))
        if result["rewrite_empty"]:
            print(
                f"  {len(result['rewrite_empty'])} 个标记字未写，"
                "仍使用旧字形。"
            )
        print(f"  已移至 inbox/processed/{result['processed_file']}")
    for item in skipped:
        print(f"跳过 {item['file']}：{item['reason']}", file=sys.stderr)
    return 1 if skipped else 0


def font_output_filename(family_name: str) -> str:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", family_name).strip(
        " ."
    )
    if not safe:
        raise ValueError("family_name 无法生成有效文件名")
    return f"{safe}.ttf"


def build_project(
    set_id: str = DEFAULT_SET_ID,
) -> dict[str, Any]:
    """Build the project font and return a UI/CLI-neutral result."""
    try:
        import fontbuild
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("fontTools"):
            raise RuntimeError(
                "缺少 fontTools。请运行："
                "python -m pip install -r requirements.txt"
            ) from exc
        raise

    potrace_path = fontbuild.find_potrace()
    if potrace_path is None:
        raise RuntimeError(
            "找不到 potrace.exe。请任选一种方式安装：\n"
            "  scoop install potrace\n"
            "  choco install potrace\n"
            "或从 https://potrace.sourceforge.net/ 下载 Windows 版本并解压，"
            "然后加入 PATH；也可设置 POTRACE_PATH 环境变量，"
            "或修改 font_config.py 中的 POTRACE_PATH。"
        )

    ensure_project_dirs()
    fontset = get_fontset(set_id)
    set_id = fontset["set_id"]
    manifest = load_manifest()
    scoped_manifest = {
        **manifest,
        "pages": [
            page
            for page in manifest["pages"]
            if page.get("set_id", DEFAULT_SET_ID) == set_id
        ],
        "characters": [
            record
            for record in manifest["characters"]
            if record.get("set_id", DEFAULT_SET_ID) == set_id
        ],
    }
    result = fontbuild.build_font(
        scoped_manifest,
        glyph_set_dir(set_id),
        FONT_DIR,
        potrace_path,
        family_name=fontset["family_name"],
        output_filename=font_output_filename(fontset["family_name"]),
    )
    output_path = Path(result["output_path"])
    return {
        "output_path": str(output_path),
        "output_file": output_path.name,
        "included": result["included"],
        "included_count": len(result["included"]),
        "failures": result["failures"],
        "pending_count": result["pending_count"],
        "potrace_path": str(potrace_path),
        "set_id": set_id,
        "family_name": fontset["family_name"],
    }


def command_build(args: argparse.Namespace) -> int:
    if args.all:
        results = [
            build_project(item["set_id"])
            for item in load_fontsets()["fontsets"]
        ]
        for result in results:
            relative_output = Path(result["output_path"]).relative_to(ROOT)
            print(
                f"[{result['set_id']}] 字体已生成：{relative_output}；"
                f"收录 {result['included_count']} 字，"
                f"pending {result['pending_count']} 字，"
                f"失败 {len(result['failures'])} 字。"
            )
        return 0
    result = build_project(args.set_id)
    relative_output = Path(result["output_path"]).relative_to(ROOT)
    print(f"字体已生成：{relative_output}")
    print(
        f"收录 {result['included_count']} 个归档字符；"
        f"跳过 pending {result['pending_count']} 个；"
        f"矢量化失败 {len(result['failures'])} 个。"
    )
    for failure in result["failures"]:
        print(
            f"  跳过 {failure['char']}：{failure['reason']}",
            file=sys.stderr,
        )
    return 0


def command_ui(args: argparse.Namespace) -> int:
    try:
        from webapp import run_ui
    except ModuleNotFoundError as exc:
        if exc.name == "flask":
            raise RuntimeError(
                "缺少 Flask。请运行："
                "python -m pip install -r requirements.txt"
            ) from exc
        raise
    run_ui(open_browser=not args.no_browser)
    return 0


def create_asset_template_project() -> dict[str, Any]:
    """Generate one empty asset template and register its independent page."""
    import asset_pipeline

    ensure_project_dirs()
    return asset_pipeline.create_asset_template(
        ASSETS_REGISTRY_PATH,
        ASSETS_CSV_PATH,
        TEMPLATES_DIR,
    )


def command_asset_template(args: argparse.Namespace) -> int:
    result = create_asset_template_project()
    print(
        f"已生成素材模板：templates/{result['template_file']} "
        f"（素材第 {result['page']} 页）"
    )
    print(
        "完成绘制后，请只导出透明绘画图层，并在 Web 控制台选择对应素材页。"
    )
    return 0


def command_rewrite_page(args: argparse.Namespace) -> int:
    result = create_rewrite_pages(args.set_id)
    if result["character_count"] == 0:
        print("当前没有已标记的待重写字形，未生成模板页。")
        return 0
    print(
        f"已将 {result['character_count']} 个字符排入重写页："
        + "".join(result["characters"])
    )
    print(
        "生成模板："
        + "、".join(
            f"templates/{name}" for name in result["template_files"]
        )
    )
    print(
        "完成后只导出透明手写图层，并保持 page_00N.png 文件名不变。"
    )
    return 0


def command_placeholder(args: argparse.Namespace) -> int:
    print(f"{args.command} 命令已预留，将在后续阶段实现。", file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hf.py", description="个人手写字体流水线"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    add_parser = subparsers.add_parser("add", help="提取新字符并生成书写模板")
    input_group = add_parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("file", nargs="?", help="UTF-8 文本文件")
    input_group.add_argument("--text", help="直接提供文本")
    add_parser.add_argument(
        "--set",
        dest="set_id",
        default=DEFAULT_SET_ID,
        help="字体集 set_id（默认 default）",
    )
    add_parser.set_defaults(handler=command_add)

    ingest_parser = subparsers.add_parser(
        "ingest", help="从 inbox 裁切并归档透明手写页"
    )
    ingest_parser.add_argument(
        "--set",
        dest="set_id",
        default=DEFAULT_SET_ID,
        help="只入库指定字体集（默认 default）",
    )
    ingest_parser.set_defaults(handler=command_ingest)

    build_parser = subparsers.add_parser(
        "build", help="矢量化已归档字形并组装 TTF"
    )
    build_parser.add_argument(
        "--set",
        dest="set_id",
        default=DEFAULT_SET_ID,
        help="字体集 set_id（默认 default）",
    )
    build_parser.add_argument(
        "--all",
        action="store_true",
        help="依次构建全部字体集",
    )
    build_parser.set_defaults(handler=command_build)

    ui_parser = subparsers.add_parser(
        "ui", help="启动本地 Web 控制台"
    )
    ui_parser.add_argument(
        "--no-browser",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    ui_parser.set_defaults(handler=command_ui)

    asset_template_parser = subparsers.add_parser(
        "asset-template", help="生成一页空白手绘素材模板"
    )
    asset_template_parser.set_defaults(handler=command_asset_template)

    rewrite_page_parser = subparsers.add_parser(
        "rewrite-page", help="把已标记字形集中排入新的重写模板"
    )
    rewrite_page_parser.add_argument(
        "--set",
        dest="set_id",
        default=DEFAULT_SET_ID,
        help="字体集 set_id（默认 default）",
    )
    rewrite_page_parser.set_defaults(handler=command_rewrite_page)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
