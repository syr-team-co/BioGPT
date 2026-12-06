import os
import chromadb
from chromadb.utils import embedding_functions
from datetime import datetime
from app_config import CONFIG

# 确保 ChromaDB 数据存储在本地
DB_PATH = "./chroma_db"

class MemoryManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(MemoryManager, cls).__new__(cls)
            cls._instance.init_db()
        return cls._instance

    def init_db(self):
        """
        初始化向量数据库
        """
        api_key = (CONFIG.openai_api_key or os.environ.get("OPENAI_API_KEY", "")).strip()
        if not api_key:
            raise RuntimeError("Missing OPENAI_API_KEY for memory embedding initialization.")
        self.embedding_fn = embedding_functions.OpenAIEmbeddingFunction(
            api_key=api_key,
            model_name="text-embedding-3-small"
        )
        self.client = chromadb.PersistentClient(path=DB_PATH)
        self.collection = self.client.get_or_create_collection(
            name="dr_bio_memory",
            embedding_function=self.embedding_fn,
            metadata={"hnsw:space": "cosine"}
        )
        print(f"--- [Memory] ChromaDB Initialized at {DB_PATH} ---")


    
    # === [新增] 删除指定项目的记忆 ===
    def delete_project_memory(self, project_path: str):
        """
        删除指定项目的所有长期记忆
        """
        if not project_path: return
        try:
            # ChromaDB 支持 where 删除
            self.collection.delete(where={"project_path": project_path})
            print(f"--- [Memory] Deleted all memories for project: {project_path} ---")
        except Exception as e:
            print(f"--- [Memory] Delete failed: {str(e)} ---")


memory_manager = None

def get_memory_manager():
    global memory_manager
    if memory_manager is None:
        memory_manager = MemoryManager()
    return memory_manager
