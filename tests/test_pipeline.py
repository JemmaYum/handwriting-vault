from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
from fontTools.ttLib import TTFont

import hf
import font_config
import fontbuild
import layout


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parent
        )
        root = Path(self.temporary.name)
        self.original_paths = {
            name: getattr(hf, name)
            for name in (
                "ROOT",
                "TEMPLATES_DIR",
                "INBOX_DIR",
                "GLYPHS_DIR",
                "FONT_DIR",
                "SOURCES_DIR",
                "ASSETS_DIR",
                "ASSETS_REGISTRY_PATH",
                "ASSETS_CSV_PATH",
                "ASSET_STAGING_DIR",
                "MANIFEST_PATH",
                "MANIFEST_CSV_PATH",
            )
        }
        hf.ROOT = root
        hf.TEMPLATES_DIR = root / "templates"
        hf.INBOX_DIR = root / "inbox"
        hf.GLYPHS_DIR = root / "glyphs"
        hf.FONT_DIR = root / "font"
        hf.SOURCES_DIR = root / "sources"
        hf.ASSETS_DIR = root / "assets"
        hf.ASSETS_REGISTRY_PATH = root / "assets.json"
        hf.ASSETS_CSV_PATH = root / "assets.csv"
        hf.ASSET_STAGING_DIR = root / "inbox" / "asset_staging"
        hf.MANIFEST_PATH = root / "manifest.json"
        hf.MANIFEST_CSV_PATH = root / "manifest.csv"

    def tearDown(self) -> None:
        for name, value in self.original_paths.items():
            setattr(hf, name, value)
        self.temporary.cleanup()

    @staticmethod
    def uncompiled_glyph_bounds(glyph) -> tuple[int, int, int, int]:
        xs = [point[0] for point in glyph.coordinates]
        ys = [point[1] for point in glyph.coordinates]
        return min(xs), min(ys), max(xs), max(ys)

    def test_geometry_is_exact(self) -> None:
        layout.validate_layout()
        self.assertEqual(layout.cell_bbox(0, 0), (180, 280, 780, 880))
        self.assertEqual(
            layout.cell_bbox(5, 4), (2820, 4030, 3420, 4630)
        )
        with self.assertRaises(ValueError):
            layout.cell_bbox(6, 0)

    def test_character_filter_preserves_order_and_width(self) -> None:
        self.assertEqual(
            hf.extract_characters("AＡ A\t1，中。😀 2️⃣\n"),
            ["A", "Ａ", "1", "，", "中", "。", "2"],
        )

    def test_font_detection_prefers_environment(self) -> None:
        font_path = Path(__file__).resolve()
        with patch.dict(
            os.environ, {"HF_FONT_PATH": str(font_path)}, clear=False
        ):
            self.assertEqual(layout.render_font_path(), font_path)

    @unittest.skipUnless(
        Path("C:/Windows/Fonts/msyh.ttc").is_file(),
        "requires a Chinese test font",
    )
    def test_add_paginates_and_is_idempotent(self) -> None:
        text = "".join(chr(0x4E00 + index) for index in range(31))
        result = hf.add_text(text, None)
        self.assertEqual(result["new_count"], 31)
        self.assertEqual(
            result["template_files"],
            ["page_001.png", "page_002.png"],
        )

        manifest = json.loads(hf.MANIFEST_PATH.read_text(encoding="utf-8"))
        self.assertEqual(len(manifest["characters"]), 31)
        self.assertEqual(len(manifest["pages"]), 2)
        self.assertEqual(
            (
                manifest["characters"][30]["page"],
                manifest["characters"][30]["row"],
                manifest["characters"][30]["col"],
            ),
            (2, 0, 0),
        )

        with Image.open(
            hf.template_set_dir("default") / "page_001.png"
        ) as image:
            self.assertEqual(image.size, (3600, 4800))
            self.assertEqual(image.getpixel((180, 280)), (200, 200, 200))

        result_again = hf.add_text(text, None)
        self.assertEqual(result_again["new_count"], 0)
        self.assertEqual(result_again["template_files"], [])
        self.assertEqual(
            sorted(
                path.name
                for path in hf.template_set_dir("default").glob("*.png")
            ),
            result["template_files"],
        )

    def write_ingest_manifest(self) -> None:
        hf.ensure_project_dirs()
        timestamp = hf.now_iso()
        manifest = {
            "version": 1,
            "pages": [
                {
                    "page": 1,
                    "generated_at": timestamp,
                    "template_file": "page_001.png",
                }
            ],
            "characters": [
                {
                    "char": "中",
                    "codepoint": "U+4E2D",
                    "status": "pending",
                    "page": 1,
                    "row": 0,
                    "col": 0,
                    "sources": ["test.txt"],
                    "glyph_file": None,
                    "added_at": timestamp,
                    "updated_at": timestamp,
                },
                {
                    "char": "A",
                    "codepoint": "U+0041",
                    "status": "pending",
                    "page": 1,
                    "row": 0,
                    "col": 1,
                    "sources": ["test.txt"],
                    "glyph_file": None,
                    "added_at": timestamp,
                    "updated_at": timestamp,
                },
            ],
        }
        hf.write_manifest(manifest)

    def transparent_handwriting_page(
        self, color: tuple[int, int, int, int]
    ) -> Image.Image:
        image = Image.new(
            "RGBA",
            (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
            (0, 0, 0, 0),
        )
        draw = ImageDraw.Draw(image)
        left, top, _, _ = layout.cell_bbox(0, 0)
        draw.rectangle(
            (left + 20, top + 30, left + 69, top + 79),
            fill=color,
        )
        return image

    def test_ingest_archives_empty_detection_and_repeat_overwrite(self) -> None:
        self.write_ingest_manifest()
        input_path = hf.INBOX_DIR / "page_001.png"
        with self.transparent_handwriting_page((0, 0, 0, 255)) as image:
            image.save(input_path)

        ingest_result = hf.ingest_pages()
        results = ingest_result["processed"]
        self.assertEqual(ingest_result["skipped"], [])
        self.assertEqual((results[0]["new"], results[0]["overwritten"]), (1, 0))
        self.assertEqual(len(results[0]["empty"]), 1)
        manifest = hf.load_manifest()
        self.assertEqual(manifest["characters"][0]["status"], "archived")
        self.assertEqual(
            manifest["characters"][0]["glyph_file"], "u4E2D.png"
        )
        self.assertEqual(manifest["characters"][1]["status"], "pending")
        with Image.open(
            hf.glyph_set_dir("default") / "u4E2D.png"
        ) as glyph:
            self.assertEqual(glyph.size, (600, 600))
            self.assertEqual(glyph.getpixel((20, 30)), (0, 0, 0, 255))
            self.assertEqual(glyph.getpixel((0, 0)), (0, 0, 0, 0))
        self.assertFalse(input_path.exists())
        self.assertEqual(
            len(list((hf.INBOX_DIR / "processed").glob("*page_001.png"))), 1
        )

        with self.transparent_handwriting_page((255, 0, 0, 200)) as image:
            image.save(input_path)
        ingest_result = hf.ingest_pages()
        results = ingest_result["processed"]
        self.assertEqual(ingest_result["skipped"], [])
        self.assertEqual((results[0]["new"], results[0]["overwritten"]), (0, 1))
        with Image.open(
            hf.glyph_set_dir("default") / "u4E2D.png"
        ) as glyph:
            self.assertEqual(glyph.getpixel((20, 30)), (255, 0, 0, 200))

    def test_ingest_rejects_wrong_dimensions(self) -> None:
        self.write_ingest_manifest()
        input_path = hf.INBOX_DIR / "page_001.png"
        Image.new("RGBA", (100, 100), (0, 0, 0, 0)).save(input_path)
        result = hf.ingest_pages()
        self.assertEqual(result["processed"], [])
        self.assertIn(
            "必须为 3600×4800", result["skipped"][0]["reason"]
        )
        self.assertTrue(input_path.exists())
        self.assertFalse(
            (hf.glyph_set_dir("default") / "u4E2D.png").exists()
        )

    def test_ingest_rejects_page_without_transparency(self) -> None:
        self.write_ingest_manifest()
        input_path = hf.INBOX_DIR / "page_001.png"
        Image.new(
            "RGB",
            (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
            "white",
        ).save(input_path)
        result = hf.ingest_pages()
        self.assertEqual(result["processed"], [])
        self.assertIn(
            "完全没有透明像素", result["skipped"][0]["reason"]
        )
        self.assertTrue(input_path.exists())
        self.assertFalse(
            (hf.glyph_set_dir("default") / "u4E2D.png").exists()
        )

    def write_archived_rewrite_manifest(self) -> str:
        hf.ensure_project_dirs()
        timestamp = hf.now_iso()
        glyph = Image.new(
            "RGBA",
            (layout.CELL_WIDTH, layout.CELL_HEIGHT),
            (0, 0, 0, 0),
        )
        ImageDraw.Draw(glyph).rectangle(
            (30, 40, 90, 100), fill=(0, 0, 0, 255)
        )
        glyph.save(hf.GLYPHS_DIR / "u4E2D.png")
        glyph.close()
        hf.write_manifest(
            {
                "version": 1,
                "pages": [
                    {
                        "page": 1,
                        "generated_at": timestamp,
                        "template_file": "page_001.png",
                    }
                ],
                "characters": [
                    {
                        "char": "中",
                        "codepoint": "U+4E2D",
                        "status": "archived",
                        "page": 1,
                        "row": 2,
                        "col": 3,
                        "sources": ["test.txt"],
                        "glyph_file": "u4E2D.png",
                        "added_at": timestamp,
                        "updated_at": timestamp,
                    }
                ],
            }
        )
        return timestamp

    def test_old_manifest_gets_rewrite_defaults_on_load_and_save(
        self,
    ) -> None:
        hf.ensure_project_dirs()
        timestamp = hf.now_iso()
        old_manifest = {
            "version": 1,
            "pages": [],
            "characters": [
                {
                    "char": "中",
                    "codepoint": "U+4E2D",
                    "status": "pending",
                    "page": 1,
                    "row": 0,
                    "col": 0,
                    "sources": [],
                    "glyph_file": None,
                    "added_at": timestamp,
                    "updated_at": timestamp,
                }
            ],
        }
        hf.MANIFEST_PATH.write_text(
            json.dumps(old_manifest, ensure_ascii=False),
            encoding="utf-8",
        )

        loaded = hf.load_manifest()
        self.assertFalse(loaded["characters"][0]["rewrite"])
        self.assertEqual(loaded["characters"][0]["history"], [])
        hf.write_manifest(loaded)
        saved = json.loads(
            hf.MANIFEST_PATH.read_text(encoding="utf-8")
        )
        self.assertIn("rewrite", saved["characters"][0])
        self.assertIn("history", saved["characters"][0])

    @unittest.skipUnless(
        Path("C:/Windows/Fonts/msyh.ttc").is_file(),
        "requires a Chinese test font",
    )
    def test_rewrite_page_updates_position_but_keeps_old_glyph(
        self,
    ) -> None:
        self.write_archived_rewrite_manifest()
        marked = hf.set_rewrite_marker("U+4E2D", True)
        self.assertTrue(marked["rewrite"])

        result = hf.create_rewrite_pages()
        self.assertEqual(result["characters"], ["中"])
        self.assertEqual(result["pages"], [2])
        manifest = hf.load_manifest()
        record = manifest["characters"][0]
        self.assertEqual(
            (record["page"], record["row"], record["col"]),
            (2, 0, 0),
        )
        self.assertEqual(record["status"], "archived")
        self.assertEqual(record["glyph_file"], "u4E2D.png")
        self.assertFalse(record["rewrite"])
        self.assertEqual(record["history"], [])
        self.assertEqual(
            (
                record["rewrite_source"]["page"],
                record["rewrite_source"]["row"],
                record["rewrite_source"]["col"],
            ),
            (1, 2, 3),
        )
        self.assertTrue(
            (hf.glyph_set_dir("default") / "u4E2D.png").is_file()
        )
        self.assertTrue(
            (
                hf.template_set_dir("default") / "page_002.png"
            ).is_file()
        )
        with Image.open(
            hf.template_set_dir("default") / "page_002.png"
        ) as page:
            header_crop = page.crop((0, 0, 1500, 180))
            self.assertIsNotNone(header_crop.getbbox())

    @unittest.skipUnless(
        Path("C:/Windows/Fonts/msyh.ttc").is_file(),
        "requires a Chinese test font",
    )
    def test_rewrite_ingest_moves_old_glyph_into_history(self) -> None:
        archived_at = self.write_archived_rewrite_manifest()
        hf.set_rewrite_marker("U+4E2D", True)
        hf.create_rewrite_pages()
        input_path = hf.INBOX_DIR / "page_002.png"
        image = Image.new(
            "RGBA",
            (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
            (0, 0, 0, 0),
        )
        left, top, _, _ = layout.cell_bbox(0, 0)
        ImageDraw.Draw(image).rectangle(
            (left + 120, top + 130, left + 180, top + 190),
            fill=(255, 0, 0, 220),
        )
        image.save(input_path)
        image.close()

        result = hf.ingest_pages()
        self.assertEqual(result["processed"][0]["overwritten"], 1)
        manifest = hf.load_manifest()
        record = manifest["characters"][0]
        self.assertNotIn("rewrite_source", record)
        self.assertEqual(len(record["history"]), 1)
        history = record["history"][0]
        self.assertEqual(
            (history["page"], history["row"], history["col"]),
            (1, 2, 3),
        )
        self.assertEqual(history["archived_at"], archived_at)
        self.assertTrue(
            (
                hf.glyph_set_dir("default") / history["glyph_file"]
            ).is_file()
        )
        with Image.open(
            hf.glyph_set_dir("default") / "u4E2D.png"
        ) as glyph:
            self.assertEqual(
                glyph.getpixel((120, 130)), (255, 0, 0, 220)
            )

    @unittest.skipUnless(
        Path("C:/Windows/Fonts/msyh.ttc").is_file(),
        "requires a Chinese test font",
    )
    def test_empty_rewrite_cell_keeps_old_glyph(self) -> None:
        self.write_archived_rewrite_manifest()
        hf.set_rewrite_marker("U+4E2D", True)
        hf.create_rewrite_pages()
        input_path = hf.INBOX_DIR / "page_002.png"
        Image.new(
            "RGBA",
            (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
            (0, 0, 0, 0),
        ).save(input_path)

        result = hf.ingest_pages()
        page_result = result["processed"][0]
        self.assertEqual(page_result["overwritten"], 0)
        self.assertEqual(len(page_result["rewrite_empty"]), 1)
        record = hf.load_manifest()["characters"][0]
        self.assertEqual(record["status"], "archived")
        self.assertEqual(record["glyph_file"], "u4E2D.png")
        self.assertEqual(record["history"], [])
        self.assertIn("rewrite_source", record)
        self.assertTrue(
            (hf.glyph_set_dir("default") / "u4E2D.png").is_file()
        )
        self.assertEqual(
            list(
                (hf.glyph_set_dir("default") / "history").glob("*")
            ),
            [],
        )

    def test_legacy_migration_is_backed_up_and_idempotent(self) -> None:
        hf.TEMPLATES_DIR.mkdir(parents=True)
        hf.GLYPHS_DIR.mkdir(parents=True)
        timestamp = hf.now_iso()
        legacy = {
            "version": 1,
            "pages": [
                {
                    "page": 1,
                    "generated_at": timestamp,
                    "template_file": "page_001.png",
                }
            ],
            "characters": [
                {
                    "char": "A",
                    "codepoint": "U+0041",
                    "status": "archived",
                    "page": 1,
                    "row": 0,
                    "col": 0,
                    "sources": [],
                    "glyph_file": "u0041.png",
                    "added_at": timestamp,
                    "updated_at": timestamp,
                }
            ],
        }
        hf.MANIFEST_PATH.write_text(
            json.dumps(legacy, ensure_ascii=False), encoding="utf-8"
        )
        Image.new("RGBA", (600, 600), (0, 0, 0, 0)).save(
            hf.GLYPHS_DIR / "u0041.png"
        )
        Image.new("RGB", (10, 10), "white").save(
            hf.TEMPLATES_DIR / "page_001.png"
        )

        hf.ensure_project_dirs()
        backup = hf.migration_backup_path()
        self.assertTrue(backup.is_file())
        backup_content = backup.read_bytes()
        manifest = hf.load_manifest()
        self.assertEqual(manifest["pages"][0]["set_id"], "default")
        self.assertEqual(
            manifest["characters"][0]["set_id"], "default"
        )
        self.assertTrue(
            (hf.glyph_set_dir("default") / "u0041.png").is_file()
        )
        self.assertTrue(
            (
                hf.template_set_dir("default") / "page_001.png"
            ).is_file()
        )

        hf.ensure_project_dirs()
        self.assertEqual(backup.read_bytes(), backup_content)
        self.assertFalse((hf.GLYPHS_DIR / "u0041.png").exists())

    def test_fontsets_isolate_characters_and_page_sequences(self) -> None:
        hf.ensure_project_dirs()
        hf.create_fontset(
            "scrawl", "潦草批注体", "Jemma Scrawl", "latin"
        )

        def fake_render(
            page_number, characters, generated_at, output_path, fonts,
            **kwargs,
        ):
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(b"template")

        with (
            patch("hf.load_render_fonts", return_value=(object(), object())),
            patch("hf.render_page", side_effect=fake_render),
        ):
            default_result = hf.add_text("A1", set_id="default")
            scrawl_result = hf.add_text("A1", set_id="scrawl")

        self.assertEqual(default_result["pages"], [1])
        self.assertEqual(scrawl_result["pages"], [1])
        self.assertEqual(
            default_result["template_files"], ["page_001.png"]
        )
        self.assertEqual(
            scrawl_result["template_files"],
            ["scrawl_page_001.png"],
        )
        manifest = hf.load_manifest()
        self.assertEqual(
            {
                (item["set_id"], item["char"])
                for item in manifest["characters"]
            },
            {
                ("default", "A"),
                ("default", "1"),
                ("scrawl", "A"),
                ("scrawl", "1"),
            },
        )

    def test_latin_grid_coordinates_and_style_persistence(self) -> None:
        top = layout.cell_bbox(0, 0)[1]
        self.assertEqual(
            layout.latin_guide_ys(top),
            (top + 60, top + 180, top + 300, top + 450),
        )
        self.assertEqual(
            layout.latin_guide_ys(top)[2],
            top + layout.CELL_HEIGHT // 2,
        )
        image = Image.new("RGB", (800, 900), "white")
        draw = ImageDraw.Draw(image)
        bbox = (100, 100, 700, 700)
        hf.draw_grid(draw, bbox, "latin")
        ys = layout.latin_guide_ys(100)
        for y in ys:
            self.assertEqual(
                image.getpixel((400, y)), (200, 200, 200)
            )
        self.assertEqual(image.getpixel((400, 300)), (255, 255, 255))
        image.close()

        hf.ensure_project_dirs()
        hf.create_fontset(
            "latinset", "西文字体", "Jemma Latin", "latin"
        )
        self.assertEqual(
            hf.get_fontset("latinset")["grid_style"], "latin"
        )
        self.assertEqual(hf.get_fontset("default")["grid_style"], "mi")

    def test_ingest_routes_filenames_to_their_fontsets(self) -> None:
        hf.ensure_project_dirs()
        hf.create_fontset(
            "scrawl", "潦草批注体", "Jemma Scrawl", "latin"
        )
        timestamp = hf.now_iso()
        pages = []
        characters = []
        for set_id, filename in (
            ("default", "page_001.png"),
            ("scrawl", "scrawl_page_001.png"),
        ):
            pages.append(
                {
                    "set_id": set_id,
                    "page": 1,
                    "generated_at": timestamp,
                    "template_file": filename,
                }
            )
            characters.append(
                {
                    "set_id": set_id,
                    "char": "A",
                    "codepoint": "U+0041",
                    "status": "pending",
                    "page": 1,
                    "row": 0,
                    "col": 0,
                    "sources": [],
                    "glyph_file": None,
                    "added_at": timestamp,
                    "updated_at": timestamp,
                }
            )
        hf.write_manifest(
            {"version": 1, "pages": pages, "characters": characters}
        )
        paths = []
        for filename in ("page_001.png", "scrawl_page_001.png"):
            path = hf.INBOX_DIR / filename
            image = self.transparent_handwriting_page(
                (0, 0, 0, 255)
            )
            image.save(path)
            image.close()
            paths.append(path)

        result = hf.ingest_pages(paths)
        self.assertEqual(len(result["processed"]), 2)
        self.assertEqual(
            {item["set_id"] for item in result["processed"]},
            {"default", "scrawl"},
        )
        self.assertTrue(
            (hf.glyph_set_dir("default") / "u0041.png").is_file()
        )
        self.assertTrue(
            (hf.glyph_set_dir("scrawl") / "u0041.png").is_file()
        )

    def test_build_uses_each_fontsets_family_and_output(self) -> None:
        hf.ensure_project_dirs()
        hf.create_fontset(
            "scrawl", "潦草批注体", "Jemma Scrawl", "latin"
        )

        def fake_build(
            manifest,
            glyphs_dir,
            font_dir,
            potrace_path,
            **kwargs,
        ):
            output_path = font_dir / kwargs["output_filename"]
            output_path.write_bytes(kwargs["family_name"].encode())
            return {
                "output_path": output_path,
                "included": [],
                "failures": [],
                "pending_count": 0,
            }

        with (
            patch(
                "fontbuild.find_potrace",
                return_value=Path("tools/potrace.exe"),
            ),
            patch("fontbuild.build_font", side_effect=fake_build),
        ):
            default_result = hf.build_project("default")
            scrawl_result = hf.build_project("scrawl")
        self.assertNotEqual(
            default_result["output_file"],
            scrawl_result["output_file"],
        )
        self.assertEqual(
            default_result["family_name"], font_config.FAMILY_NAME
        )
        self.assertEqual(scrawl_result["family_name"], "Jemma Scrawl")
        self.assertTrue(
            (hf.FONT_DIR / "Jemma Scrawl.ttf").is_file()
        )

    def test_font_coordinate_mapping_and_width_classes(self) -> None:
        self.assertEqual(fontbuild.map_cell_point(0, 600), (0, -120))
        self.assertEqual(fontbuild.map_cell_point(600, 0), (1000, 880))
        self.assertTrue(fontbuild.is_fixed_width_character("中"))
        self.assertTrue(fontbuild.is_fixed_width_character("，"))
        self.assertTrue(fontbuild.is_fixed_width_character("！"))
        self.assertFalse(fontbuild.is_fixed_width_character("A"))
        self.assertFalse(fontbuild.is_fixed_width_character("1"))
        self.assertFalse(fontbuild.is_fixed_width_character(","))
        self.assertFalse(fontbuild.is_fixed_width_character("｡"))

    def test_cjk_fixed_and_proportional_advance_modes(self) -> None:
        medium_svg = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">
  <path d="M240 100 L360 100 L360 500 L240 500 Z"/>
</svg>
"""
        with patch.object(font_config, "CJK_ADVANCE_MODE", "fixed"):
            fixed_glyph, fixed_metric = fontbuild.outline_and_metrics(
                "中", medium_svg
            )
        self.assertEqual(fixed_metric[0], font_config.UNITS_PER_EM)
        fixed_bounds = self.uncompiled_glyph_bounds(fixed_glyph)
        self.assertEqual((fixed_bounds[0], fixed_bounds[2]), (400, 600))

        with patch.object(
            font_config, "CJK_ADVANCE_MODE", "proportional"
        ):
            proportional_glyph, proportional_metric = (
                fontbuild.outline_and_metrics("中", medium_svg)
            )
        self.assertEqual(
            proportional_metric,
            (
                200 + 2 * font_config.CJK_SIDE_BEARING,
                font_config.CJK_SIDE_BEARING,
            ),
        )
        proportional_bounds = self.uncompiled_glyph_bounds(
            proportional_glyph
        )
        self.assertEqual(
            (proportional_bounds[0], proportional_bounds[2]), (70, 270)
        )
        self.assertEqual(
            (fixed_bounds[1], fixed_bounds[3]),
            (proportional_bounds[1], proportional_bounds[3]),
        )

    def test_narrow_fullwidth_punctuation_uses_minimum_advance(self) -> None:
        narrow_svg = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">
  <path d="M290 430 L310 430 L310 500 L290 500 Z"/>
</svg>
"""
        with patch.object(
            font_config, "CJK_ADVANCE_MODE", "proportional"
        ):
            glyph, metric = fontbuild.outline_and_metrics("，", narrow_svg)
        raw_advance = (
            34 + 2 * font_config.PUNCT_SIDE_BEARING
        )
        self.assertLess(raw_advance, font_config.CJK_MIN_ADVANCE)
        self.assertEqual(
            metric,
            (
                font_config.CJK_MIN_ADVANCE,
                font_config.PUNCT_SIDE_BEARING,
            ),
        )
        self.assertEqual(
            self.uncompiled_glyph_bounds(glyph)[0],
            font_config.PUNCT_SIDE_BEARING,
        )

    def test_build_alpha_threshold_is_inclusive(self) -> None:
        glyph_path = Path(self.temporary.name) / "threshold.png"
        pbm_path = Path(self.temporary.name) / "threshold.pbm"
        image = Image.new(
            "RGBA",
            (layout.CELL_WIDTH, layout.CELL_HEIGHT),
            (0, 0, 0, 0),
        )
        image.putpixel((10, 10), (0, 0, 0, 127))
        image.putpixel((20, 20), (0, 0, 0, 128))
        image.save(glyph_path)
        image.close()
        self.assertTrue(fontbuild.alpha_to_pbm(glyph_path, pbm_path))
        with Image.open(pbm_path) as bitmap:
            self.assertEqual(bitmap.getpixel((10, 10)), 255)
            self.assertEqual(bitmap.getpixel((20, 20)), 0)

    def test_build_creates_reopenable_ttf(self) -> None:
        hf.ensure_project_dirs()
        for char in ("中", "A", "D"):
            image = Image.new(
                "RGBA",
                (layout.CELL_WIDTH, layout.CELL_HEIGHT),
                (0, 0, 0, 0),
            )
            draw = ImageDraw.Draw(image)
            draw.rectangle((100, 100, 300, 500), fill=(0, 0, 0, 255))
            image.save(hf.GLYPHS_DIR / hf.glyph_filename(char))
            image.close()

        timestamp = hf.now_iso()

        def record(
            char: str,
            status: str,
            glyph_file: str | None,
        ) -> dict[str, object]:
            return {
                "char": char,
                "codepoint": hf.codepoint_label(char),
                "status": status,
                "page": 1,
                "row": 0,
                "col": 0,
                "sources": ["test.txt"],
                "glyph_file": glyph_file,
                "added_at": timestamp,
                "updated_at": timestamp,
            }

        manifest = {
            "version": 1,
            "pages": [],
            "characters": [
                record("中", "archived", "u4E2D.png"),
                record("A", "archived", "u0041.png"),
                record("B", "archived", "u0042.png"),
                record("D", "archived", "u0044.png"),
                record("C", "pending", None),
            ],
        }
        svg = """\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">
  <g transform="translate(0,600) scale(0.1,-0.1)">
    <path d="M1000 5000 C1500 5000 2500 5000 3000 5000
             L3000 1000 L1000 1000 Z"/>
  </g>
</svg>
"""
        traced_pbms: list[bytes] = []

        def fake_potrace(
            potrace_path: Path, pbm_path: Path, svg_path: Path
        ) -> None:
            self.assertEqual(potrace_path, Path("fake-potrace.exe"))
            traced_pbms.append(pbm_path.read_bytes()[:2])
            svg_path.write_text(
                (
                    '<svg xmlns="http://www.w3.org/2000/svg" '
                    'viewBox="0 0 600 600"/>'
                    if len(traced_pbms) == 3
                    else svg
                ),
                encoding="utf-8",
            )

        result = fontbuild.build_font(
            manifest,
            hf.GLYPHS_DIR,
            hf.FONT_DIR,
            Path("fake-potrace.exe"),
            runner=fake_potrace,
        )
        self.assertEqual(result["included"], ["中", "A"])
        self.assertEqual(result["pending_count"], 1)
        self.assertEqual(
            [failure["char"] for failure in result["failures"]],
            ["B", "D"],
        )
        self.assertEqual(traced_pbms, [b"P4", b"P4", b"P4"])

        with TTFont(result["output_path"]) as font:
            self.assertEqual(font["head"].unitsPerEm, 1000)
            self.assertEqual(font["hhea"].ascent, 880)
            self.assertEqual(font["hhea"].descent, -120)
            cmap = font.getBestCmap()
            self.assertEqual(cmap[0x20], "space")
            self.assertEqual(cmap[ord("中")], "uni4E2D")
            self.assertEqual(cmap[ord("A")], "uni0041")
            self.assertNotIn(ord("B"), cmap)
            self.assertNotIn(ord("D"), cmap)

            cjk_glyph = font["glyf"]["uni4E2D"]
            latin_glyph = font["glyf"]["uni0041"]
            self.assertEqual(
                (cjk_glyph.xMin, cjk_glyph.xMax), (70, 403)
            )
            self.assertEqual(
                (cjk_glyph.yMin, cjk_glyph.yMax), (47, 713)
            )
            self.assertEqual(
                font["hmtx"].metrics["uni4E2D"],
                (474, font_config.CJK_SIDE_BEARING),
            )
            self.assertEqual(latin_glyph.xMin, font_config.SIDE_BEARING)
            self.assertEqual(
                font["hmtx"].metrics["uni0041"],
                (414, font_config.SIDE_BEARING),
            )

    def test_build_project_returns_structured_result(self) -> None:
        hf.ensure_project_dirs()
        hf.write_manifest(hf.empty_manifest())
        output_path = hf.FONT_DIR / font_config.OUTPUT_FILENAME
        raw_result = {
            "output_path": output_path,
            "included": ["中"],
            "failures": [{"char": "A", "reason": "测试跳过"}],
            "pending_count": 2,
        }
        with (
            patch(
                "fontbuild.find_potrace",
                return_value=Path("tools/potrace.exe"),
            ),
            patch("fontbuild.build_font", return_value=raw_result),
        ):
            result = hf.build_project()
        self.assertEqual(result["included_count"], 1)
        self.assertEqual(result["output_file"], font_config.OUTPUT_FILENAME)
        self.assertEqual(result["pending_count"], 2)
        self.assertEqual(result["failures"][0]["char"], "A")


if __name__ == "__main__":
    unittest.main()
