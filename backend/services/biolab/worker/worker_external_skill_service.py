from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from backend.services.biolab.worker.worker_registry_service import (
    _skills_root,
    save_worker_local_skill,
)
from backend.services.shared.logging_service import get_logger, to_log_message

logger = get_logger(__name__)

DEFAULT_CLAWHUB_URL = "https://clawhub.ai"
_ALLOWED_CLAWHUB_HOSTS = {"clawhub.ai", "www.clawhub.ai"}
_AGENT_SKILL_ALLOWED_DIRS = {"scripts", "assets", "references"}
MAX_SKILL_ARCHIVE_BYTES = 25 * 1024 * 1024
MAX_SKILL_FILE_BYTES = 5 * 1024 * 1024
MAX_SUPPORT_FILES = 200

_AGENT_SKILL_ALLOWED_FILES = {
    "SKILL.md",
    "requirements.txt",
    "pyproject.toml",
    "package.json",
    "uv.lock",
    "poetry.lock",
    "environment.yml",
    "DESCRIPTION",
    "NAMESPACE",
}


def _log_warning(*parts: Any) -> None:
    logger.warning(to_log_message(*parts))


def _slugify_skill_id(value: Any, fallback: str = "worker-skill") -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", str(value or "").strip().lower()).strip("-")
    slug = re.sub(r"-+", "-", slug)
    return (slug or fallback)[:96]


_CLAWHUB_INSTALL_RE = re.compile(r"\bopenclaw\s+skills\s+install\s+([^\s'\"]+)", re.I)
_CLAWHUB_OWNER_SKILL_RE = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b")
_SAFE_CLAWHUB_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?$")


def _normalize_clawhub_slug(value: Any) -> str:
    slug = str(value or "").strip().strip("`'\",")
    slug = slug.replace("\\", "/").strip("/")
    if not slug or ".." in Path(slug).parts or not _SAFE_CLAWHUB_SLUG_RE.fullmatch(slug):
        return ""
    return slug


def parse_clawhub_skill_ref(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""

    for match in re.finditer(r"https://(?:www\.)?clawhub\.ai/[^\s)'\"]+", text, re.I):
        parsed = urllib.parse.urlparse(match.group(0).rstrip(".,;"))
        parts = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0].lower() not in {"api", "skills"}:
            slug = _normalize_clawhub_slug(f"{parts[0]}/{parts[1]}")
            if slug:
                return slug
        if len(parts) >= 2 and parts[0].lower() == "skills":
            slug = _normalize_clawhub_slug(parts[1])
            if slug:
                return slug
        if len(parts) == 1:
            slug = _normalize_clawhub_slug(parts[0])
            if slug:
                return slug

    owner_skill = _CLAWHUB_OWNER_SKILL_RE.search(text)
    if owner_skill:
        slug = _normalize_clawhub_slug(owner_skill.group(1))
        if slug:
            return slug

    install = _CLAWHUB_INSTALL_RE.search(text)
    if install:
        slug = _normalize_clawhub_slug(install.group(1))
        if slug:
            return slug

    return _normalize_clawhub_slug(text)


def _split_skill_md(raw: str) -> tuple[dict[str, str], str]:
    text = str(raw or "")
    if not text.startswith("---"):
        return {}, text.strip()
    try:
        _start, rest = text.split("---", 1)
        frontmatter_text, body = rest.split("---", 1)
    except ValueError:
        return {}, text.strip()
    fields: dict[str, str] = {}
    for line in frontmatter_text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key in {"name", "description", "license"}:
            fields[key] = value.strip().strip('"').strip("'")
    return fields, body.strip()


def _byte_len(value: str) -> int:
    return len(str(value or "").encode("utf-8", errors="ignore"))


def _url_origin(value: str) -> str:
    parsed = urllib.parse.urlparse(str(value or "").strip())
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, "", "", "", "")).rstrip("/")


def _is_zip_symlink(member: zipfile.ZipInfo) -> bool:
    return ((member.external_attr >> 16) & 0o170000) == 0o120000


def _checked_archive_member_target(member_name: str, dest_dir: Path) -> Path | None:
    name = str(member_name or "").replace("\\", "/")
    if not name or name.startswith("/") or ".." in Path(name).parts:
        return None
    target = (dest_dir / name).resolve()
    try:
        target.relative_to(dest_dir.resolve())
    except ValueError:
        return None
    return target


def _unique_worker_skill_id(*, worker_id: int, base_skill_id: str, source_doc: dict[str, Any], raw_markdown: str) -> str:
    skills_root = Path(_skills_root(max(0, int(worker_id or 0))))
    if not (skills_root / base_skill_id).exists():
        return base_skill_id
    suffix_seed = str(
        source_doc.get("checksum")
        or source_doc.get("version")
        or source_doc.get("tag")
        or hashlib.sha256(raw_markdown.encode("utf-8", errors="ignore")).hexdigest()[:12]
    )
    suffix = _slugify_skill_id(suffix_seed, "copy")[:16]
    base = base_skill_id[: max(1, 95 - len(suffix))].strip("-") or "worker-skill"
    candidate = f"{base}-{suffix}"
    counter = 2
    while (skills_root / candidate).exists():
        candidate = f"{base[:88]}-{suffix}-{counter}"
        counter += 1
    return candidate


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    extracted = 0
    total_size = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = _checked_archive_member_target(str(member.filename or ""), dest_dir)
            if target is None:
                continue
            if member.file_size > MAX_SKILL_FILE_BYTES:
                raise RuntimeError("Skill archive member exceeds safe import file size limit")
            total_size += int(member.file_size or 0)
            if total_size > MAX_SKILL_ARCHIVE_BYTES or extracted >= MAX_SUPPORT_FILES:
                raise RuntimeError("Skill archive exceeds safe import limits")
            if _is_zip_symlink(member):
                continue
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            extracted += 1


def _is_public_clawhub_url(value: str) -> bool:
    parsed = urllib.parse.urlparse(str(value or "").strip())
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host not in _ALLOWED_CLAWHUB_HOSTS:
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        pass
    return True


def _validated_clawhub_root_url(base_url: str | None) -> str:
    raw = str(base_url or os.environ.get("OPENCLAW_CLAWHUB_URL") or os.environ.get("CLAWHUB_URL") or DEFAULT_CLAWHUB_URL).strip() or DEFAULT_CLAWHUB_URL
    root = _url_origin(raw)
    if not _is_public_clawhub_url(root):
        raise ValueError("ClawHub downloads must use https://clawhub.ai")
    return root


class _TrustedClawHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        root = _url_origin(newurl)
        if not _is_public_clawhub_url(root):
            raise urllib.error.HTTPError(req.full_url, code, "ClawHub download redirected to an untrusted host", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_CLAWHUB_OPENER = urllib.request.build_opener(_TrustedClawHubRedirectHandler())


def _find_skill_root(extract_dir: Path) -> Path | None:
    candidates = [path for path in extract_dir.rglob("SKILL.md") if path.is_file()]
    if not candidates:
        return None
    candidates.sort(key=lambda path: (len(path.relative_to(extract_dir).parts), path.as_posix()))
    return candidates[0].parent


def _copy_agent_skill_support_files(src_root: Path, dest_root: Path) -> list[str]:
    copied: list[str] = []
    total_size = 0
    root = src_root.resolve()
    dest = dest_root.resolve()

    def _copy_checked_file(src: Path) -> None:
        nonlocal total_size
        if src.is_symlink() or not src.is_file():
            return
        rel = src.resolve().relative_to(root).as_posix()
        rel_parts = Path(rel).parts
        if not rel_parts:
            return
        if len(rel_parts) == 1 and rel_parts[0] not in _AGENT_SKILL_ALLOWED_FILES:
            return
        if len(rel_parts) > 1 and rel_parts[0] not in _AGENT_SKILL_ALLOWED_DIRS:
            return
        file_size = src.stat().st_size
        if file_size > MAX_SKILL_FILE_BYTES:
            raise RuntimeError("Skill support file exceeds safe import file size limit")
        total_size += int(file_size or 0)
        if total_size > MAX_SKILL_ARCHIVE_BYTES or len(copied) >= MAX_SUPPORT_FILES:
            raise RuntimeError("Skill support files exceed safe import limits")
        target = (dest / rel).resolve()
        try:
            target.relative_to(dest)
        except ValueError:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        copied.append(rel)

    for child in src_root.iterdir():
        if child.name == "SKILL.md" or child.is_symlink():
            continue
        if child.is_file():
            _copy_checked_file(child)
            continue
        if not child.is_dir() or child.name not in _AGENT_SKILL_ALLOWED_DIRS:
            continue
        target_dir = (dest_root / child.name)
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        for path in sorted(child.rglob("*"), key=lambda item: item.as_posix()):
            if path.is_symlink() or not path.is_file():
                continue
            _copy_checked_file(path)
    return copied


def _extract_dependency_summary(skill_root: Path) -> dict[str, Any]:
    dependencies: dict[str, Any] = {"python": [], "r": [], "node": []}
    req_path = skill_root / "requirements.txt"
    if req_path.exists() and req_path.is_file() and req_path.stat().st_size <= MAX_SKILL_FILE_BYTES:
        deps: list[str] = []
        for line in req_path.read_text(encoding="utf-8", errors="replace").splitlines():
            clean = line.strip()
            if not clean or clean.startswith("#") or clean.startswith("-"):
                continue
            deps.append(clean)
            if len(deps) >= 200:
                break
        dependencies["python"] = deps
    package_json = skill_root / "package.json"
    if package_json.exists() and package_json.is_file() and package_json.stat().st_size <= MAX_SKILL_FILE_BYTES:
        try:
            payload = json.loads(package_json.read_text(encoding="utf-8", errors="replace"))
            names = []
            for section in ("dependencies", "devDependencies", "peerDependencies"):
                values = payload.get(section) if isinstance(payload, dict) else None
                if isinstance(values, dict):
                    names.extend(str(name) for name in values.keys())
            dependencies["node"] = sorted(set(names))[:200]
        except Exception:
            dependencies["node"] = []
    desc_path = skill_root / "DESCRIPTION"
    if desc_path.exists() and desc_path.is_file() and desc_path.stat().st_size <= MAX_SKILL_FILE_BYTES:
        text = desc_path.read_text(encoding="utf-8", errors="replace")
        r_deps: list[str] = []
        for key in ("Depends", "Imports", "Suggests"):
            match = re.search(rf"(?mis)^\s*{key}\s*:\s*(.+?)(?:\n\S|\Z)", text)
            if not match:
                continue
            chunk = re.sub(r"\s+", " ", match.group(1))
            for part in chunk.split(","):
                name = re.sub(r"\s*\(.+?\)", "", part).strip()
                if name and name != "R":
                    r_deps.append(name)
        dependencies["r"] = sorted(set(r_deps))[:200]
    return {key: value for key, value in dependencies.items() if value}


def save_agent_skill_markdown_for_worker(
    *,
    worker_id: int,
    skill_markdown: str,
    skill_name: str | None = None,
    source_payload: dict[str, Any] | None = None,
    package_root: str | None = None,
) -> dict[str, Any]:
    raw_markdown = str(skill_markdown or "").strip()
    if not raw_markdown:
        return {"ok": False, "msg": "SKILL.md content is required"}
    if _byte_len(raw_markdown) > MAX_SKILL_FILE_BYTES:
        return {"ok": False, "msg": "SKILL.md content exceeds safe import size limit"}
    frontmatter, body = _split_skill_md(raw_markdown)
    base_name = str(skill_name or frontmatter.get("name") or "worker-skill").strip()
    source_doc = source_payload or {"kind": "manual_skill_md", "original_format": "agentskill"}
    skill_id = _unique_worker_skill_id(
        worker_id=worker_id,
        base_skill_id=_slugify_skill_id(base_name),
        source_doc=source_doc,
        raw_markdown=raw_markdown,
    )
    description = str(frontmatter.get("description") or "AgentSkill-compatible worker skill.").strip()
    record = save_worker_local_skill(
        worker_id=int(worker_id or 0),
        skill_id=skill_id,
        display_name=base_name[:80],
        description=description,
        prompt_markdown=body or raw_markdown,
        examples_markdown="",
        category=str((source_payload or {}).get("category") or "agentskill"),
        source_payload=source_doc,
    )
    # Preserve the original SKILL.md exactly after save_worker_local_skill creates
    # the derived compatibility files.
    skill_dir = Path(str(record.get("skill_dir") or ""))
    if skill_dir:
        try:
            (skill_dir / "SKILL.md").write_text(raw_markdown + "\n", encoding="utf-8")
        except Exception as exc:
            _log_warning("[Worker External Skill] failed to preserve SKILL.md:", exc)
    copied_files: list[str] = []
    if package_root and skill_dir:
        try:
            copied_files = _copy_agent_skill_support_files(Path(package_root), skill_dir)
        except Exception as exc:
            _log_warning("[Worker External Skill] failed to copy package files:", exc)
            return {"ok": False, "msg": f"Failed to copy skill package files: {exc}"}
    dependency_summary = _extract_dependency_summary(Path(package_root)) if package_root else {}
    manifest_path = skill_dir / "syrbio.skill.json" if skill_dir else None
    if manifest_path and manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["original_format"] = "agentskill"
            manifest["support_files"] = copied_files
            manifest["dependencies"] = dependency_summary
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            record["manifest"] = manifest
        except Exception as exc:
            _log_warning("[Worker External Skill] failed to update manifest:", exc)
    record["ok"] = True
    record["copied_files"] = copied_files
    record["dependencies"] = dependency_summary
    return record


def import_clawhub_skill_for_worker(
    *,
    worker_id: int,
    slug: str,
    version: str | None = None,
    tag: str | None = "latest",
    base_url: str | None = None,
    skill_name: str | None = None,
) -> dict[str, Any]:
    clean_slug = parse_clawhub_skill_ref(slug)
    if int(worker_id or 0) <= 0:
        return {"ok": False, "msg": "worker_id is required"}
    if not clean_slug:
        return {"ok": False, "msg": "ClawHub skill slug is required"}
    try:
        root_url = _validated_clawhub_root_url(base_url)
    except ValueError as exc:
        return {"ok": False, "msg": str(exc)}
    download_slug = clean_slug.rsplit("/", 1)[-1]
    query = {"slug": download_slug}
    if version:
        query["version"] = str(version).strip()
    elif tag:
        query["tag"] = str(tag).strip()
    download_url = root_url + "/api/v1/download?" + urllib.parse.urlencode(query)
    tmp_dir = Path(tempfile.mkdtemp(prefix="syrbio_clawhub_skill_"))
    try:
        zip_path = tmp_dir / f"{_slugify_skill_id(download_slug)}.zip"
        req = urllib.request.Request(download_url, headers={"User-Agent": "syrBioGPT-WorkerSkillImporter/1.0"})
        with _CLAWHUB_OPENER.open(req, timeout=60) as resp:
            final_root = _url_origin(resp.geturl())
            if not _is_public_clawhub_url(final_root):
                return {"ok": False, "msg": "ClawHub download redirected to an untrusted host"}
            raw = resp.read(MAX_SKILL_ARCHIVE_BYTES + 1)
        if len(raw) > MAX_SKILL_ARCHIVE_BYTES:
            return {"ok": False, "msg": "ClawHub skill archive exceeds safe import size limit"}
        zip_path.write_bytes(raw)
        sha256_hex = hashlib.sha256(raw).hexdigest()
        extract_dir = tmp_dir / "extract"
        extract_dir.mkdir(parents=True, exist_ok=True)
        _safe_extract_zip(zip_path, extract_dir)
        skill_root = _find_skill_root(extract_dir)
        if skill_root is None:
            return {"ok": False, "msg": "Downloaded ClawHub archive does not contain SKILL.md"}
        skill_markdown = (skill_root / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        source_payload = {
            "kind": "clawhub_skill",
            "source_type": "clawhub",
            "registry": "clawhub",
            "slug": clean_slug,
            "download_slug": download_slug,
            "version": str(version or "").strip() or None,
            "tag": (str(tag or "").strip() or None) if not version else None,
            "download_url": download_url,
            "checksum": sha256_hex,
            "original_format": "agentskill",
        }
        record = save_agent_skill_markdown_for_worker(
            worker_id=worker_id,
            skill_markdown=skill_markdown,
            skill_name=skill_name,
            source_payload=source_payload,
            package_root=str(skill_root),
        )
        if isinstance(record, dict) and record.get("ok"):
            record["sha256"] = sha256_hex
            record["slug"] = clean_slug
        return record
    except Exception as exc:
        _log_warning("[Worker External Skill] ClawHub import failed:", exc)
        return {"ok": False, "msg": f"ClawHub import failed: {exc}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
