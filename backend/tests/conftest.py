import sys
from pathlib import Path
import os
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Importing app.main creates the SQLAlchemy engine, so select an isolated database
# before test modules import the application. Never let tests mutate demo data.
test_root = Path(tempfile.gettempdir()) / f"civicresolve-tests-{os.getpid()}"
test_root.mkdir(parents=True, exist_ok=True)
test_db = test_root / "civicresolve.db"
test_db.unlink(missing_ok=True)
os.environ["CIVIC_DATABASE_PATH"] = str(test_db)
os.environ["CIVIC_UPLOAD_DIR"] = str(test_root / "uploads")
os.environ["CIVIC_DEMO_MODE"] = "true"
