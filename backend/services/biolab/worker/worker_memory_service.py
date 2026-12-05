from __future__ import annotations

import datetime
import os
import uuid
from pathlib import Path

from app_config import CONFIG
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.openai_client_service import create_openai_client, resolve_openai_route

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

try:
    import chromadb  # type: ignore
    from chromadb.config import Settings  # type: ignore
    from chromadb.utils import embedding_functions  # type: ignore
    _CHROMA_IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - environment dependent
    chromadb = None  # type: ignore
    Settings = None  # type: ignore
    embedding_functions = None  # type: ignore
    _CHROMA_IMPORT_ERROR = e

try:
    from openai import OpenAI
    _OPENAI_IMPORT_ERROR = None
except Exception as e:  # pragma: no cover - environment dependent
    OpenAI = None  # type: ignore
    _OPENAI_IMPORT_ERROR = e

logger = get_logger(__name__)
PROJECT_ROOT = str(Path(__file__).resolve().parents[4])
DEFAULT_WORKER_MEMORY_DB = os.path.join(PROJECT_ROOT, "instance", "worker_memory_db")

_openai_client = None
_COLLECTION_UNSET = object()


def log_info(*parts) -> None:
    logger.info(to_log_message(*parts))


def log_warning(*parts) -> None:
    logger.warning(to_log_message(*parts))


def _get_openai_client():
    """Lazy-init OpenAI client without failing module import."""
    global _openai_client
    if _openai_client is None:
        if OpenAI is None:
            raise RuntimeError(f"openai package unavailable: {_OPENAI_IMPORT_ERROR}")
        llm_route = resolve_openai_route("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"))
        if not llm_route.get("has_api_key"):
            raise RuntimeError("AI provider for worker is not configured with an API key.")
        _openai_client = create_openai_client(role="worker")
    return _openai_client


if embedding_functions is not None:
    class OpenAIEmbeddingFunction(embedding_functions.EmbeddingFunction):
        def __call__(self, input: list[str]) -> list[list[float]]:
            client = _get_openai_client()
            response = client.embeddings.create(
                model="text-embedding-3-small",
                input=input,
            )
            return [data.embedding for data in response.data]
else:
    class OpenAIEmbeddingFunction:  # type: ignore[no-redef]
        def __call__(self, input: list[str]) -> list[list[float]]:
            raise RuntimeError(f"chromadb embedding_functions unavailable: {_CHROMA_IMPORT_ERROR}")


class WorkerMemory:
    def __init__(self, db_path: str = DEFAULT_WORKER_MEMORY_DB):
        self.db_path = db_path
        self.collection = None
        self.instance_collection = None
        self.disabled_reason = None

        if chromadb is None or embedding_functions is None:
            self.disabled_reason = f"chromadb unavailable: {_CHROMA_IMPORT_ERROR}"
            log_warning("[WorkerMemory] Disabled:", self.disabled_reason)
            return

        try:
            chroma_host = os.getenv("CHROMA_HOST")
            chroma_port = os.getenv("CHROMA_PORT", "8000")
            if chroma_host:
                self.chroma_client = chromadb.HttpClient(host=chroma_host, port=chroma_port)
                log_info(
                    "[WorkerMemory] Connected to Chroma Server at",
                    f"{chroma_host}:{chroma_port}",
                )
            else:
                log_warning(
                    "[WorkerMemory] Using local SQLite. NOT recommended for multi-worker production!"
                )
                if Settings is not None:
                    self.chroma_client = chromadb.PersistentClient(
                        path=db_path,
                        settings=Settings(anonymized_telemetry=False),
                    )
                else:
                    self.chroma_client = chromadb.PersistentClient(path=db_path)
            self.openai_ef = OpenAIEmbeddingFunction()
            self.collection = self.chroma_client.get_or_create_collection(
                name="worker_experiences",
                embedding_function=self.openai_ef,
            )
            self.instance_collection = self.chroma_client.get_or_create_collection(
                name="specialist_instance_experiences",
                embedding_function=self.openai_ef,
            )
            log_info("[WorkerMemory] Ready:", db_path)
        except Exception as e:
            self.disabled_reason = str(e)
            self.collection = None
            self.instance_collection = None
            log_warning("[WorkerMemory] Init failed; memory features disabled:", e)

    def _enabled(self, collection=_COLLECTION_UNSET) -> bool:
        target = self.collection if collection is _COLLECTION_UNSET else collection
        if target is None:
            if self.disabled_reason:
                log_warning("[WorkerMemory] Skip: disabled.", self.disabled_reason)
            return False
        return True

    def memorize(
        self,
        worker_name,
        project_path,
        interaction_type,
        content,
        *,
        specialist_instance_id=None,
        specialist_profile_id=None,
    ):
        if not content:
            return
        clean_instance_id = str(specialist_instance_id or "").strip()
        target_collection = self.instance_collection if clean_instance_id else self.collection
        if not self._enabled(target_collection):
            return

        metadata = {
            "timestamp": datetime.datetime.now().isoformat(),
            "worker_name": worker_name,
            "project_path": project_path if project_path else "global",
            "type": interaction_type,
        }
        if clean_instance_id:
            metadata["specialist_instance_id"] = clean_instance_id
            clean_profile_id = str(specialist_profile_id or "").strip()
            if clean_profile_id:
                metadata["specialist_profile_id"] = clean_profile_id

        try:
            target_collection.add(
                documents=[content],
                metadatas=[metadata],
                ids=[str(uuid.uuid4())],
            )
        except Exception as e:
            log_warning("[WorkerMemory] Memorize failed; skipping:", e)
            return

        log_info(
            "[WorkerMemory] SAVE:",
            f"type={interaction_type}",
            f"worker={worker_name}",
            f"project={metadata['project_path']}",
            f"instance={clean_instance_id or 'legacy'}",
        )

    def recall(
        self,
        query_text,
        worker_name=None,
        project_path=None,
        n_results=3,
        *,
        specialist_instance_id=None,
        specialist_profile_id=None,
    ):
        clean_instance_id = str(specialist_instance_id or "").strip()
        target_collection = self.instance_collection if clean_instance_id else self.collection
        if not self._enabled(target_collection):
            return ""

        conditions = []
        if worker_name:
            conditions.append({"worker_name": worker_name})
        if project_path:
            conditions.append({"project_path": project_path})
        if clean_instance_id:
            conditions.append({"specialist_instance_id": clean_instance_id})
        clean_profile_id = str(specialist_profile_id or "").strip()
        if clean_instance_id and clean_profile_id:
            conditions.append({"specialist_profile_id": clean_profile_id})

        if len(conditions) > 1:
            where_filter = {"$and": conditions}
        elif len(conditions) == 1:
            where_filter = conditions[0]
        else:
            where_filter = None

        try:
            results = target_collection.query(
                query_texts=[query_text],
                n_results=n_results,
                where=where_filter,
            )
        except Exception as e:
            log_warning("[WorkerMemory] Recall failed; returning empty:", e)
            return ""

        memories = []
        found_count = 0
        if results.get("documents"):
            docs = results["documents"][0]
            metas = results.get("metadatas", [[]])[0]
            found_count = len(docs)
            for i, doc in enumerate(docs):
                meta = metas[i] if i < len(metas) else {}
                timestamp = meta.get("timestamp", "unknown-time")
                memory_type = meta.get("type", "unknown")
                memories.append(f"[{timestamp}] {memory_type}: {doc}")

        if found_count > 0:
            log_info(
                "[WorkerMemory] RECALL:",
                f"found={found_count}",
                f"worker={worker_name}",
                f"project={project_path}",
                f"instance={clean_instance_id or 'legacy'}",
            )
        else:
            log_info(
                "[WorkerMemory] RECALL: no relevant memories.",
                f"worker={worker_name}",
                f"project={project_path}",
                f"instance={clean_instance_id or 'legacy'}",
            )

        return "\n".join(memories)


worker_memory = WorkerMemory()
