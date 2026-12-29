"""The signing key of this installation. Made once and kept in a file, so there is no shared default."""
import os
import secrets
from pathlib import Path


def secret_key(path):
    """SECRET_KEY from the environment, or the key in the file, which is created when missing."""
    if value := os.getenv("SECRET_KEY", "").strip():
        return value
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        draft = path.with_name(f"{path.name}.{secrets.token_hex(8)}")
        draft.write_text(secrets.token_urlsafe(50), encoding="ascii")
        draft.chmod(0o600)
        try:
            os.link(draft, path)  # fails when another process was first, so all of them use one key
        except FileExistsError:
            pass
        finally:
            draft.unlink()
    return path.read_text(encoding="ascii").strip()
