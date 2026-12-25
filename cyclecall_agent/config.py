from collections.abc import Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path


DEFAULT_ALLOWED_USER_ID = 6323172
DEFAULT_SELF_USER_ID = 67840493
_DEFAULT_DATA_DIR = Path.home() / ".local" / "share" / "cyclecall-agent"


def _default_modules_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "modules"


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    allowed_user_id: int = DEFAULT_ALLOWED_USER_ID
    self_user_id: int = DEFAULT_SELF_USER_ID
    session_path: Path = field(default_factory=lambda: _DEFAULT_DATA_DIR / "session")
    socket_path: Path = field(default_factory=lambda: Path(f"/run/user/{os.getuid()}") / "cyclecall" / "mtproto.sock")
    db_path: Path = field(default_factory=lambda: _DEFAULT_DATA_DIR / "state.db")
    workspace_dir: Path = field(default_factory=Path.home)
    scratch_dir: Path = field(default_factory=lambda: _DEFAULT_DATA_DIR / "scratch")
    modules_dir: Path = field(default_factory=_default_modules_dir)


def load_config(env: Mapping[str, str] | None = None) -> Config:
    source = os.environ if env is None else env

    raw_api_id = source.get("API_ID", "").strip()
    if not raw_api_id:
        raise ValueError("API_ID is required")
    api_id = int(raw_api_id)

    api_hash = source.get("API_HASH", "").strip()
    if not api_hash:
        raise ValueError("API_HASH is required")

    return Config(api_id=api_id, api_hash=api_hash)
