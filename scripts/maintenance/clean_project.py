import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(str(PROJECT_ROOT))

from app_config import CONFIG

# === 配置数据库连接 ===
# 请替换为您的实际数据库信息
# 格式: mysql+pymysql://用户名:密码@主机:端口/数据库名
DB_URI = CONFIG.sqlalchemy_database_uri

def clear_project_tables():
    # 创建数据库引擎
    engine = create_engine(DB_URI)
    Session = sessionmaker(bind=engine)
    session = Session()

    try:
        print("🚀 Starting to clear tables...")

        # 1. 清空 project_plans 表
        # 使用 TRUNCATE 通常比 DELETE 更快，且会重置自增 ID
        # 如果有外键约束报错，可以改用 DELETE FROM project_plans
        session.execute(text("TRUNCATE TABLE project_plans;"))
        print("✅ Table 'project_plans' cleared.")

        # 2. 清空 project_timeline 表
        session.execute(text("TRUNCATE TABLE project_timeline;"))
        print("✅ Table 'project_timeline' cleared.")

        # 提交事务 (对于 TRUNCATE 来说，某些数据库是隐式提交的，但显式 commit 是个好习惯)
        session.commit()
        print("🎉 All specified tables are empty now.")

    except Exception as e:
        session.rollback()
        print(f"❌ Error occurred: {e}")
        print("💡 Hint: If you see a foreign key constraint error, try using 'DELETE FROM table_name' instead of TRUNCATE.")
        
        # 备选方案：如果 TRUNCATE 失败，尝试 DELETE
        try:
            print("🔄 Attempting DELETE method...")
            session.execute(text("DELETE FROM project_plans;"))
            session.execute(text("DELETE FROM project_timeline;"))
            session.commit()
            print("✅ Tables cleared using DELETE.")
        except Exception as e2:
             print(f"❌ DELETE also failed: {e2}")

    finally:
        session.close()

if __name__ == "__main__":
    clear_project_tables()
