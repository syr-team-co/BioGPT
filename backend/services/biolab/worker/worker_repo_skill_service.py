from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from app_config import CONFIG
from backend.services.biolab.worker.worker_registry_service import (
    find_worker_local_skill_by_repo_url,
    save_worker_local_skill,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.openai_client_service import resolve_openai_route
from backend.services.shared.user_settings_service import get_worker_repo_skill_defaults_settings

logger = get_logger(__name__)


def log_info(*parts: Any) -> None:
    logger.info(to_log_message(*parts))


def log_warning(*parts: Any) -> None:
    logger.warning(to_log_message(*parts))


_GITHUB_REPO_RE = re.compile(
    r"^(?:https?://github\.com/|git@github\.com:)(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?(?:/|$)"
)


def _slugify(text: Any, fallback: str = "repo-skill") -> str:
    value = re.sub(r"[^a-z0-9]+", "-", str(text or "").strip().lower()).strip("-")
    return value[:64] or fallback


def _unique_refs(*refs: Any) -> list[str]:
    out: list[str] = []
    for ref in refs:
        value = str(ref or "").strip()
        if value and value not in out:
            out.append(value)
    return out


def _read_text(path: Path, limit: int = 8000) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""
    except Exception:
        return ""
    text = text.strip()
    return text[:limit]


def _github_repo_parts(repo_url: str) -> dict[str, str] | None:
    raw = str(repo_url or "").strip()
    if not raw:
        return None
    normalized = raw.replace("\\", "/")
    match = _GITHUB_REPO_RE.match(normalized)
    if not match:
        return None
    owner = str(match.group("owner") or "").strip()
    repo = str(match.group("repo") or "").strip()
    if not owner or not repo:
        return None
    suffix = normalized[match.end() :].strip("/")
    ref = ""
    ref_candidates: list[str] = []
    if suffix.startswith("tree/"):
        tail = suffix[len("tree/") :]
        parts = [part.strip() for part in tail.split("/") if part.strip()]
        ref_candidates = ["/".join(parts[:idx]) for idx in range(len(parts), 0, -1)]
        ref = ref_candidates[0] if ref_candidates else ""
    elif suffix.startswith("blob/"):
        tail = suffix[len("blob/") :]
        parts = [part.strip() for part in tail.split("/") if part.strip()]
        ref_candidates = ["/".join(parts[:idx]) for idx in range(len(parts), 0, -1)]
        ref = ref_candidates[0] if ref_candidates else ""
    return {
        "provider": "github",
        "owner": owner,
        "repo": repo.removesuffix(".git"),
        "ref": ref,
        "ref_candidates": ref_candidates,
        "repo_url": f"https://github.com/{owner}/{repo.removesuffix('.git')}",
    }


def _resolve_github_default_branch(owner: str, repo: str) -> str:
    api_url = f"https://api.github.com/repos/{owner}/{repo}"
    req = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": "BioLab-WorkerSkillAgent/1.0",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    branch = str((payload or {}).get("default_branch") or "").strip()
    return branch or "main"


def _extract_archive_root(extract_dir: Path) -> Path:
    dirs = [path for path in extract_dir.iterdir() if path.is_dir()]
    if len(dirs) == 1:
        return dirs[0]
    return extract_dir


def _download_github_archive(*, owner: str, repo: str, ref: str, dest_dir: Path) -> Path:
    archive_url = f"https://github.com/{owner}/{repo}/archive/{ref}.zip"
    req = urllib.request.Request(archive_url, headers={"User-Agent": "BioLab-WorkerSkillAgent/1.0"})
    zip_path = dest_dir / "repo.zip"
    with urllib.request.urlopen(req, timeout=60) as resp, open(zip_path, "wb") as fh:
        fh.write(resp.read())
    extract_dir = dest_dir / "repo"
    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)
    return _extract_archive_root(extract_dir)


def _clone_repo(*, repo_url: str, ref: str, dest_dir: Path) -> Path | None:
    if shutil.which("git") is None:
        return None
    target_dir = dest_dir / "repo"
    cmd = ["git", "clone", "--depth", "1"]
    if ref:
        cmd.extend(["--branch", ref])
    cmd.extend([repo_url, str(target_dir)])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    except Exception as exc:
        log_warning("[Worker Repo Skill] git clone failed:", exc)
        return None
    if proc.returncode != 0:
        log_warning("[Worker Repo Skill] git clone returned non-zero:", proc.stderr[-500:])
        return None
    return target_dir


def fetch_repo_snapshot(repo_url: str) -> dict[str, Any]:
    parts = _github_repo_parts(repo_url)
    if not parts:
        return {"ok": False, "msg": "Only GitHub repository URLs are supported right now."}

    owner = parts["owner"]
    repo = parts["repo"]
    requested_ref = parts.get("ref") or ""
    requested_ref_candidates = [str(item).strip() for item in (parts.get("ref_candidates") or []) if str(item).strip()]
    try:
        resolved_ref = requested_ref or _resolve_github_default_branch(owner, repo)
        candidate_refs = _unique_refs(resolved_ref, requested_ref, *requested_ref_candidates)
    except Exception as exc:
        log_warning("[Worker Repo Skill] resolve default branch failed:", exc)
        resolved_ref = requested_ref or "main"
        candidate_refs = _unique_refs(requested_ref, *requested_ref_candidates, "main", "master")

    tmp_dir = Path(tempfile.mkdtemp(prefix="biolab_repo_skill_"))
    repo_dir: Path | None = None
    try:
        used_ref = ""
        for candidate_ref in candidate_refs:
            repo_dir = _clone_repo(repo_url=parts["repo_url"], ref=candidate_ref, dest_dir=tmp_dir)
            if repo_dir is None:
                try:
                    repo_dir = _download_github_archive(owner=owner, repo=repo, ref=candidate_ref, dest_dir=tmp_dir)
                except Exception:
                    repo_dir = None
            if repo_dir is not None:
                used_ref = candidate_ref
                break
        if repo_dir is None:
            raise RuntimeError("Unable to fetch repository archive or clone for candidate refs.")

        manifest: list[str] = []
        for path in sorted(repo_dir.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(repo_dir).as_posix()
            if rel.startswith(".git/") or "/.git/" in rel:
                continue
            if rel.startswith("node_modules/") or "/node_modules/" in rel:
                continue
            manifest.append(rel)
            if len(manifest) >= 80:
                break

        readme_path = next((p for p in sorted(repo_dir.glob("README*")) if p.is_file()), None)
        pyproject_path = repo_dir / "pyproject.toml"
        setup_path = repo_dir / "setup.py"
        requirements_path = repo_dir / "requirements.txt"
        description_path = repo_dir / "DESCRIPTION"
        namespace_path = repo_dir / "NAMESPACE"

        docs_texts: list[str] = []
        for doc_path in sorted(repo_dir.rglob("*.md")):
            rel = doc_path.relative_to(repo_dir).as_posix()
            if readme_path and doc_path == readme_path:
                continue
            if not (rel.startswith("docs/") or rel.startswith("examples/") or rel.startswith("vignettes/")):
                continue
            snippet = _read_text(doc_path, limit=3000)
            if not snippet:
                continue
            docs_texts.append(f"## {rel}\n{snippet}")
            if len(docs_texts) >= 3:
                break

        readme_text = _read_text(readme_path, limit=12000) if readme_path else ""
        metadata_text_parts: list[str] = []
        for candidate in (pyproject_path, setup_path, requirements_path, description_path, namespace_path):
            if candidate.exists() and candidate.is_file():
                snippet = _read_text(candidate, limit=5000)
                if snippet:
                    metadata_text_parts.append(f"## {candidate.name}\n{snippet}")
        metadata_text = "\n\n".join(metadata_text_parts)[:12000]

        inferred_language = "python"
        if description_path.exists() or namespace_path.exists() or any(path.suffix.lower() == ".r" for path in repo_dir.rglob("*.R")):
            inferred_language = "r"
        if pyproject_path.exists() or setup_path.exists():
            inferred_language = "python"

        inferred_package_name = repo
        pyproject_text = pyproject_path.read_text(encoding="utf-8", errors="replace") if pyproject_path.exists() else ""
        match = re.search(r'(?m)^\s*name\s*=\s*["\']([^"\']+)["\']', pyproject_text)
        if match:
            inferred_package_name = str(match.group(1) or inferred_package_name).strip()
        elif description_path.exists():
            desc_text = description_path.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"(?mi)^\s*Package\s*:\s*([A-Za-z0-9_.-]+)\s*$", desc_text)
            if match:
                inferred_package_name = str(match.group(1) or inferred_package_name).strip()

        return {
            "ok": True,
            "repo_url": parts["repo_url"],
            "owner": owner,
            "repo": repo,
            "ref": used_ref or resolved_ref,
            "language_hint": inferred_language,
            "package_name_hint": inferred_package_name,
            "manifest": manifest,
            "readme_text": readme_text,
            "metadata_text": metadata_text,
            "docs_text": "\n\n".join(docs_texts)[:12000],
        }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "msg": f"Repository fetch failed: HTTP {exc.code}"}
    except Exception as exc:
        log_warning("[Worker Repo Skill] fetch repo snapshot failed:", exc)
        return {"ok": False, "msg": f"Repository fetch failed: {exc}"}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def resolve_repo_install_spec(repo_url: str) -> dict[str, Any]:
    parts = _github_repo_parts(repo_url)
    if not parts:
        return {"ok": False, "msg": "Only GitHub repository URLs are supported right now."}
    owner = parts["owner"]
    repo = parts["repo"]
    requested_ref = parts.get("ref") or ""
    requested_ref_candidates = [str(item).strip() for item in (parts.get("ref_candidates") or []) if str(item).strip()]
    try:
        resolved_ref = requested_ref or _resolve_github_default_branch(owner, repo)
        fallback_refs = _unique_refs(resolved_ref, requested_ref, *requested_ref_candidates)
    except Exception as exc:
        log_warning("[Worker Repo Skill] resolve install ref failed:", exc)
        resolved_ref = requested_ref or "main"
        fallback_refs = _unique_refs(requested_ref, *requested_ref_candidates, "main", "master")
    return {
        "ok": True,
        "provider": "github",
        "repo_url": parts["repo_url"],
        "owner": owner,
        "repo": repo,
        "ref": resolved_ref,
        "fallback_refs": fallback_refs,
        "python_git_url": f"git+{parts['repo_url']}.git@{resolved_ref}",
        "python_archive_url": f"https://github.com/{owner}/{repo}/archive/{resolved_ref}.zip",
        "r_repo": f"{owner}/{repo}",
    }


def _fallback_skill_payload(*, snapshot: dict[str, Any], skill_name: str | None = None) -> dict[str, Any]:
    cfg = get_worker_repo_skill_defaults_settings()
    package_name = str(snapshot.get("package_name_hint") or snapshot.get("repo") or "repo").strip()
    display_name = str(skill_name or package_name).strip() or package_name
    language_hint = str(snapshot.get("language_hint") or "python").strip().lower() or "python"
    readme_text = str(snapshot.get("readme_text") or "").strip()
    docs_text = str(snapshot.get("docs_text") or "").strip()
    summary_source = readme_text or docs_text or "Repository-derived workflow"
    summary_excerpt = re.sub(r"\s+", " ", summary_source)[:360].strip()
    manifest = snapshot.get("manifest") if isinstance(snapshot.get("manifest"), list) else []
    manifest_preview = "\n".join(f"- {item}" for item in manifest[:12])
    prompt_markdown = (
        f"Use this skill when work depends on the GitHub repository `{snapshot.get('repo_url')}`.\n\n"
        f"- Package/ecosystem: `{package_name}` ({language_hint})\n"
        f"- Repo ref: `{snapshot.get('ref') or 'unknown'}`\n"
        "- Prefer the repository README and examples before inventing APIs.\n"
        "- If the package is not importable in the worker environment, ask the user to install or re-install the repo dependency.\n"
        "- Keep usage grounded in the repository's documented workflow.\n\n"
        "Repository summary:\n"
        f"{summary_excerpt}\n\n"
        "Relevant files:\n"
        f"{manifest_preview or '- README not available'}"
    )
    examples_markdown = (
        f"- `Use the {package_name} repo workflow for this task and explain the entrypoint first.`\n"
        f"- `Apply the {package_name} package conventions from the GitHub skill before writing code.`"
    )
    return {
        "display_name": display_name[:80],
        "description": f"Repo-derived skill for {package_name} from GitHub.".strip()[: int(cfg.get("description_max_chars") or 160)],
        "prompt_markdown": prompt_markdown.strip()[: int(cfg.get("prompt_markdown_max_chars") or 8000)],
        "examples_markdown": examples_markdown.strip()[: int(cfg.get("examples_markdown_max_chars") or 4000)],
        "language_hint": language_hint,
        "package_name": package_name,
    }


def _synthesize_skill_with_llm(*, snapshot: dict[str, Any], skill_name: str | None = None) -> dict[str, Any] | None:
    cfg = get_worker_repo_skill_defaults_settings()
    try:
        llm_route = resolve_openai_route("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"))
    except Exception as exc:
        log_warning("[Worker Repo Skill] route unavailable:", exc)
        return None
    if not llm_route.get("has_api_key"):
        return None
    model_name = str(llm_route.get("model") or CONFIG.openai_model_worker or "gpt-5-mini").strip() or "gpt-5-mini"
    client = llm_route["client"]
    repo_url = str(snapshot.get("repo_url") or "").strip()
    prompt = (
        "Convert the following GitHub repository context into a concise worker-private reusable skill.\n"
        "Return strict JSON with keys: display_name, description, prompt_markdown, examples_markdown, language_hint, package_name.\n"
        "Constraints:\n"
        "- display_name <= 80 chars\n"
        "- description <= 160 chars\n"
        "- prompt_markdown: 6-12 short bullet lines, focused on when to use, how to use, and constraints\n"
        "- examples_markdown: 2-4 short bullet examples\n"
        "- Do not invent unsupported APIs. If uncertain, say the repo docs should be checked.\n"
        f"- Preferred skill display name: {skill_name or snapshot.get('package_name_hint') or snapshot.get('repo')}\n\n"
        f"Repo URL: {repo_url}\n"
        f"Repo ref: {snapshot.get('ref')}\n"
        f"Language hint: {snapshot.get('language_hint')}\n"
        f"Package name hint: {snapshot.get('package_name_hint')}\n\n"
        "Repository file manifest:\n"
        + "\n".join(f"- {item}" for item in (snapshot.get("manifest") or [])[:60])
        + "\n\nREADME excerpt:\n"
        + str(snapshot.get("readme_text") or "")[:12000]
        + "\n\nMetadata excerpt:\n"
        + str(snapshot.get("metadata_text") or "")[:8000]
        + "\n\nDocs excerpt:\n"
        + str(snapshot.get("docs_text") or "")[:8000]
    )
    try:
        completion = client.chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": "You write concise worker skill playbooks as strict JSON."},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
        )
        content = str(((completion.choices or [None])[0].message.content if completion and completion.choices else "") or "").strip()
        payload = json.loads(content)
        if not isinstance(payload, dict):
            return None
        return {
            "display_name": str(payload.get("display_name") or "").strip()[:80],
            "description": str(payload.get("description") or "").strip()[: int(cfg.get("description_max_chars") or 160)],
            "prompt_markdown": str(payload.get("prompt_markdown") or "").strip()[: int(cfg.get("prompt_markdown_max_chars") or 8000)],
            "examples_markdown": str(payload.get("examples_markdown") or "").strip()[: int(cfg.get("examples_markdown_max_chars") or 4000)],
            "language_hint": str(payload.get("language_hint") or "").strip().lower()[:32],
            "package_name": str(payload.get("package_name") or "").strip()[:128],
        }
    except Exception as exc:
        log_warning("[Worker Repo Skill] LLM synthesis failed:", exc)
        return None


def ingest_repo_as_worker_skill(
    *,
    worker_id: int,
    repo_url: str,
    skill_name: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    safe_worker_id = int(worker_id or 0)
    clean_repo_url = str(repo_url or "").strip()
    if safe_worker_id <= 0:
        return {"ok": False, "msg": "worker_id is required"}
    if not clean_repo_url:
        return {"ok": False, "msg": "repo_url is required"}

    snapshot = fetch_repo_snapshot(clean_repo_url)
    if not bool(snapshot.get("ok")):
        return snapshot

    existing = find_worker_local_skill_by_repo_url(safe_worker_id, str(snapshot.get("repo_url") or clean_repo_url))
    generated = _synthesize_skill_with_llm(snapshot=snapshot, skill_name=skill_name) or _fallback_skill_payload(snapshot=snapshot, skill_name=skill_name)

    base_name = str(skill_name or generated.get("package_name") or snapshot.get("repo") or "repo-skill").strip()
    skill_id = (
        str(existing.get("id") or "").strip()
        if isinstance(existing, dict) and str(existing.get("id") or "").strip()
        else f"{_slugify(base_name)}-{hashlib.sha1(str(snapshot.get('repo_url') or clean_repo_url).encode('utf-8', errors='ignore')).hexdigest()[:6]}"
    )
    record = save_worker_local_skill(
        worker_id=safe_worker_id,
        skill_id=skill_id,
        display_name=str(generated.get("display_name") or base_name),
        description=str(generated.get("description") or ""),
        prompt_markdown=str(generated.get("prompt_markdown") or ""),
        examples_markdown=str(generated.get("examples_markdown") or ""),
        category="repo",
        source_payload={
            "kind": "github_repo",
            "repo_url": str(snapshot.get("repo_url") or clean_repo_url),
            "owner": snapshot.get("owner"),
            "repo": snapshot.get("repo"),
            "ref": snapshot.get("ref"),
            "language_hint": generated.get("language_hint") or snapshot.get("language_hint"),
            "package_name": generated.get("package_name") or snapshot.get("package_name_hint"),
            "reason": str(reason or "").strip() or None,
        },
    )
    return {
        "ok": True,
        "worker_id": safe_worker_id,
        "skill_id": record.get("id"),
        "display_name": record.get("display_name"),
        "description": record.get("description"),
        "repo_url": str(snapshot.get("repo_url") or clean_repo_url),
        "ref": snapshot.get("ref"),
        "skill_dir": record.get("skill_dir"),
        "updated_existing": bool(existing),
    }
