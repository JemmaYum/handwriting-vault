"""Vectorize archived glyph PNGs and assemble a TrueType font."""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from PIL import Image
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.svgLib.path import parse_path

import font_config
import layout

PotraceRunner = Callable[[Path, Path, Path], None]


def find_potrace() -> Path | None:
    """Resolve potrace from environment, config, then PATH."""
    explicit_candidates = (
        os.environ.get("POTRACE_PATH"),
        font_config.POTRACE_PATH,
    )
    for candidate in explicit_candidates:
        if candidate:
            path = Path(candidate).expanduser()
            if path.is_file():
                return path
    for executable in ("potrace.exe", "potrace"):
        resolved = shutil.which(executable)
        if resolved:
            return Path(resolved)
    return None


def codepoint_in_ranges(
    codepoint: int,
    ranges: tuple[tuple[int, int], ...],
) -> bool:
    return any(start <= codepoint <= end for start, end in ranges)


def character_width_class(char: str) -> str:
    """Return cjk, punct, or latin for horizontal metric selection."""
    codepoint = ord(char)
    if codepoint_in_ranges(
        codepoint, font_config.CJK_IDEOGRAPH_RANGES
    ):
        return "cjk"
    if codepoint_in_ranges(
        codepoint, font_config.FULLWIDTH_PUNCTUATION_RANGES
    ):
        return "punct"
    return "latin"


def is_fixed_width_character(char: str) -> bool:
    """Compatibility helper: classify CJK/fullwidth characters."""
    return character_width_class(char) != "latin"


def map_cell_point(x: float, y: float) -> tuple[float, float]:
    """Map a 600x600 PNG point to the required font coordinate system."""
    font_x = x * font_config.UNITS_PER_EM / layout.CELL_WIDTH
    font_y = (
        font_config.ASCENDER
        - y * font_config.UNITS_PER_EM / layout.CELL_HEIGHT
    )
    return font_x, font_y


def glyph_name_for_character(char: str) -> str:
    codepoint = ord(char)
    if codepoint <= 0xFFFF:
        return f"uni{codepoint:04X}"
    return f"u{codepoint:X}"


def alpha_to_pbm(glyph_path: Path, pbm_path: Path) -> bool:
    """Write a black-ink PBM and return whether it contains any ink."""
    with Image.open(glyph_path) as image:
        image.load()
        if image.size != (layout.CELL_WIDTH, layout.CELL_HEIGHT):
            raise ValueError(
                f"字形尺寸为 {image.width}×{image.height}，"
                f"必须为 {layout.CELL_WIDTH}×{layout.CELL_HEIGHT}"
            )
        alpha = image.convert("RGBA").getchannel("A")
        ink = alpha.point(
            lambda value: (
                255 if value >= font_config.TRACE_ALPHA_THRESHOLD else 0
            ),
            mode="L",
        )
        if ink.getbbox() is None:
            return False
        # PBM uses black (0) as the foreground expected by potrace.
        bitmap = ink.point(
            lambda value: 0 if value else 255, mode="L"
        ).convert("1", dither=Image.Dither.NONE)
        bitmap.save(pbm_path, format="PPM")
    return True


def run_potrace(potrace_path: Path, pbm_path: Path, svg_path: Path) -> None:
    command = [
        str(potrace_path),
        "--svg",
        "--flat",
        "--turdsize",
        str(font_config.POTRACE_TURDSIZE),
        "--unit",
        "100",
        "--width",
        f"{layout.CELL_WIDTH}pt",
        "--height",
        f"{layout.CELL_HEIGHT}pt",
        "--output",
        str(svg_path),
        str(pbm_path),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=font_config.POTRACE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"potrace 超过 {font_config.POTRACE_TIMEOUT_SECONDS} 秒未完成"
        ) from exc
    if completed.returncode != 0:
        details = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(
            f"potrace 退出码 {completed.returncode}"
            + (f"：{details}" if details else "")
        )
    if not svg_path.is_file():
        raise RuntimeError("potrace 未生成 SVG 文件")


def trace_glyph_to_svg(
    glyph_path: Path,
    potrace_path: Path,
    runner: PotraceRunner = run_potrace,
) -> str | None:
    with tempfile.TemporaryDirectory(prefix="hf_trace_") as temporary:
        temporary_dir = Path(temporary)
        pbm_path = temporary_dir / "glyph.pbm"
        svg_path = temporary_dir / "glyph.svg"
        if not alpha_to_pbm(glyph_path, pbm_path):
            return None
        runner(potrace_path, pbm_path, svg_path)
        try:
            return svg_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"无法读取 potrace SVG：{exc}") from exc


def svg_view_box(svg_text: str) -> tuple[float, float, float, float]:
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise ValueError(f"SVG XML 无效：{exc}") from exc
    value = root.get("viewBox")
    if not value:
        raise ValueError("SVG 缺少 viewBox")
    parts = [
        float(part)
        for part in re.split(r"[\s,]+", value.strip())
        if part
    ]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise ValueError(f"SVG viewBox 无效：{value}")
    return parts[0], parts[1], parts[2], parts[3]


def compose_transform(
    outer: tuple[float, float, float, float, float, float],
    inner: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    """Return a transform that applies inner first, then outer."""
    a1, b1, c1, d1, e1, f1 = outer
    a2, b2, c2, d2, e2, f2 = inner
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def parse_svg_transform(
    value: str | None,
) -> tuple[float, float, float, float, float, float]:
    identity = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not value:
        return identity
    result = identity
    position = 0
    pattern = re.compile(r"(matrix|translate|scale)\s*\(([^)]*)\)")
    for match in pattern.finditer(value):
        if value[position : match.start()].strip(" ,\t\r\n"):
            raise ValueError(f"不支持的 SVG transform：{value}")
        name = match.group(1)
        numbers = [
            float(part)
            for part in re.split(r"[\s,]+", match.group(2).strip())
            if part
        ]
        if name == "matrix" and len(numbers) == 6:
            operation = tuple(numbers)
        elif name == "translate" and len(numbers) in {1, 2}:
            operation = (
                1.0,
                0.0,
                0.0,
                1.0,
                numbers[0],
                numbers[1] if len(numbers) == 2 else 0.0,
            )
        elif name == "scale" and len(numbers) in {1, 2}:
            operation = (
                numbers[0],
                0.0,
                0.0,
                numbers[1] if len(numbers) == 2 else numbers[0],
                0.0,
                0.0,
            )
        else:
            raise ValueError(f"SVG transform 参数无效：{match.group(0)}")
        result = compose_transform(result, operation)
        position = match.end()
    if value[position:].strip(" ,\t\r\n"):
        raise ValueError(f"不支持的 SVG transform：{value}")
    return result


def svg_to_recording(svg_text: str) -> RecordingPen | None:
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise ValueError(f"SVG XML 无效：{exc}") from exc
    min_x, min_y, width, height = svg_view_box(svg_text)
    scale_x = font_config.UNITS_PER_EM / width
    scale_y = font_config.UNITS_PER_EM / height
    # SVG y grows downward. Font y grows upward, with the image top at 880.
    transform = (
        scale_x,
        0,
        0,
        -scale_y,
        -min_x * scale_x,
        font_config.ASCENDER + min_y * scale_y,
    )
    recording = RecordingPen()

    def walk(
        element: ET.Element,
        parent_transform: tuple[float, float, float, float, float, float],
    ) -> None:
        local_transform = parse_svg_transform(element.get("transform"))
        accumulated = compose_transform(parent_transform, local_transform)
        tag = element.tag.rsplit("}", 1)[-1]
        path_data = element.get("d", "").strip()
        if tag == "path" and path_data:
            combined = compose_transform(transform, accumulated)
            parse_path(path_data, TransformPen(recording, combined))
        for child in element:
            walk(child, accumulated)

    walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0))
    if not recording.value:
        return None
    return recording


def recording_bounds(recording: RecordingPen) -> tuple[float, float, float, float]:
    bounds_pen = BoundsPen(None)
    recording.replay(bounds_pen)
    if bounds_pen.bounds is None:
        raise ValueError("SVG 路径没有可用边界")
    return bounds_pen.bounds


def recording_to_glyph(
    recording: RecordingPen, horizontal_shift: float = 0
) -> Any:
    glyph_pen = TTGlyphPen(None)
    quadratic_pen = Cu2QuPen(
        glyph_pen,
        max_err=font_config.CU2QU_MAX_ERROR,
        reverse_direction=False,
        all_quadratic=True,
    )
    destination = (
        TransformPen(
            quadratic_pen,
            (1, 0, 0, 1, horizontal_shift, 0),
        )
        if horizontal_shift
        else quadratic_pen
    )
    recording.replay(destination)
    return glyph_pen.glyph()


def outline_and_metrics(
    char: str, svg_text: str
) -> tuple[Any, tuple[int, int]]:
    recording = svg_to_recording(svg_text)
    if recording is None:
        raise ValueError("potrace 结果为空路径")
    x_min, _, x_max, _ = recording_bounds(recording)

    width_class = character_width_class(char)
    if width_class in {"cjk", "punct"}:
        mode = font_config.CJK_ADVANCE_MODE
        if mode == "fixed":
            glyph = recording_to_glyph(recording)
            advance = font_config.UNITS_PER_EM
            left_side_bearing = math.floor(x_min)
        elif mode == "proportional":
            side_bearing = (
                font_config.CJK_SIDE_BEARING
                if width_class == "cjk"
                else font_config.PUNCT_SIDE_BEARING
            )
            horizontal_shift = side_bearing - x_min
            glyph = recording_to_glyph(recording, horizontal_shift)
            ink_width = x_max - x_min
            advance = max(
                math.ceil(ink_width) + 2 * side_bearing,
                font_config.CJK_MIN_ADVANCE,
            )
            left_side_bearing = side_bearing
        else:
            raise ValueError(
                "CJK_ADVANCE_MODE 必须是 'fixed' 或 'proportional'"
            )
    else:
        horizontal_shift = font_config.SIDE_BEARING - x_min
        glyph = recording_to_glyph(recording, horizontal_shift)
        ink_width = x_max - x_min
        advance = (
            math.ceil(ink_width)
            + 2 * font_config.SIDE_BEARING
        )
        left_side_bearing = font_config.SIDE_BEARING
    return glyph, (int(advance), int(left_side_bearing))


def empty_glyph() -> Any:
    return TTGlyphPen(None).glyph()


def notdef_glyph() -> Any:
    pen = TTGlyphPen(None)
    # Clockwise outer contour.
    pen.moveTo((100, -20))
    pen.lineTo((100, 780))
    pen.lineTo((900, 780))
    pen.lineTo((900, -20))
    pen.closePath()
    # Counter-clockwise inner contour creates the box opening.
    pen.moveTo((200, 80))
    pen.lineTo((800, 80))
    pen.lineTo((800, 680))
    pen.lineTo((200, 680))
    pen.closePath()
    return pen.glyph()


def postscript_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9-]", "", value.replace(" ", "-"))
    return cleaned or "Handwriting"


def assemble_ttf(
    glyphs: dict[str, Any],
    metrics: dict[str, tuple[int, int]],
    cmap: dict[int, str],
    output_path: Path,
    family_name: str | None = None,
) -> None:
    glyph_order = list(glyphs)
    builder = FontBuilder(font_config.UNITS_PER_EM, isTTF=True)
    builder.setupGlyphOrder(glyph_order)
    builder.setupCharacterMap(cmap)
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics(metrics)
    builder.setupHorizontalHeader(
        ascent=font_config.ASCENDER,
        descent=font_config.DESCENDER,
        lineGap=0,
    )
    family = family_name or font_config.FAMILY_NAME
    style = font_config.STYLE_NAME
    full_name = f"{family} {style}"
    builder.setupNameTable(
        {
            "familyName": family,
            "styleName": style,
            "uniqueFontIdentifier": (
                f"{family} {style} {font_config.VERSION}"
            ),
            "fullName": full_name,
            "psName": postscript_name(full_name),
            "version": f"Version {font_config.VERSION}",
        }
    )
    builder.setupOS2(
        sTypoAscender=font_config.ASCENDER,
        sTypoDescender=font_config.DESCENDER,
        sTypoLineGap=0,
        usWinAscent=font_config.ASCENDER,
        usWinDescent=abs(font_config.DESCENDER),
        usWeightClass=400,
        usWidthClass=5,
        fsSelection=0x40,
    )
    builder.setupPost(keepGlyphNames=True)
    builder.setupMaxp()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.stem}.",
        suffix=".ttf",
        dir=output_path.parent,
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        builder.save(temporary)
        temporary.replace(output_path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def build_font(
    manifest: dict[str, Any],
    glyphs_dir: Path,
    font_dir: Path,
    potrace_path: Path,
    runner: PotraceRunner = run_potrace,
    family_name: str | None = None,
    output_filename: str | None = None,
) -> dict[str, Any]:
    glyphs = {".notdef": notdef_glyph(), "space": empty_glyph()}
    metrics = {
        ".notdef": (font_config.UNITS_PER_EM, 100),
        "space": (font_config.SPACE_ADVANCE_WIDTH, 0),
    }
    cmap = {0x20: "space"}
    included: list[str] = []
    failures: list[dict[str, str]] = []
    pending_count = 0

    for record in manifest["characters"]:
        if record.get("status") != "archived":
            pending_count += 1
            continue
        char = str(record["char"])
        glyph_file = record.get("glyph_file")
        if not glyph_file:
            failures.append(
                {"char": char, "reason": "manifest 缺少 glyph_file"}
            )
            continue
        glyph_path = glyphs_dir / str(glyph_file)
        if not glyph_path.is_file():
            failures.append(
                {"char": char, "reason": f"找不到 {glyph_path.name}"}
            )
            continue
        try:
            svg_text = trace_glyph_to_svg(
                glyph_path, potrace_path, runner=runner
            )
            if svg_text is None:
                raise ValueError("二值化后没有墨迹")
            glyph, metric = outline_and_metrics(char, svg_text)
        except (OSError, RuntimeError, ValueError) as exc:
            failures.append({"char": char, "reason": str(exc)})
            continue

        glyph_name = glyph_name_for_character(char)
        glyphs[glyph_name] = glyph
        metrics[glyph_name] = metric
        cmap[ord(char)] = glyph_name
        included.append(char)

    output_path = font_dir / (
        output_filename or font_config.OUTPUT_FILENAME
    )
    assemble_ttf(
        glyphs,
        metrics,
        cmap,
        output_path,
        family_name=family_name,
    )
    return {
        "output_path": output_path,
        "included": included,
        "failures": failures,
        "pending_count": pending_count,
    }
