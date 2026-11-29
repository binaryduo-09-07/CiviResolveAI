#!/usr/bin/env python3
"""Create a source archive while excluding secrets and local user data."""
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "uploads", "dist", "build"}


def excluded(path: Path) -> bool:
    if path.is_symlink():
        return True
    relative = path.relative_to(ROOT)
    if any(part in EXCLUDED_DIRS for part in relative.parts):
        return True
    name = path.name
    if name.startswith(".env") and name != ".env.example":
        return True
    if name.endswith((".db", ".sqlite", ".sqlite3", ".pyc", ".pem", ".key", ".p12", ".pfx")):
        return True
    if name in {"id_rsa", "id_ed25519", "credentials.json", "service-account.json"}:
        return True
    return False


def main() -> int:
    output = Path(sys.argv[1]).expanduser().resolve() if len(sys.argv) > 1 else Path("/tmp/CivicResolveAI-release.zip")
    if output == ROOT or ROOT in output.parents:
        print("Choose an archive output path outside the source tree.", file=sys.stderr)
        return 2
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for path in ROOT.rglob("*"):
            if path.is_file() and not excluded(path) and path.resolve() != output:
                archive.write(path, path.relative_to(ROOT))
    print(f"Created source archive: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
