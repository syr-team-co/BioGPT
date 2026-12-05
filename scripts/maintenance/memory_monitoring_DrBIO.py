import chromadb
from chromadb.config import Settings
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = PROJECT_ROOT / "chroma_db"

client = chromadb.PersistentClient(
    path=str(DB_PATH),
    settings=Settings(anonymized_telemetry=False)
)

col = client.get_collection("dr_bio_memory")

print("===== 所有长期记忆 =====")
items = col.get(include=["documents", "metadatas"])

for i, (doc, meta) in enumerate(zip(items["documents"], items["metadatas"])):
    print(f"\n---- Memory #{i+1} ----")
    print("project_path:", meta.get("project_path"))
    print("timestamp:", meta.get("timestamp"))
    print("content:\n", doc)
