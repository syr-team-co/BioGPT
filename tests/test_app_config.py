from app_config import AppConfig


def test_sqlalchemy_uri_with_password():
    cfg = AppConfig.from_env(
        {
            "MYSQL_DRIVER": "mysql+pymysql",
            "MYSQL_HOST": "db.local",
            "MYSQL_PORT": "3307",
            "MYSQL_USER": "demo",
            "MYSQL_PASSWORD": "secret",
            "MYSQL_DATABASE": "biogpt",
        }
    )
    assert cfg.sqlalchemy_database_uri == "mysql+pymysql://demo:secret@db.local:3307/biogpt"


def test_sqlalchemy_uri_without_password():
    cfg = AppConfig.from_env(
        {
            "MYSQL_DRIVER": "mysql+pymysql",
            "MYSQL_HOST": "127.0.0.1",
            "MYSQL_PORT": "3306",
            "MYSQL_USER": "demo",
            "MYSQL_PASSWORD": "",
            "MYSQL_DATABASE": "biogpt",
        }
    )
    assert cfg.sqlalchemy_database_uri == "mysql+pymysql://demo@127.0.0.1:3306/biogpt"


def test_cors_csv_split():
    cfg = AppConfig.from_env(
        {
            "CORS_ALLOWED_ORIGINS": "http://a.local, http://b.local ,http://c.local",
        }
    )
    assert cfg.cors_allowed_origins == (
        "http://a.local",
        "http://b.local",
        "http://c.local",
    )
