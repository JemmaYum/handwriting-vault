"""Template, slicing, registration, and catalog operations for assets."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

import asset_config
import layout

REGISTRY_VERSION = 1
ASSET_CSV_FIELDS = [
    "id",
    "name",
    "tags",
    "notes",
    "source_page",
    "row",
    "col",
    "file",
    "created_at",
    "updated_at",
]


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def empty_registry() -> dict[str, Any]:
    return {
        "version": REGISTRY_VERSION,
        "next_id": 1,
        "pages": [],
        "assets": [],
    }


def load_registry(path: Path) -> dict[str, Any]:
    if not path.exists():
        return empty_registry()
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"无法读取 {path.name}：{exc}") from exc
    if registry.get("version") != REGISTRY_VERSION:
        raise RuntimeError(
            f"不支持的 assets.json 版本：{registry.get('version')!r}"
        )
    if not isinstance(registry.get("pages"), list) or not isinstance(
        registry.get("assets"), list
    ):
        raise RuntimeError("assets.json 缺少 pages 或 assets 列表")
    if not isinstance(registry.get("next_id"), int):
        raise RuntimeError("assets.json 缺少有效的 next_id")
    return registry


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


def write_registry(
    registry: dict[str, Any], json_path: Path, csv_path: Path
) -> None:
    atomic_write_text(
        json_path,
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n",
    )
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{csv_path.name}.", suffix=".tmp", dir=csv_path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=ASSET_CSV_FIELDS)
            writer.writeheader()
            for asset in registry["assets"]:
                row = {
                    field: asset.get(field) for field in ASSET_CSV_FIELDS
                }
                row["tags"] = ";".join(asset.get("tags", []))
                writer.writerow(row)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(csv_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def save_png_atomic(image: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.stem}.", suffix=".png", dir=path.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        image.save(temporary, format="PNG")
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def load_header_font() -> ImageFont.FreeTypeFont:
    path = layout.render_font_path()
    if path is None:
        raise RuntimeError(
            "找不到素材模板页眉字体。请设置 HF_FONT_PATH，或安装微软雅黑、"
            "黑体、宋体中的任一种。"
        )
    try:
        return ImageFont.truetype(str(path), layout.HEADER_FONT_SIZE)
    except OSError as exc:
        raise RuntimeError(f"无法加载素材模板字体 {path}：{exc}") from exc


def create_asset_template(
    registry_path: Path,
    registry_csv_path: Path,
    templates_dir: Path,
) -> dict[str, Any]:
    layout.validate_layout()
    registry = load_registry(registry_path)
    page_number = max(
        (int(page["page"]) for page in registry["pages"]), default=0
    ) + 1
    generated_at = now_iso()
    filename = f"asset_page_{page_number:03d}.png"
    output_path = templates_dir / filename
    if output_path.exists():
        raise RuntimeError(
            f"拒绝覆盖已有素材模板 {output_path}；请检查 assets.json"
        )

    image = Image.new(
        "RGB",
        (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
        layout.BACKGROUND_COLOR,
    )
    draw = ImageDraw.Draw(image)
    draw.text(
        (layout.ASSET_LEFT_MARGIN, 70),
        f"ASSET PAGE {page_number:03d}    {generated_at[:10]}",
        font=load_header_font(),
        fill=layout.TEXT_COLOR,
    )
    for row in range(layout.ASSET_ROWS):
        for col in range(layout.ASSET_COLUMNS):
            left, top, right, bottom = layout.asset_cell_bbox(row, col)
            draw.rectangle(
                (left, top, right - 1, bottom - 1),
                outline=layout.ASSET_GRID_COLOR,
                width=layout.ASSET_GRID_LINE_WIDTH,
            )
    save_png_atomic(image, output_path)
    page = {
        "page": page_number,
        "generated_at": generated_at,
        "template_file": filename,
        "ingest_count": 0,
        "last_ingested_at": None,
    }
    registry["pages"].append(page)
    try:
        write_registry(registry, registry_path, registry_csv_path)
    except Exception:
        output_path.unlink(missing_ok=True)
        raise
    return {
        "page": page_number,
        "template_file": filename,
        "generated_at": generated_at,
    }


def ink_pixel_count(image: Image.Image) -> int:
    alpha = image.convert("RGBA").getchannel("A")
    histogram = alpha.histogram()
    return sum(histogram[layout.INK_ALPHA_THRESHOLD + 1 :])


def trim_transparent(
    image: Image.Image,
    padding: int = asset_config.TRIM_PADDING,
    alpha_threshold: int = layout.INK_ALPHA_THRESHOLD,
) -> Image.Image | None:
    """Trim transparent edges with padding clamped to image boundaries."""
    if padding < 0:
        raise ValueError("TRIM_PADDING 不能小于 0")
    rgba = image.convert("RGBA")
    alpha = rgba.getchannel("A")
    mask = alpha.point(
        lambda value: 255 if value > alpha_threshold else 0,
        mode="L",
    )
    bbox = mask.getbbox()
    if bbox is None:
        return None
    left, top, right, bottom = bbox
    expanded = (
        max(0, left - padding),
        max(0, top - padding),
        min(rgba.width, right + padding),
        min(rgba.height, bottom + padding),
    )
    return rgba.crop(expanded)


def validate_asset_page(image: Image.Image) -> Image.Image:
    image.load()
    if image.size != (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT):
        raise ValueError(
            f"图片尺寸为 {image.width}×{image.height}，"
            f"必须为 {layout.CANVAS_WIDTH}×{layout.CANVAS_HEIGHT}；"
            "请按整画布导出，不要裁剪"
        )
    rgba = image.convert("RGBA")
    alpha_min, _ = rgba.getchannel("A").getextrema()
    if alpha_min == 255:
        raise ValueError(
            "图片完全没有透明像素，疑似连背景一起导出；"
            "请只导出透明绘画图层"
        )
    return rgba


def staging_path(staging_root: Path, token: str) -> Path:
    if re.fullmatch(r"[0-9a-f]{32}", token) is None:
        raise ValueError("无效的素材暂存 token")
    return staging_root / token


def stage_asset_page(
    uploaded_path: Path,
    original_name: str,
    page_number: int,
    registry_path: Path,
    staging_root: Path,
) -> dict[str, Any]:
    registry = load_registry(registry_path)
    page = next(
        (
            item
            for item in registry["pages"]
            if int(item["page"]) == int(page_number)
        ),
        None,
    )
    if page is None:
        raise ValueError(f"素材页 {page_number} 未在 assets.json 登记")

    token = uuid.uuid4().hex
    stage_dir = staging_path(staging_root, token)
    stage_dir.mkdir(parents=True, exist_ok=False)
    cells: list[dict[str, Any]] = []
    try:
        with Image.open(uploaded_path) as opened:
            rgba = validate_asset_page(opened)
            for row in range(layout.ASSET_ROWS):
                for col in range(layout.ASSET_COLUMNS):
                    cell = rgba.crop(layout.asset_cell_bbox(row, col))
                    if ink_pixel_count(cell) < layout.MIN_INK_PIXELS:
                        continue
                    trimmed = trim_transparent(cell)
                    if trimmed is None:
                        continue
                    filename = f"cell_r{row}_c{col}.png"
                    save_png_atomic(trimmed, stage_dir / filename)
                    cells.append(
                        {
                            "row": row,
                            "col": col,
                            "file": filename,
                            "width": trimmed.width,
                            "height": trimmed.height,
                        }
                    )
        original_file = stage_dir / "original.png"
        uploaded_path.replace(original_file)
        duplicate = int(page.get("ingest_count", 0)) > 0 or any(
            int(asset.get("source_page", -1)) == int(page_number)
            for asset in registry["assets"]
        )
        metadata = {
            "token": token,
            "page": int(page_number),
            "template_file": page["template_file"],
            "original_name": original_name,
            "created_at": now_iso(),
            "cells": cells,
            "duplicate_warning": duplicate,
        }
        atomic_write_text(
            stage_dir / "meta.json",
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        )
        return metadata
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise


def load_stage(staging_root: Path, token: str) -> dict[str, Any]:
    stage_dir = staging_path(staging_root, token)
    try:
        return json.loads(
            (stage_dir / "meta.json").read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"素材暂存记录不存在或损坏：{exc}") from exc


def normalize_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        candidates = re.split(r"[,，]", value)
    elif isinstance(value, list):
        candidates = [str(item) for item in value]
    else:
        candidates = []
    result: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        tag = candidate.strip()
        if tag and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def processed_asset_destination(
    processed_dir: Path, page_number: int
) -> Path:
    processed_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    base = f"{timestamp}_asset_page_{page_number:03d}.png"
    destination = processed_dir / base
    counter = 1
    while destination.exists():
        destination = processed_dir / f"{timestamp}_{counter}_{base}"
        counter += 1
    return destination


def register_staged_assets(
    token: str,
    items: list[dict[str, Any]],
    registry_path: Path,
    registry_csv_path: Path,
    assets_dir: Path,
    staging_root: Path,
    processed_dir: Path,
) -> dict[str, Any]:
    stage = load_stage(staging_root, token)
    stage_dir = staging_path(staging_root, token)
    available = {
        (int(cell["row"]), int(cell["col"])): cell
        for cell in stage["cells"]
    }
    submitted = {
        (int(item["row"]), int(item["col"])): item for item in items
    }
    prepared: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for key, cell in available.items():
        item = submitted.get(key, {"skip": True})
        if item.get("skip"):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            raise ValueError(
                f"第 {key[0] + 1} 行 {key[1] + 1} 列的素材名称不能为空"
            )
        prepared.append(
            (
                cell,
                {
                    "name": name,
                    "tags": normalize_tags(item.get("tags", [])),
                    "notes": str(item.get("notes", "")).strip(),
                },
            )
        )

    registry = load_registry(registry_path)
    page = next(
        (
            item
            for item in registry["pages"]
            if int(item["page"]) == int(stage["page"])
        ),
        None,
    )
    if page is None:
        raise ValueError(f"素材页 {stage['page']} 未在 assets.json 登记")
    created_at = now_iso()
    created_assets: list[dict[str, Any]] = []
    created_files: list[Path] = []
    processed = processed_asset_destination(
        processed_dir, int(stage["page"])
    )
    original_page = stage_dir / "original.png"
    assets_dir.mkdir(parents=True, exist_ok=True)
    try:
        for cell, values in prepared:
            number = int(registry["next_id"])
            asset_id = f"a{number:04d}"
            registry["next_id"] = number + 1
            filename = f"{asset_id}.png"
            destination = assets_dir / filename
            if destination.exists():
                raise RuntimeError(f"素材文件已存在：{destination}")
            shutil.copyfile(stage_dir / cell["file"], destination)
            created_files.append(destination)
            asset = {
                "id": asset_id,
                "name": values["name"],
                "tags": values["tags"],
                "notes": values["notes"],
                "source_page": int(stage["page"]),
                "row": int(cell["row"]),
                "col": int(cell["col"]),
                "file": filename,
                "created_at": created_at,
                "updated_at": created_at,
            }
            registry["assets"].append(asset)
            created_assets.append(asset)
        page["ingest_count"] = int(page.get("ingest_count", 0)) + 1
        page["last_ingested_at"] = created_at
        original_page.replace(processed)
        write_registry(registry, registry_path, registry_csv_path)
    except Exception:
        if processed.exists():
            processed.replace(original_page)
        for path in created_files:
            path.unlink(missing_ok=True)
        raise

    shutil.rmtree(stage_dir, ignore_errors=True)
    return {
        "page": int(stage["page"]),
        "registered": created_assets,
        "registered_count": len(created_assets),
        "skipped_count": len(available) - len(created_assets),
        "processed_file": processed.name,
    }


def update_asset(
    asset_id: str,
    values: dict[str, Any],
    registry_path: Path,
    registry_csv_path: Path,
) -> dict[str, Any]:
    registry = load_registry(registry_path)
    asset = next(
        (item for item in registry["assets"] if item["id"] == asset_id),
        None,
    )
    if asset is None:
        raise ValueError(f"找不到素材 {asset_id}")
    name = str(values.get("name", "")).strip()
    if not name:
        raise ValueError("素材名称不能为空")
    asset["name"] = name
    asset["tags"] = normalize_tags(values.get("tags", []))
    asset["notes"] = str(values.get("notes", "")).strip()
    asset["updated_at"] = now_iso()
    write_registry(registry, registry_path, registry_csv_path)
    return asset


def delete_asset(
    asset_id: str,
    registry_path: Path,
    registry_csv_path: Path,
    assets_dir: Path,
) -> dict[str, Any]:
    registry = load_registry(registry_path)
    index = next(
        (
            index
            for index, item in enumerate(registry["assets"])
            if item["id"] == asset_id
        ),
        None,
    )
    if index is None:
        raise ValueError(f"找不到素材 {asset_id}")
    asset = registry["assets"][index]
    asset_path = assets_dir / str(asset["file"])
    temporary = assets_dir / f".delete_{asset['file']}"
    if asset_path.exists():
        asset_path.replace(temporary)
    del registry["assets"][index]
    try:
        write_registry(registry, registry_path, registry_csv_path)
    except Exception:
        if temporary.exists():
            temporary.replace(asset_path)
        raise
    temporary.unlink(missing_ok=True)
    return asset
