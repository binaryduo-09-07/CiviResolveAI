"""Private evidence storage adapters. S3 requires the production extras."""
import os
from pathlib import Path


class LocalPrivateStorage:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, key: str, content: bytes, content_type: str) -> None:
        path = self._path(key)
        path.write_bytes(content)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def copy_local(self, source: Path, key: str) -> None:
        if not self.exists(key):
            self.put(key, source.read_bytes(), "application/octet-stream")

    def _path(self, key: str) -> Path:
        if not key or Path(key).name != key:
            raise ValueError("Invalid storage key")
        return self.root / key


class S3PrivateStorage:
    def __init__(self):
        try:
            import boto3
        except ImportError as exc:
            raise RuntimeError("Install backend/requirements-production.txt to enable S3 storage") from exc
        self.bucket = os.environ["S3_BUCKET"]
        self.client = boto3.client(
            "s3",
            endpoint_url=os.environ["S3_ENDPOINT_URL"],
            aws_access_key_id=os.environ["S3_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["S3_SECRET_ACCESS_KEY"],
            region_name=os.getenv("S3_REGION", "us-east-1"),
        )

    def put(self, key: str, content: bytes, content_type: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=content, ContentType=content_type, ServerSideEncryption="AES256")

    def get(self, key: str) -> bytes:
        if not key or "/" in key or ".." in key:
            raise ValueError("Invalid storage key")
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:
            return False

    def copy_local(self, source: Path, key: str) -> None:
        if source.is_file() and not self.exists(key):
            self.put(key, source.read_bytes(), "application/octet-stream")


def build_storage():
    if os.getenv("CIVIC_STORAGE_BACKEND", "local").strip().lower() == "s3":
        return S3PrivateStorage()
    if os.getenv("CIVIC_ENVIRONMENT", "development").strip().lower() == "production":
        raise RuntimeError("Local evidence storage is not allowed in production")
    return LocalPrivateStorage(Path(os.getenv("CIVIC_UPLOAD_DIR", Path(__file__).resolve().parents[1] / "uploads")))


storage = build_storage()
