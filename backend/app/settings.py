"""Environment-backed runtime policy. Values are never logged."""
import os


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def environment() -> str:
    return os.getenv("CIVIC_ENVIRONMENT", "development").strip().lower()


def demo_mode_enabled() -> bool:
    # Demo provisioning is explicitly opt-in in every environment.
    return env_bool("CIVIC_DEMO_MODE", False)


def validate_runtime_settings() -> None:
    """Fail closed before database initialization when production is unsafe."""
    if environment() != "production":
        return
    missing = []
    secret = os.getenv("JWT_SECRET", "").strip()
    if len(secret) < 32 or secret.lower() in {"change-me", "replace-me", "dev-secret", "development-secret"}:
        missing.append("JWT_SECRET (private random value, at least 32 characters)")
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url or database_url.startswith("sqlite"):
        missing.append("DATABASE_URL (managed relational database; SQLite is development-only)")
    if demo_mode_enabled():
        missing.append("CIVIC_DEMO_MODE=false (demo provisioning is forbidden in production)")
    if os.getenv("CIVIC_STORAGE_BACKEND", "local").strip().lower() != "s3":
        missing.append("CIVIC_STORAGE_BACKEND=s3 (private object storage is required in production)")
    for key in ("S3_BUCKET", "S3_ENDPOINT_URL", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"):
        if not os.getenv(key, "").strip():
            missing.append(key)
    if missing:
        raise RuntimeError("Unsafe production configuration; configure: " + ", ".join(missing))
