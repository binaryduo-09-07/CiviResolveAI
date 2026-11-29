from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy import inspect, text, create_engine
from pathlib import Path
import os

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgres://"):]
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgresql://"):]
DB_PATH = Path(os.getenv("CIVIC_DATABASE_PATH", Path(__file__).resolve().parents[1] / "civicresolve.db"))
if DATABASE_URL:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
else:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False}, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
class Base(DeclarativeBase): pass

def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()


def upgrade_schema():
    """Apply tracked additive compatibility migrations for existing local databases."""
    inspector = inspect(engine)
    dialect = engine.dialect.name
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE IF NOT EXISTS civic_schema_migrations (version INTEGER PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"))
        applied = {row[0] for row in connection.execute(text("SELECT version FROM civic_schema_migrations"))}
        migrations = {
            1: [("complaints", "voice_transcript", "TEXT"), ("users", "is_senior", "BOOLEAN NOT NULL DEFAULT FALSE")],
            2: [("complaint_images", "uploaded_by", "INTEGER")],
            3: [("complaints", "voice_language", "VARCHAR(8)"), ("complaints", "translated_text", "TEXT")],
            4: [("jurisdiction_datasets", "verified_by", "INTEGER"), ("jurisdiction_datasets", "verified_at", "DATETIME")],
        }
        for version, changes in migrations.items():
            if version in applied:
                continue
            inspector = inspect(connection)
            for table, column, sql_type in changes:
                if table in inspector.get_table_names() and column not in {item["name"] for item in inspector.get_columns(table)}:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
            connection.execute(text("INSERT INTO civic_schema_migrations (version, applied_at) VALUES (:version, CURRENT_TIMESTAMP)"), {"version": version})
