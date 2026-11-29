# CivicResolve AI

CivicResolve AI is a capstone prototype for civic issue reporting and operations. It provides citizen, authority, field staff, and admin workflows, with optional advisory Gemini analysis. It is not a production government service.

## Implemented behavior

- Citizens can submit reports with optional images, manual transcripts, optional audio, and optional coordinates. Location and microphone permissions are requested only after an explicit browser action.
- Audio is stored privately. Transcription and translation use a configurable HTTP provider contract and are disabled unless `CIVIC_EXTERNAL_PROCESSING_ENABLED=true`; failures leave a visible manual-review state. English and Hindi are built in; additional provider language codes can be listed with `CIVIC_ADDITIONAL_LANGUAGES`.
- AI classification, priority, summaries, image observations, and duplicate results are advisory. Duplicate matches are candidates and require human review. Safety phrase flags are precautionary review triggers, not validated risk scores.
- Admins can import GeoJSON jurisdiction boundaries. Each feature must have `properties.name`, `properties.department_code`, and a Polygon or MultiPolygon using WGS84 coordinates. Department codes must already exist. Imported datasets remain inactive until an administrator separately affirms that the source was independently verified; the dataset version, source, importer, verifier, and matched boundaries are recorded. This explicit confirmation is an administrative attestation, not independent validation by the application. No boundary data is bundled. A unique point match is a suggestion; missing, overlapping, or out-of-area coordinates require human review. Human assignment remains an authorized admin/authority action.
- Evidence files are served only to users authorized for the complaint. Local storage is for development; an S3-compatible private storage adapter is available as an optional production dependency.
- Demo accounts and fictional records are created only when `CIVIC_DEMO_MODE=true`. Never enable it in production.

## Local development

Requirements: Python 3.10+, Node.js 20+, and npm.

```bash
./start.sh
```

The launcher starts both the FastAPI backend and Vite frontend in the same terminal, loads `backend/.env`, installs missing local dependencies, and stops both services with Ctrl+C. On first run it creates `backend/.env` from the example. Edit that file before starting if you want to set a private `JWT_SECRET`, enable fictional demo data, or configure Gemini.

Gemini stays in fallback mode without a key and `CIVIC_EXTERNAL_PROCESSING_ENABLED=true`. Enabling external processing can send complaint content to configured providers, so review provider privacy terms first.

Open <http://127.0.0.1:5173>; API docs are at <http://127.0.0.1:8000/docs>.

To use different local ports, run `API_PORT=8001 WEB_PORT=5174 ./start.sh`.

Demo credentials are seeded only in opt-in demo mode and are intended for local demonstration. Do not publish or deploy these shared-password accounts. Rotate any credentials that have been shared outside the local capstone environment.

## Configuration

See `backend/.env.example` for placeholder-only settings. Important controls:

| Setting | Purpose |
| --- | --- |
| `CIVIC_ENVIRONMENT` | `development` or `production`; production startup validates required settings and refuses SQLite/local storage/demo mode. |
| `CIVIC_DEMO_MODE` | Explicitly seeds fictional users and records when true. Defaults to false. |
| `JWT_SECRET` | Private token-signing secret; production requires a non-placeholder value of at least 32 characters. |
| `CIVIC_EXTERNAL_PROCESSING_ENABLED` | Explicit consent/configuration gate for outbound AI, speech, and translation provider calls. Defaults to false. |
| `AI_CONFIDENCE_THRESHOLD` | Advisory confidence below which AI results require review. |
| `SPEECH_TO_TEXT_URL`, `TRANSLATION_PROVIDER_URL` | Optional provider endpoints; credentials are read from environment variables. |
| `CIVIC_ADDITIONAL_LANGUAGES` | Comma-separated language codes supported by the configured providers. |
| `DATABASE_URL` | Optional SQLAlchemy database URL; production must use a managed relational database. |
| `CIVIC_STORAGE_BACKEND`, `S3_*` | Production requires S3-compatible private object storage. Install `backend/requirements-production.txt`. |
| `CIVIC_DATABASE_PATH`, `CIVIC_UPLOAD_DIR` | Local development overrides for SQLite and private files. |

Gemini intake uses a bounded timeout (10 seconds by default, capped at 20) and at most two attempts. If image analysis fails, it makes at most one short text-only attempt before using the local fallback. An administrator can requeue an AI task that has remained in processing for more than 90 seconds.

## Tests and build

```bash
cd backend
pip install -r requirements-dev.txt
.venv/bin/pytest -q
cd ../frontend
npm run build
```

## Demo reset and release archive

Reset is destructive to local demo records and evidence. Stop the API first, then run:

```bash
cd backend
python3 scripts/reset_demo.py --confirm
```

The reset tool refuses production configuration and paths outside the local backend demo database and uploads. Back up records before resetting.

Create a source archive outside the repository with:

```bash
python3 scripts/package_release.py /tmp/CivicResolveAI-release.zip
```

The packager excludes `.env` files (except `.env.example`), SQLite files, upload directories, virtual environments, caches, dependency folders, and build outputs. Inspect the generated archive before sharing. Keep credentials in a secret manager, rotate credentials after accidental exposure, and never place `.env` or user uploads into a release archive.

## Current limitations

- `database.py` currently uses `create_all` plus tracked additive compatibility steps, not Alembic-managed migrations. Backups and recovery are operational procedures, not automated capabilities.
- AI intake and SLA scanning run in the API process. The AI entry point has idempotency checks, but there is no durable queue, retry service, or safe multi-worker scheduler. Do not run this as a production service.
- Production settings require a managed SQL URL and private S3-compatible storage, but deployment, credentials, bucket policy, TLS, backups, recovery, and retention deletion have not been verified here.
- No official jurisdiction dataset or data-source credentials are included. GIS remains manual review until an authorized dataset is imported and validated.
- Speech/translation are provider adapters, not a bundled speech service. Provider credentials, availability, language quality, and privacy terms must be validated separately. Original transcripts are preserved; automated translation is not guaranteed.
- Image similarity, image authenticity, image geolocation, capture-time validation, SMS/email notifications, rate limiting at a multi-worker edge, and formal data-retention/deletion workflows are not implemented.
- Demo SLAs and all seeded records are fictional. Do not present them as government service targets or real complaints.

## Project layout

```text
backend/app/       FastAPI API, models, settings, storage, GIS and AI adapters
backend/tests/     API, workflow and AI tests
backend/demo_assets/  Fictional demo evidence only
frontend/src/      React/Vite interface
docs/              Capstone project documentation
scripts/            Release archive helper
```

## Interface notes

The landing page uses a restrained civic-service illustration and no unapproved resident imagery or invented impact figures. Public impact counts are omitted because the existing API exposes metrics only through authenticated role-specific endpoints. Inside the authenticated workspace, counts come from the signed-in user’s authorized API data. The citizen issue map uses category colors, hides addresses in map previews, and provides an accessible report list; Leaflet marker clustering is not installed. Dashboard work queues remain role-scoped and prioritize open, overdue, urgent, and unassigned work. Mobile navigation keeps visible text labels, and dialogs support keyboard focus, escape-to-close, and reduced-motion preferences.
