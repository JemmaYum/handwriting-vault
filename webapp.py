"""Flask shell around the shared handwriting pipeline functions."""

from __future__ import annotations

import os
import tempfile
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import (
    Flask,
    jsonify,
    render_template,
    request,
    send_from_directory,
)

import asset_pipeline
import hf
import ui_config

mutation_lock = threading.Lock()
build_lock = threading.Lock()
WEB_TEMPLATE_DIR = Path(__file__).resolve().parent / "web"


def latest_ttf(set_id: str) -> Path | None:
    fontset = hf.get_fontset(set_id)
    path = hf.FONT_DIR / hf.font_output_filename(fontset["family_name"])
    return path if path.is_file() else None


def project_status(set_id: str = hf.DEFAULT_SET_ID) -> dict[str, Any]:
    hf.ensure_project_dirs()
    fontset = hf.get_fontset(set_id)
    set_id = fontset["set_id"]
    manifest = hf.load_manifest()
    characters = []
    archived_count = 0
    rewrite_count = 0
    records = [
        record
        for record in manifest["characters"]
        if record.get("set_id", hf.DEFAULT_SET_ID) == set_id
    ]
    pages = [
        page
        for page in manifest["pages"]
        if page.get("set_id", hf.DEFAULT_SET_ID) == set_id
    ]
    for record in records:
        archived = record.get("status") == "archived"
        if archived:
            archived_count += 1
        rewrite = bool(record.get("rewrite"))
        if rewrite:
            rewrite_count += 1
        glyph_file = record.get("glyph_file")
        glyph_exists = bool(
            glyph_file
            and (hf.glyph_set_dir(set_id) / str(glyph_file)).is_file()
        )
        characters.append(
            {
                "char": record["char"],
                "codepoint": record["codepoint"],
                "status": record["status"],
                "page": int(record["page"]),
                "row": int(record["row"]),
                "col": int(record["col"]),
                "glyph_file": glyph_file,
                "glyph_exists": glyph_exists,
                "rewrite": rewrite,
                "history_count": len(record.get("history", [])),
                "updated_at": record["updated_at"],
                "set_id": set_id,
                "glyph_url": (
                    f"/glyphs/{set_id}/{glyph_file}"
                    if glyph_file
                    else None
                ),
            }
        )

    font_path = latest_ttf(set_id)
    font_info = None
    if font_path is not None:
        modified = datetime.fromtimestamp(
            font_path.stat().st_mtime
        ).astimezone()
        font_info = {
            "filename": font_path.name,
            "built_at": modified.isoformat(timespec="seconds"),
            "download_url": f"/files/font/{font_path.name}",
        }

    asset_registry = asset_pipeline.load_registry(
        hf.ASSETS_REGISTRY_PATH
    )
    assets = []
    for asset in asset_registry["assets"]:
        file_path = hf.ASSETS_DIR / str(asset["file"])
        assets.append(
            {
                **asset,
                "file_exists": file_path.is_file(),
                "absolute_path": str(file_path.resolve()),
            }
        )

    return {
        "total": len(characters),
        "archived": archived_count,
        "pending": len(characters) - archived_count,
        "rewrite_count": rewrite_count,
        "page_count": len(pages),
        "asset_count": len(assets),
        "pages": sorted(
            (
                {
                    "page": int(page["page"]),
                    "template_file": page["template_file"],
                    "type": page.get("type", "normal"),
                }
                for page in pages
            ),
            key=lambda page: page["page"],
        ),
        "characters": characters,
        "asset_pages": sorted(
            (
                {
                    "page": int(page["page"]),
                    "template_file": page["template_file"],
                    "ingest_count": int(page.get("ingest_count", 0)),
                }
                for page in asset_registry["pages"]
            ),
            key=lambda page: page["page"],
        ),
        "assets": assets,
        "font": font_info,
        "fontsets": hf.load_fontsets()["fontsets"],
        "current_set": fontset,
    }


def api_error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(WEB_TEMPLATE_DIR),
    )
    app.config["MAX_CONTENT_LENGTH"] = ui_config.MAX_UPLOAD_BYTES

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/status")
    def status_api():
        return jsonify(
            {
                "ok": True,
                **project_status(
                    request.args.get("set", hf.DEFAULT_SET_ID)
                ),
            }
        )

    @app.post("/api/fontsets")
    def fontsets_create_api():
        payload = request.get_json(silent=True) or {}
        try:
            with mutation_lock:
                fontset = hf.create_fontset(
                    payload.get("set_id", ""),
                    payload.get("display_name", ""),
                    payload.get("family_name", ""),
                    payload.get("grid_style", "mi"),
                )
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        return jsonify({"ok": True, "fontset": fontset}), 201

    @app.post("/api/add")
    def add_api():
        payload = request.get_json(silent=True) or {}
        text = payload.get("text")
        set_id = payload.get("set_id", hf.DEFAULT_SET_ID)
        if not isinstance(text, str) or not text.strip():
            return api_error("请输入要生成模板的文本。")
        try:
            with mutation_lock:
                result = hf.add_text(text, set_id=set_id)
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        result["downloads"] = [
            {
                "filename": filename,
                "url": (
                    f"/files/templates/{result['set_id']}/{filename}"
                ),
            }
            for filename in result["template_files"]
        ]
        return jsonify({"ok": True, **result})

    @app.post("/api/upload-ingest")
    def upload_ingest_api():
        uploads = request.files.getlist("files")
        page_values = request.form.getlist("pages")
        set_id = request.form.get("set_id", hf.DEFAULT_SET_ID)
        if not uploads:
            return api_error("请选择至少一个 PNG 文件。")
        if len(uploads) != len(page_values):
            return api_error("每个上传文件都必须选择页码。")

        try:
            selected_pages = [int(value) for value in page_values]
        except (TypeError, ValueError):
            return api_error("页码不能为空，且必须是 manifest 已登记页码。")
        if len(set(selected_pages)) != len(selected_pages):
            return api_error("同一批文件不能指向同一页码。")

        try:
            set_id = hf.get_fontset(set_id)["set_id"]
        except (RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        manifest = hf.load_manifest()
        page_by_number = {
            int(page["page"]): page
            for page in manifest["pages"]
            if page.get("set_id", hf.DEFAULT_SET_ID) == set_id
        }
        missing = [
            page for page in selected_pages if page not in page_by_number
        ]
        if missing:
            return api_error(
                "以下页码未在 manifest 登记："
                + "、".join(str(page) for page in missing)
            )
        for upload in uploads:
            if not upload.filename or not upload.filename.lower().endswith(
                ".png"
            ):
                return api_error("只支持 PNG 文件。")

        hf.ensure_project_dirs()
        staged: list[tuple[Path, Path, str, int]] = []
        saved_paths: list[Path] = []
        try:
            for upload, page_number in zip(uploads, selected_pages):
                metadata = page_by_number[page_number]
                destination = hf.INBOX_DIR / str(metadata["template_file"])
                fd, temporary_name = tempfile.mkstemp(
                    prefix=".ui_upload_",
                    suffix=".png",
                    dir=hf.INBOX_DIR,
                )
                os.close(fd)
                temporary = Path(temporary_name)
                upload.save(temporary)
                staged.append(
                    (
                        temporary,
                        destination,
                        str(upload.filename),
                        page_number,
                    )
                )
            with mutation_lock:
                for temporary, destination, _, _ in staged:
                    temporary.replace(destination)
                    saved_paths.append(destination)
                result = hf.ingest_pages(saved_paths, set_id=set_id)
        except (OSError, RuntimeError, ValueError) as exc:
            for temporary, _, _, _ in staged:
                temporary.unlink(missing_ok=True)
            return api_error(str(exc))

        original_by_page = {
            page: original for _, _, original, page in staged
        }
        for item in result["processed"]:
            item["original_file"] = original_by_page.get(item["page"])
        for item in result["skipped"]:
            page_match = next(
                (
                    page
                    for _, destination, _, page in staged
                    if destination.name == item["file"]
                ),
                None,
            )
            item["page"] = page_match
            item["original_file"] = original_by_page.get(page_match)
        return jsonify({"ok": True, **result})

    @app.post("/api/build")
    def build_api():
        payload = request.get_json(silent=True) or {}
        set_id = payload.get("set_id", hf.DEFAULT_SET_ID)
        if not build_lock.acquire(blocking=False):
            return api_error("字体正在构建中，请勿重复提交。", 409)
        try:
            with mutation_lock:
                result = hf.build_project(set_id)
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        finally:
            build_lock.release()
        result["download_url"] = f"/files/font/{result['output_file']}"
        return jsonify({"ok": True, **result})

    @app.post("/api/rewrite/mark")
    def rewrite_mark_api():
        payload = request.get_json(silent=True) or {}
        codepoint = payload.get("codepoint")
        enabled = payload.get("rewrite")
        set_id = payload.get("set_id", hf.DEFAULT_SET_ID)
        if not isinstance(codepoint, str) or not isinstance(enabled, bool):
            return api_error("重写标记参数不完整。")
        try:
            with mutation_lock:
                result = hf.set_rewrite_marker(
                    codepoint, enabled, set_id
                )
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        return jsonify({"ok": True, **result})

    @app.post("/api/rewrite/page")
    def rewrite_page_api():
        payload = request.get_json(silent=True) or {}
        set_id = payload.get("set_id", hf.DEFAULT_SET_ID)
        try:
            with mutation_lock:
                result = hf.create_rewrite_pages(set_id)
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        result["downloads"] = [
            {
                "filename": filename,
                "url": (
                    f"/files/templates/{result['set_id']}/{filename}"
                ),
            }
            for filename in result["template_files"]
        ]
        return jsonify({"ok": True, **result})

    @app.post("/api/assets/template")
    def asset_template_api():
        try:
            with mutation_lock:
                result = hf.create_asset_template_project()
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        result["download_url"] = (
            f"/files/templates/{result['template_file']}"
        )
        return jsonify({"ok": True, **result})

    @app.post("/api/assets/inspect")
    def asset_inspect_api():
        upload = request.files.get("file")
        page_value = request.form.get("page")
        if upload is None or not upload.filename:
            return api_error("请选择一个素材页 PNG。")
        if not upload.filename.lower().endswith(".png"):
            return api_error("只支持 PNG 文件。")
        try:
            page_number = int(page_value or "")
        except ValueError:
            return api_error("请选择已生成的素材页码。")

        hf.ensure_project_dirs()
        fd, temporary_name = tempfile.mkstemp(
            prefix=".ui_asset_upload_",
            suffix=".png",
            dir=hf.INBOX_DIR,
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            upload.save(temporary)
            with mutation_lock:
                result = asset_pipeline.stage_asset_page(
                    temporary,
                    str(upload.filename),
                    page_number,
                    hf.ASSETS_REGISTRY_PATH,
                    hf.ASSET_STAGING_DIR,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            temporary.unlink(missing_ok=True)
            return api_error(str(exc))
        for cell in result["cells"]:
            cell["preview_url"] = (
                f"/asset-staging/{result['token']}/{cell['file']}"
            )
        return jsonify({"ok": True, **result})

    @app.post("/api/assets/register")
    def asset_register_api():
        payload = request.get_json(silent=True) or {}
        token = payload.get("token")
        items = payload.get("items")
        if not isinstance(token, str) or not isinstance(items, list):
            return api_error("素材登记数据不完整。")
        try:
            with mutation_lock:
                result = asset_pipeline.register_staged_assets(
                    token,
                    items,
                    hf.ASSETS_REGISTRY_PATH,
                    hf.ASSETS_CSV_PATH,
                    hf.ASSETS_DIR,
                    hf.ASSET_STAGING_DIR,
                    hf.INBOX_DIR / "processed",
                )
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            return api_error(str(exc))
        return jsonify({"ok": True, **result})

    @app.patch("/api/assets/<asset_id>")
    def asset_update_api(asset_id: str):
        payload = request.get_json(silent=True) or {}
        try:
            with mutation_lock:
                asset = asset_pipeline.update_asset(
                    asset_id,
                    payload,
                    hf.ASSETS_REGISTRY_PATH,
                    hf.ASSETS_CSV_PATH,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        return jsonify({"ok": True, "asset": asset})

    @app.delete("/api/assets/<asset_id>")
    def asset_delete_api(asset_id: str):
        try:
            with mutation_lock:
                asset = asset_pipeline.delete_asset(
                    asset_id,
                    hf.ASSETS_REGISTRY_PATH,
                    hf.ASSETS_CSV_PATH,
                    hf.ASSETS_DIR,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            return api_error(str(exc))
        return jsonify({"ok": True, "deleted": asset})

    @app.get("/glyphs/<path:filename>")
    def glyph_file(filename: str):
        return send_from_directory(hf.GLYPHS_DIR, filename)

    @app.get("/assets/<path:filename>")
    def asset_file(filename: str):
        return send_from_directory(hf.ASSETS_DIR, filename)

    @app.get("/asset-staging/<token>/<path:filename>")
    def staged_asset_file(token: str, filename: str):
        directory = asset_pipeline.staging_path(
            hf.ASSET_STAGING_DIR, token
        )
        return send_from_directory(directory, filename)

    @app.get("/files/templates/<path:filename>")
    def template_file(filename: str):
        return send_from_directory(
            hf.TEMPLATES_DIR, filename, as_attachment=True
        )

    @app.get("/files/font/<path:filename>")
    def font_file(filename: str):
        return send_from_directory(
            hf.FONT_DIR, filename, as_attachment=True
        )

    @app.errorhandler(413)
    def upload_too_large(error):
        return api_error("上传文件过大。请分批上传手写页。", 413)

    @app.errorhandler(RuntimeError)
    @app.errorhandler(ValueError)
    @app.errorhandler(OSError)
    def pipeline_error(error):
        return api_error(str(error), 500)

    return app


def run_ui(open_browser: bool = ui_config.OPEN_BROWSER) -> None:
    url = f"http://{ui_config.HOST}:{ui_config.PORT}"
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    create_app().run(
        host=ui_config.HOST,
        port=ui_config.PORT,
        debug=False,
        use_reloader=False,
    )
