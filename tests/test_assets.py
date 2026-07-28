from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import asset_pipeline
import hf
import layout
from webapp import create_app


class AssetPipelineTests(unittest.TestCase):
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
        hf.ensure_project_dirs()

    def tearDown(self) -> None:
        for name, value in self.original_paths.items():
            setattr(hf, name, value)
        self.temporary.cleanup()

    def test_asset_geometry_is_exact(self) -> None:
        layout.validate_layout()
        self.assertEqual(
            layout.asset_cell_bbox(0, 0), (160, 250, 920, 1010)
        )
        self.assertEqual(
            layout.asset_cell_bbox(4, 3), (2680, 3690, 3440, 4450)
        )

    @unittest.skipUnless(
        Path("C:/Windows/Fonts/msyh.ttc").is_file(),
        "requires a template font",
    )
    def test_create_asset_template_registers_independent_page(self) -> None:
        result = hf.create_asset_template_project()
        self.assertEqual(result["page"], 1)
        self.assertEqual(result["template_file"], "asset_page_001.png")
        output_path = hf.TEMPLATES_DIR / result["template_file"]
        with Image.open(output_path) as image:
            self.assertEqual(
                image.size,
                (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
            )
            self.assertEqual(
                image.getpixel((160, 250)), (200, 200, 200)
            )
            self.assertEqual(
                image.getpixel((540, 630)), (255, 255, 255)
            )
        registry = asset_pipeline.load_registry(
            hf.ASSETS_REGISTRY_PATH
        )
        self.assertEqual(len(registry["pages"]), 1)
        self.assertEqual(registry["assets"], [])

    def test_trim_transparent_padding_and_boundaries(self) -> None:
        image = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((30, 40, 49, 59), fill=(20, 80, 200, 255))
        trimmed = asset_pipeline.trim_transparent(image, padding=20)
        self.assertIsNotNone(trimmed)
        self.assertEqual(trimmed.size, (60, 60))
        self.assertEqual(trimmed.getpixel((20, 20)), (20, 80, 200, 255))

        edge = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        ImageDraw.Draw(edge).rectangle(
            (0, 0, 9, 9), fill=(255, 0, 0, 255)
        )
        edge_trimmed = asset_pipeline.trim_transparent(edge, padding=20)
        self.assertEqual(edge_trimmed.size, (30, 30))

    def test_empty_asset_cell_detection(self) -> None:
        empty = Image.new(
            "RGBA",
            (layout.ASSET_CELL_WIDTH, layout.ASSET_CELL_HEIGHT),
            (0, 0, 0, 0),
        )
        self.assertEqual(asset_pipeline.ink_pixel_count(empty), 0)
        self.assertIsNone(asset_pipeline.trim_transparent(empty))

    def write_asset_page_registry(self) -> None:
        registry = asset_pipeline.empty_registry()
        registry["pages"].append(
            {
                "page": 1,
                "generated_at": asset_pipeline.now_iso(),
                "template_file": "asset_page_001.png",
                "ingest_count": 0,
                "last_ingested_at": None,
            }
        )
        asset_pipeline.write_registry(
            registry,
            hf.ASSETS_REGISTRY_PATH,
            hf.ASSETS_CSV_PATH,
        )

    def asset_page_bytes(self) -> io.BytesIO:
        image = Image.new(
            "RGBA",
            (layout.CANVAS_WIDTH, layout.CANVAS_HEIGHT),
            (0, 0, 0, 0),
        )
        left, top, _, _ = layout.asset_cell_bbox(0, 0)
        ImageDraw.Draw(image).rectangle(
            (left + 100, top + 120, left + 199, top + 219),
            fill=(42, 130, 220, 230),
        )
        output = io.BytesIO()
        image.save(output, format="PNG")
        image.close()
        output.seek(0)
        return output

    def test_register_required_name_and_delete_sync(self) -> None:
        self.write_asset_page_registry()
        app = create_app()
        app.config["TESTING"] = True
        client = app.test_client()

        inspect_response = client.post(
            "/api/assets/inspect",
            data={
                "file": (self.asset_page_bytes(), "微信图片_asset.png"),
                "page": "1",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(inspect_response.status_code, 200)
        inspected = inspect_response.get_json()
        self.assertEqual(len(inspected["cells"]), 1)
        token = inspected["token"]

        missing_name = client.post(
            "/api/assets/register",
            json={
                "token": token,
                "items": [
                    {
                        "row": 0,
                        "col": 0,
                        "name": "",
                        "tags": "",
                        "notes": "",
                        "skip": False,
                    }
                ],
            },
        )
        self.assertEqual(missing_name.status_code, 400)
        self.assertIn("名称不能为空", missing_name.get_json()["error"])

        registered_response = client.post(
            "/api/assets/register",
            json={
                "token": token,
                "items": [
                    {
                        "row": 0,
                        "col": 0,
                        "name": "蓝色星球",
                        "tags": "蓝色, 图标",
                        "notes": "测试素材",
                        "skip": False,
                    }
                ],
            },
        )
        self.assertEqual(registered_response.status_code, 200)
        registered = registered_response.get_json()
        self.assertEqual(registered["registered_count"], 1)
        self.assertEqual(registered["registered"][0]["id"], "a0001")
        asset_path = hf.ASSETS_DIR / "a0001.png"
        self.assertTrue(asset_path.is_file())
        self.assertTrue(
            (hf.INBOX_DIR / "processed" / registered["processed_file"]).is_file()
        )
        self.assertFalse(
            (hf.ASSET_STAGING_DIR / token).exists()
        )
        with Image.open(asset_path) as image:
            self.assertEqual(image.mode, "RGBA")
            self.assertEqual(image.getpixel((20, 20)), (42, 130, 220, 230))

        registry = asset_pipeline.load_registry(
            hf.ASSETS_REGISTRY_PATH
        )
        self.assertEqual(registry["assets"][0]["tags"], ["蓝色", "图标"])
        self.assertEqual(registry["pages"][0]["ingest_count"], 1)

        delete_response = client.delete("/api/assets/a0001")
        self.assertEqual(delete_response.status_code, 200)
        self.assertFalse(asset_path.exists())
        registry = asset_pipeline.load_registry(
            hf.ASSETS_REGISTRY_PATH
        )
        self.assertEqual(registry["assets"], [])


if __name__ == "__main__":
    unittest.main()
