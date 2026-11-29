"""Destructively reset local CivicResolve demo data and uploaded files.

Run only after stopping the API. The app will recreate fictional seed records on
the next startup. This command intentionally refuses production mode and paths
outside the backend directory.
"""
import argparse
import os
from pathlib import Path
import shutil
import sys


BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DB = BACKEND_DIR / "civicresolve.db"
DEFAULT_UPLOADS = BACKEND_DIR / "uploads"


def inside_backend(path: Path) -> bool:
    try:
        path.relative_to(BACKEND_DIR)
        return path != BACKEND_DIR
    except ValueError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset local CivicResolve demo records and uploads.")
    parser.add_argument("--confirm", action="store_true", help="Perform the destructive reset")
    args = parser.parse_args()

    if os.getenv("CIVIC_ENVIRONMENT", "development").lower() == "production":
        parser.error("refusing to reset while CIVIC_ENVIRONMENT=production")

    db_path = Path(os.getenv("CIVIC_DATABASE_PATH", DEFAULT_DB)).expanduser().resolve()
    uploads_path = Path(os.getenv("CIVIC_UPLOAD_DIR", DEFAULT_UPLOADS)).expanduser().resolve()
    if (not inside_backend(db_path) or db_path.parent != BACKEND_DIR
            or db_path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}):
        parser.error("database path must be a SQLite file directly inside backend/")
    if uploads_path != DEFAULT_UPLOADS:
        parser.error("upload directory must be backend/uploads for this reset command")

    targets = [db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm"), uploads_path]
    print("The following local demo data will be removed:")
    for target in targets:
        print(f"  {target}")
    if not args.confirm:
        print("Dry run only. Stop the API, then rerun with --confirm to reset.")
        return 0

    for target in targets[:3]:
        target.unlink(missing_ok=True)
    if uploads_path.exists():
        shutil.rmtree(uploads_path)
    uploads_path.mkdir(parents=True, exist_ok=True)
    print("Demo data cleared. Restart the backend to recreate the fictional seed dataset.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
