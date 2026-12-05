# init_db.py
from backend.app_factory import create_app
from backend.extensions import db

# 必须显式导入这个模型，SQLAlchemy 才能发现它
from backend.models import ProjectPlanModel

app = create_app()

print("正在连接数据库...")

with app.app_context():
    # 这行代码会检查所有继承自 db.Model 的类
    # 如果数据库里没有对应的表，就会自动创建
    db.create_all()
    print("✅ 成功！'project_plans' 表已创建。")
