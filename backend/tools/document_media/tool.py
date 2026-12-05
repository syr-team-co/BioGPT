from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote


class DocumentMediaError(RuntimeError):
    """Raised when a document/media tool operation cannot be completed safely."""


_IMAGE_RE = re.compile(r"^!\[(?P<caption>[^\]]*)\]\((?P<path>[^)]+)\)\s*$")
_HEADING_RE = re.compile(r"^(?P<marks>#{1,6})\s+(?P<text>.+?)\s*$")
_NUMBERED_RE = re.compile(r"^\s*\d+[.)]\s+(?P<text>.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(?P<text>.+?)\s*$")
_RASTER_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}


def _safe_path(
    project_root: Path,
    raw_path: str,
    *,
    mounted_prefix: str = "/workspace/project_data",
    must_exist: bool = False,
) -> Path:
    root = project_root.resolve()
    raw = unquote(str(raw_path or "").strip().replace("\\", "/"))
    if not raw:
        raise DocumentMediaError("A required path is empty")
    prefix = str(mounted_prefix or "").strip().rstrip("/")
    if prefix and (raw == prefix or raw.startswith(prefix + "/")):
        raw = raw[len(prefix) :].lstrip("/")
    candidate = Path(raw)
    if candidate.is_absolute():
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise DocumentMediaError("Path must stay inside the current project/workspace") from exc
    else:
        resolved = (root / candidate).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise DocumentMediaError("Path must stay inside the current project/workspace") from exc
    if must_exist and not resolved.exists():
        raise DocumentMediaError(f"Input path does not exist: {raw_path}")
    return resolved


def _relative(project_root: Path, path: Path) -> str:
    return path.resolve().relative_to(project_root.resolve()).as_posix()


def _plain_markdown(text: str) -> str:
    clean = str(text or "")
    clean = re.sub(r"`([^`]+)`", r"\1", clean)
    clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
    clean = re.sub(r"__([^_]+)__", r"\1", clean)
    clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", clean)
    return clean.strip()


def convert_figure(source: Path, output_png: Path, *, page: int = 1, dpi: int = 180) -> dict[str, Any]:
    output_png.parent.mkdir(parents=True, exist_ok=True)
    suffix = source.suffix.lower()
    if suffix == ".pdf":
        import fitz  # type: ignore

        document = fitz.open(source)
        try:
            if not document.page_count:
                raise DocumentMediaError(f"PDF has no pages: {source}")
            page_index = max(0, min(int(page or 1) - 1, document.page_count - 1))
            scale = max(72, int(dpi or 180)) / 72.0
            pixmap = document.load_page(page_index).get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            pixmap.save(output_png)
        finally:
            document.close()
    elif suffix in _RASTER_SUFFIXES:
        from PIL import Image

        with Image.open(source) as image:
            converted = image.convert("RGB") if image.mode not in {"RGB", "RGBA"} else image.copy()
            converted.save(output_png, format="PNG")
    else:
        raise DocumentMediaError(f"Unsupported figure format: {source.suffix}")

    from PIL import Image

    with Image.open(output_png) as rendered:
        width, height = rendered.size
    return {"path": str(output_png), "width": int(width), "height": int(height)}


def _markdown_asset(project_root: Path, markdown_path: Path, raw_path: str) -> Path:
    raw = str(raw_path or "").strip().strip("<>")
    if re.match(r"^[a-z]+://", raw, flags=re.IGNORECASE):
        raise DocumentMediaError("Remote document images are not fetched implicitly")
    candidate = (markdown_path.parent / unquote(raw)).resolve()
    try:
        candidate.relative_to(project_root.resolve())
    except ValueError as exc:
        raise DocumentMediaError(f"Markdown image is outside the project: {raw}") from exc
    if not candidate.is_file():
        raise DocumentMediaError(f"Markdown image does not exist: {raw}")
    return candidate


def create_docx_from_markdown(
    *,
    project_root: Path,
    markdown_path: Path,
    output_docx: Path,
    title: str = "",
) -> dict[str, Any]:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt

    document = Document()
    section = document.sections[0]
    section.top_margin = Inches(0.7)
    section.bottom_margin = Inches(0.7)
    section.left_margin = Inches(0.8)
    section.right_margin = Inches(0.8)
    styles = document.styles
    styles["Normal"].font.name = "Arial"
    styles["Normal"].font.size = Pt(10.5)
    if title:
        document.add_heading(_plain_markdown(title), level=0)

    lines = markdown_path.read_text(encoding="utf-8", errors="replace").splitlines()
    image_count = 0
    temp_dir = Path(tempfile.mkdtemp(prefix="syrbiogpt-docx-assets-"))
    in_code = False
    try:
        for line in lines:
            if line.strip().startswith("```"):
                in_code = not in_code
                continue
            image_match = _IMAGE_RE.match(line.strip())
            if image_match:
                asset = _markdown_asset(project_root, markdown_path, image_match.group("path"))
                embed_path = asset
                if asset.suffix.lower() == ".pdf":
                    embed_path = temp_dir / f"figure_{image_count + 1:03d}.png"
                    convert_figure(asset, embed_path, page=1, dpi=200)
                elif asset.suffix.lower() not in _RASTER_SUFFIXES:
                    raise DocumentMediaError(f"Unsupported embedded image: {asset.name}")
                paragraph = document.add_paragraph()
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                paragraph.add_run().add_picture(str(embed_path), width=Inches(6.2))
                caption = _plain_markdown(image_match.group("caption"))
                if caption:
                    caption_paragraph = document.add_paragraph()
                    caption_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    caption_run = caption_paragraph.add_run(caption)
                    caption_run.italic = True
                image_count += 1
                continue
            heading_match = _HEADING_RE.match(line)
            if heading_match:
                document.add_heading(
                    _plain_markdown(heading_match.group("text")),
                    level=min(6, len(heading_match.group("marks"))),
                )
                continue
            numbered_match = _NUMBERED_RE.match(line)
            if numbered_match:
                document.add_paragraph(_plain_markdown(numbered_match.group("text")), style="List Number")
                continue
            bullet_match = _BULLET_RE.match(line)
            if bullet_match:
                document.add_paragraph(_plain_markdown(bullet_match.group("text")), style="List Bullet")
                continue
            clean = line.rstrip()
            if not clean:
                continue
            paragraph = document.add_paragraph(_plain_markdown(clean))
            if in_code:
                paragraph.style = styles["Normal"]
                for run in paragraph.runs:
                    run.font.name = "Courier New"
                    run.font.size = Pt(9)
        output_docx.parent.mkdir(parents=True, exist_ok=True)
        document.save(output_docx)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return {
        "docx": str(output_docx),
        "embedded_images": image_count,
        "paragraphs": len(document.paragraphs),
    }


def render_docx(docx_path: Path, preview_dir: Path) -> dict[str, Any]:
    executable = shutil.which("libreoffice") or shutil.which("soffice")
    if not executable:
        raise DocumentMediaError("LibreOffice is unavailable; DOCX visual rendering cannot be validated")
    preview_dir.mkdir(parents=True, exist_ok=True)
    for existing in preview_dir.glob("page_*.png"):
        existing.unlink()
    profile_dir = Path(tempfile.mkdtemp(prefix="syrbiogpt-libreoffice-"))
    try:
        command = [
            executable,
            "--headless",
            f"-env:UserInstallation={profile_dir.as_uri()}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(docx_path.parent),
            str(docx_path),
        ]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
        if completed.returncode != 0:
            raise DocumentMediaError(
                "LibreOffice failed to render DOCX: " + (completed.stderr or completed.stdout)[:1000]
            )
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)

    pdf_path = docx_path.with_suffix(".pdf")
    if not pdf_path.is_file():
        raise DocumentMediaError("LibreOffice did not produce the expected PDF")

    import fitz  # type: ignore

    document = fitz.open(pdf_path)
    preview_paths: list[str] = []
    try:
        for page_index in range(document.page_count):
            pixmap = document.load_page(page_index).get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
            page_path = preview_dir / f"page_{page_index + 1:03d}.png"
            pixmap.save(page_path)
            preview_paths.append(str(page_path))
    finally:
        document.close()
    return {"pdf": str(pdf_path), "page_count": len(preview_paths), "preview_images": preview_paths}


def validate_docx(docx_path: Path, preview_dir: Path | None = None, *, min_images: int = 0) -> dict[str, Any]:
    from docx import Document
    from PIL import Image

    try:
        document = Document(docx_path)
    except Exception as exc:
        raise DocumentMediaError(f"DOCX cannot be opened: {exc}") from exc
    image_count = len(document.inline_shapes)
    paragraph_count = len([p for p in document.paragraphs if str(p.text or "").strip()])
    previews: list[dict[str, Any]] = []
    if preview_dir and preview_dir.is_dir():
        for preview_path in sorted(preview_dir.glob("page_*.png")):
            try:
                with Image.open(preview_path) as image:
                    width, height = image.size
                previews.append({"path": str(preview_path), "width": int(width), "height": int(height)})
            except Exception as exc:
                previews.append({"path": str(preview_path), "error": str(exc)[:300]})
    problems: list[str] = []
    if docx_path.stat().st_size <= 0:
        problems.append("DOCX is empty")
    if paragraph_count <= 0:
        problems.append("DOCX has no readable paragraphs")
    if image_count < max(0, int(min_images or 0)):
        problems.append(f"DOCX contains {image_count} embedded images; expected at least {int(min_images)}")
    if preview_dir is not None and not previews:
        problems.append("No rendered page previews were produced")
    return {
        "valid": not problems,
        "docx": str(docx_path),
        "size_bytes": int(docx_path.stat().st_size),
        "paragraph_count": paragraph_count,
        "embedded_images": image_count,
        "preview_page_count": len(previews),
        "preview_images": previews,
        "problems": problems,
    }


def run_document_media_operation(
    *,
    project_root: str,
    args: dict[str, Any],
    mounted_prefix: str = "/workspace/project_data",
) -> dict[str, Any]:
    root = Path(project_root).resolve()
    operation = str(args.get("operation") or "").strip().lower()
    if operation == "build_docx":
        markdown_path = _safe_path(root, str(args.get("source_markdown") or ""), mounted_prefix=mounted_prefix, must_exist=True)
        output_docx = _safe_path(root, str(args.get("output_docx") or ""), mounted_prefix=mounted_prefix)
        if output_docx.suffix.lower() != ".docx":
            raise DocumentMediaError("output_docx must end with .docx")
        preview_dir = _safe_path(root, str(args.get("preview_dir") or ""), mounted_prefix=mounted_prefix)
        build_result = create_docx_from_markdown(
            project_root=root,
            markdown_path=markdown_path,
            output_docx=output_docx,
            title=str(args.get("title") or "").strip(),
        )
        render_result = render_docx(output_docx, preview_dir)
        validation = validate_docx(
            output_docx,
            preview_dir,
            min_images=max(0, int(args.get("min_images") or 0)),
        )
        validation_path_raw = str(args.get("validation_json") or "").strip()
        validation_path = (
            _safe_path(root, validation_path_raw, mounted_prefix=mounted_prefix)
            if validation_path_raw
            else output_docx.with_name("document_validation.json")
        )
        validation_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {**build_result, **render_result, **validation}
        relative_payload = {
            **payload,
            "docx": _relative(root, output_docx),
            "pdf": _relative(root, Path(render_result["pdf"])),
            "preview_images": [
                {**item, "path": _relative(root, Path(item["path"]))}
                for item in validation.get("preview_images", [])
            ],
            "validation_json": _relative(root, validation_path),
        }
        validation_path.write_text(json.dumps(relative_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not validation.get("valid"):
            raise DocumentMediaError("Document validation failed: " + "; ".join(validation.get("problems") or []))
        return relative_payload

    if operation == "render_docx":
        input_docx = _safe_path(root, str(args.get("input_docx") or ""), mounted_prefix=mounted_prefix, must_exist=True)
        preview_dir = _safe_path(root, str(args.get("preview_dir") or ""), mounted_prefix=mounted_prefix)
        result = render_docx(input_docx, preview_dir)
        return {
            "docx": _relative(root, input_docx),
            "pdf": _relative(root, Path(result["pdf"])),
            "page_count": result["page_count"],
            "preview_images": [_relative(root, Path(path)) for path in result["preview_images"]],
        }

    if operation == "validate_docx":
        input_docx = _safe_path(root, str(args.get("input_docx") or ""), mounted_prefix=mounted_prefix, must_exist=True)
        preview_raw = str(args.get("preview_dir") or "").strip()
        preview_dir = _safe_path(root, preview_raw, mounted_prefix=mounted_prefix) if preview_raw else None
        result = validate_docx(input_docx, preview_dir, min_images=max(0, int(args.get("min_images") or 0)))
        result["docx"] = _relative(root, input_docx)
        result["preview_images"] = [
            {**item, "path": _relative(root, Path(item["path"]))}
            for item in result.get("preview_images", [])
        ]
        return result

    if operation == "convert_figure":
        source = _safe_path(root, str(args.get("source_figure") or ""), mounted_prefix=mounted_prefix, must_exist=True)
        output = _safe_path(root, str(args.get("output_png") or ""), mounted_prefix=mounted_prefix)
        if output.suffix.lower() != ".png":
            raise DocumentMediaError("output_png must end with .png")
        result = convert_figure(
            source,
            output,
            page=max(1, int(args.get("page") or 1)),
            dpi=max(72, min(600, int(args.get("dpi") or 180))),
        )
        return {**result, "path": _relative(root, output), "source": _relative(root, source)}

    raise DocumentMediaError(
        "operation must be build_docx, render_docx, validate_docx, or convert_figure"
    )


def _main() -> int:
    parser = argparse.ArgumentParser(description="syrBioGPT Document & Media helper")
    parser.add_argument("--project-root", required=True)
    parser.add_argument("--mounted-prefix", default="/workspace/project_data")
    parser.add_argument("--args-json", required=True, help="JSON object using the document_media tool schema")
    parsed = parser.parse_args()
    payload = run_document_media_operation(
        project_root=parsed.project_root,
        mounted_prefix=parsed.mounted_prefix,
        args=json.loads(parsed.args_json),
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
