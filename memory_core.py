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

    def add_memory(self, content: str, project_path: str, metadata: dict = None):
        """
        写入记忆，增加了 project_path 参数以实现项目隔离
        """
        if not content or len(content.strip()) < 5:
            return

        mem_id = f"mem_{int(datetime.now().timestamp())}_{hash(content)}"
        
        if metadata is None:
            metadata = {}
        metadata['timestamp'] = datetime.now().isoformat()
        # [修改点] 强制记录项目路径
        metadata['project_path'] = project_path if project_path else "global"

        self.collection.add(
            documents=[content],
            metadatas=[metadata],
            ids=[mem_id]
        )
        print(f"--- [Memory] Added to {metadata['project_path']}: {content[:30]}... ---")

    def search_memory(self, query: str, project_path: str, n_results=3):
        """
        检索记忆，增加了 project_path 参数进行过滤
        """
        # [修改点] 增加 where 过滤条件
        where_filter = {"project_path": project_path} if project_path else None

        results = self.collection.query(
            query_texts=[query],
            n_results=n_results,
            where=where_filter 
        )
        
        memories = []
        if results['documents']:
            for i, doc in enumerate(results['documents'][0]):
                meta = results['metadatas'][0][i]
                memories.append({
                    "content": doc,
                    "metadata": meta,
                    "distance": results['distances'][0][i] if results['distances'] else 0
                })
        
        return memories
    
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

    def clear_memory(self):
        self.client.delete_collection("dr_bio_memory")
        self.init_db()

memory_manager = None

def get_memory_manager():
    global memory_manager
    if memory_manager is None:
        memory_manager = MemoryManager()
    return memory_manager
