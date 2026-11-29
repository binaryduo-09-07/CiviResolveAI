# CivicResolve API

FastAPI + SQLAlchemy + SQLite. Tables are initialized on startup, with a small additive SQLite schema migration hook. Seed/demo data and the local AI knowledge documents are initialized automatically. For the complete application, start both backend and frontend together from the repository root with `./start.sh`.

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Set JWT_SECRET and optionally GEMINI_API_KEY in .env
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000 --env-file .env
```

API docs: http://localhost:8000/docs. Leave `GEMINI_API_KEY` empty for deterministic offline fallback. The centralized AI engine defaults to `gemini-4-hydrogen`; set `GEMINI_MODEL` to change it. Optional Sentence Transformers and FAISS support is in `requirements-ai-vectors.txt`.

Run tests with `pip install -r requirements-dev.txt && .venv/bin/pytest -q`.
