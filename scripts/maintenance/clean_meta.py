import sys
import os
from pathlib import Path

# 确保能找到 app.py
PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(str(PROJECT_ROOT))

from backend.app_factory import create_app
from backend.extensions import db
from backend.models import MetaTextModel

app = create_app()

def clean_old_metatexts():
    """
    清理逻辑：
    1. 找出系统中所有拥有 MetaText 的 file_id。
    2. 对每个 file_id，按照 id 倒序排列（ID越大代表越新）。
    3. 保留第1个，删除剩下的。
    """
    print("🧹 Starting MetaText cleanup...")
    
    deleted_count = 0
    kept_count = 0

    with app.app_context():
        # 1. 获取所有不重复的 file_id
        # 我们查询 MetaTextModel 中出现过的所有 file_id
        distinct_file_ids = db.session.query(MetaTextModel.file_id).distinct().all()
        # result is a list of tuples like [(1,), (2,), (5,)]
        
        file_ids = [f[0] for f in distinct_file_ids]
        print(f"📂 Found {len(file_ids)} files with MetaText history.")

        for fid in file_ids:
            # 2. 查询该文件的所有 MetaText，按 ID 倒序排列 (最新的在最前)
            all_versions = db.session.query(MetaTextModel)\
                .filter_by(file_id=fid)\
                .order_by(MetaTextModel.id.desc())\
                .all()

            if not all_versions:
                continue

            # 最新的一个 (保留)
            latest = all_versions[0]
            kept_count += 1
            
            # 剩下的 (删除)
            old_versions = all_versions[1:]
            
            if old_versions:
                print(f"   File ID {fid}: Keeping MetaID {latest.id}, deleting {len(old_versions)} old versions...")
                for old in old_versions:
                    db.session.delete(old)
                    deleted_count += 1
            else:
                # print(f"   File ID {fid}: Only one version found (MetaID {latest.id}). Clean.")
                pass

        # 3. 提交更改
        try:
            db.session.commit()
            print("-" * 30)
            print(f"✅ Cleanup Complete!")
            print(f"   - Kept: {kept_count} (Latest versions)")
            print(f"   - Deleted: {deleted_count} (Old versions)")
        except Exception as e:
            db.session.rollback()
            print(f"❌ Error during commit: {e}")

if __name__ == "__main__":
    # 简单的安全确认
    confirm = input("⚠️  This will DELETE all historical MetaText records, keeping only the latest one per file.\nType 'yes' to confirm: ")
    if confirm.lower() == 'yes':
        clean_old_metatexts()
    else:
        print("Operation cancelled.")
