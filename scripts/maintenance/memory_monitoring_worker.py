import chromadb
from chromadb.config import Settings
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = PROJECT_ROOT / "instance" / "worker_memory_db"

# 1. 连接到 Worker 的持久化数据库
# 根据 backend/services/worker/worker_memory_service.py，路径在 instance/worker_memory_db
client = chromadb.PersistentClient(
    path=str(DB_PATH),
    settings=Settings(anonymized_telemetry=False)
)

# 2. 获取集合
# 注意：集合名称是 "worker_experiences"
try:
    col = client.get_collection("worker_experiences")
    count = col.count()
    print(f"===== Worker 长期经验记忆库 (Total: {count}) =====")

    # 3. 拉取所有数据（包含文档内容和元数据）
    items = col.get(include=["documents", "metadatas"])

    if count == 0:
        print("记忆库为空。")
    else:
        for i, (doc, meta) in enumerate(zip(items["documents"], items["metadatas"])):
            print(f"\n---- Experience #{i+1} ----")
            print(f"Worker     : {meta.get('worker_name', 'Unknown')}")
            print(f"Type       : {meta.get('type', 'Unknown')}")
            print(f"Project    : {meta.get('project_path', 'Global')}")
            print(f"Timestamp  : {meta.get('timestamp')}")
            print(f"Content    :\n{doc}")
            print("-" * 30)

except Exception as e:
    print(f"读取数据库时发生错误: {e}")
    print("提示：请确保你是在项目根目录下运行此脚本，并且 ./instance/worker_memory_db 文件夹存在。")
