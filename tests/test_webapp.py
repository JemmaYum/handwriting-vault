from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import hf
import layout
from webapp import create_app


class WebApiTests(unittest.TestCase):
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
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        for name, value in self.original_paths.items():
            setattr(hf, name, value)
        self.temporary.cleanup()

    def write_manifest(self) -> None:
        hf.ensure_project_dirs()
        timestamp = hf.now_iso()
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
                        "status": "pending",
                        "page": 1,
                        "row": 0,
                        "col": 0,
                        "sources": ["api-test.txt"],
                        "glyph_file": None,
                        "added_at": timestamp,
                        "updated_at": timestamp,
                    }
                ],
            }
        )

    def png_bytes(
        self,
        size: tuple[int, int] = (
            layout.CANVAS_WIDTH,
            layout.CANVAS_HEIGHT,
        ),
        draw_ink: bool = True,
    ) -> io.BytesIO:
        image = Image.new("RGBA", size, (0, 0, 0, 0))
        if draw_ink and size == (
            layout.CANVAS_WIDTH,
            layout.CANVAS_HEIGHT,
        ):
            draw = ImageDraw.Draw(image)
            left, top, _, _ = layout.cell_bbox(0, 0)
            draw.rectangle(
                (left + 30, top + 30, left + 80, top + 80),
                fill=(0, 0, 0, 255),
            )
        output = io.BytesIO()
        image.save(output, format="PNG")
        image.close()
        output.seek(0)
        return output

    @unittest.skipUnless(
        Path("C:/Windows/Fonts/msyh.ttc").is_file(),
        "requires a Chinese test font",
    )
    def test_add_api_success(self) -> None:
        response = self.client.post("/api/add", json={"text": "中A"})
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["new_count"], 2)
        self.assertEqual(data["pages"], [1])
        self.assertTrue(
            (
                hf.template_set_dir("default") / "page_001.png"
            ).is_file()
        )

    def test_add_api_rejects_empty_text(self) -> None:
        response = self.client.post("/api/add", json={"text": "  \n"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("请输入", response.get_json()["error"])

    def test_upload_ingest_api_success(self) -> None:
        self.write_manifest()
        response = self.client.post(
            "/api/upload-ingest",
            data={
                "files": (
                    self.png_bytes(),
                    "微信图片_20260718.png",
                ),
                "pages": "1",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["processed"][0]["new"], 1)
        self.assertEqual(
            data["processed"][0]["original_file"],
            "微信图片_20260718.png",
        )
        self.assertTrue(
            (hf.glyph_set_dir("default") / "u4E2D.png").is_file()
        )
        self.assertEqual(
            hf.load_manifest()["characters"][0]["status"], "archived"
        )

    def test_upload_ingest_api_surfaces_image_error(self) -> None:
        self.write_manifest()
        response = self.client.post(
            "/api/upload-ingest",
            data={
                "files": (
                    self.png_bytes((100, 100), draw_ink=False),
                    "微信图片_bad.png",
                ),
                "pages": "1",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["processed"], [])
        self.assertIn(
            "必须为 3600×4800", data["skipped"][0]["reason"]
        )
        self.assertEqual(
            data["skipped"][0]["original_file"], "微信图片_bad.png"
        )

    def test_upload_ingest_api_rejects_duplicate_pages(self) -> None:
        self.write_manifest()
        response = self.client.post(
            "/api/upload-ingest",
            data={
                "files": [
                    (self.png_bytes(), "one.png"),
                    (self.png_bytes(), "two.png"),
                ],
                "pages": ["1", "1"],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("不能指向同一页码", response.get_json()["error"])

    def test_rewrite_mark_and_unmark_api(self) -> None:
        self.write_manifest()
        manifest = hf.load_manifest()
        manifest["characters"][0]["status"] = "archived"
        manifest["characters"][0]["glyph_file"] = "u4E2D.png"
        hf.write_manifest(manifest)

        marked = self.client.post(
            "/api/rewrite/mark",
            json={"codepoint": "U+4E2D", "rewrite": True},
        )
        self.assertEqual(marked.status_code, 200)
        self.assertTrue(marked.get_json()["rewrite"])
        self.assertEqual(marked.get_json()["rewrite_count"], 1)
        self.assertTrue(
            hf.load_manifest()["characters"][0]["rewrite"]
        )
        status = self.client.get("/api/status").get_json()
        self.assertEqual(status["rewrite_count"], 1)
        self.assertTrue(status["characters"][0]["rewrite"])

        unmarked = self.client.post(
            "/api/rewrite/mark",
            json={"codepoint": "U+4E2D", "rewrite": False},
        )
        self.assertEqual(unmarked.status_code, 200)
        self.assertFalse(unmarked.get_json()["rewrite"])
        self.assertEqual(unmarked.get_json()["rewrite_count"], 0)
        self.assertFalse(
            hf.load_manifest()["characters"][0]["rewrite"]
        )

    def test_rewrite_controls_are_present_in_console(self) -> None:
        response = self.client.get("/")
        html = response.get_data(as_text=True)
        self.assertIn('id="stat-rewrite"', html)
        self.assertIn('id="rewrite-count"', html)
        self.assertIn('id="rewrite-page-button"', html)
        self.assertIn('class="rewrite-toggle"', html)
        self.assertIn("'/api/rewrite/mark'", html)
        self.assertIn("'/api/rewrite/page'", html)

    def test_fontset_create_and_status_switch(self) -> None:
        created = self.client.post(
            "/api/fontsets",
            json={
                "set_id": "scrawl",
                "display_name": "潦草批注体",
                "family_name": "Jemma Scrawl",
                "grid_style": "latin",
            },
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(
            created.get_json()["fontset"]["grid_style"], "latin"
        )
        status = self.client.get("/api/status?set=scrawl")
        self.assertEqual(status.status_code, 200)
        data = status.get_json()
        self.assertEqual(data["current_set"]["set_id"], "scrawl")
        self.assertEqual(data["current_set"]["family_name"], "Jemma Scrawl")
        self.assertEqual(data["total"], 0)
        self.assertIn(
            "scrawl",
            {item["set_id"] for item in data["fontsets"]},
        )

    def test_fontset_controls_are_present_in_console(self) -> None:
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="fontset-select"', html)
        self.assertIn('id="fontset-new-button"', html)
        self.assertIn('id="fontset-grid-style"', html)
        self.assertIn("'/api/fontsets'", html)

    def test_asset_staging_layout_uses_fixed_cards_and_trailing_footer(
        self,
    ) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)

        self.assertIn(
            "grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));",
            html,
        )
        self.assertIn("object-fit: contain;", html)
        self.assertIn('<div class="asset-preview">', html)
        self.assertIn('<div class="asset-stage-form">', html)
        self.assertIn('<div class="asset-stage-footer">', html)
        self.assertLess(
            html.index('id="asset-stage-grid"'),
            html.index('class="asset-stage-footer"'),
        )


if __name__ == "__main__":
    unittest.main()
