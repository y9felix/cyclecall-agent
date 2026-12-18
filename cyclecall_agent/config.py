from collections.abc import Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path


DEFAULT_ALLOWED_USER_ID = 6323172
DEFAULT_SELF_USER_ID = 67840493


def _default_data_dir(home: Path | None = None, xdg_data_home: str | None = None) -> Path:
    base = Path(xdg_data_home).expanduser() if xdg_data_home else (home or Path.home()) / ".local" / "share"
    return base / "cyclecall-agent"


def _default_runtime_dir(xdg_runtime_dir: str | None = None) -> Path:
    if xdg_runtime_dir:
        return Path(xdg_runtime_dir).expanduser()
    return Path(f"/run/user/{os.getuid()}")


def _default_modules_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "modules"


def _path_from_env(env: Mapping[str, str], key: str, default: Path) -> Path:
    raw = env.get(key)
    if raw:
        return Path(raw).expanduser()
    return default


def _int_from_env(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw:
        return int(raw)
    return default


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    allowed_user_id: int = DEFAULT_ALLOWED_USER_ID
    self_user_id: int = DEFAULT_SELF_USER_ID
    session_path: Path = field(default_factory=lambda: _default_data_dir() / "session")
    socket_path: Path = field(default_factory=lambda: _default_runtime_dir() / "cyclecall" / "mtproto.sock")
    db_path: Path = field(default_factory=lambda: _default_data_dir() / "state.db")
    workspace_dir: Path = field(default_factory=Path.home)
    scratch_dir: Path = field(default_factory=lambda: _default_data_dir() / "scratch")
    modules_dir: Path = field(default_factory=_default_modules_dir)
    bot_token: str | None = None


def load_config(env: Mapping[str, str] | None = None) -> Config:
    source = os.environ if env is None else env

    raw_api_id = source.get("API_ID", "").strip()
    if not raw_api_id:
        raise ValueError("API_ID is required")
    api_id = int(raw_api_id)

    api_hash = source.get("API_HASH", "").strip()
    if not api_hash:
        raise ValueError("API_HASH is required")

    home_raw = source.get("HOME")
    home = Path(home_raw).expanduser() if home_raw else Path.home()
    data_dir = _default_data_dir(home=home, xdg_data_home=source.get("XDG_DATA_HOME"))
    runtime_dir = _default_runtime_dir(xdg_runtime_dir=source.get("XDG_RUNTIME_DIR"))

    return Config(
        api_id=api_id,
        api_hash=api_hash,
        allowed_user_id=_int_from_env(source, "ALLOWED_USER_ID", DEFAULT_ALLOWED_USER_ID),
        self_user_id=_int_from_env(source, "SELF_USER_ID", DEFAULT_SELF_USER_ID),
        session_path=_path_from_env(source, "SESSION_PATH", data_dir / "session"),
        socket_path=_path_from_env(source, "SOCKET_PATH", runtime_dir / "cyclecall" / "mtproto.sock"),
        db_path=_path_from_env(source, "DB_PATH", data_dir / "state.db"),
        workspace_dir=_path_from_env(source, "WORKSPACE_DIR", home),
        scratch_dir=_path_from_env(source, "SCRATCH_DIR", data_dir / "scratch"),
        modules_dir=_path_from_env(source, "MODULES_DIR", _default_modules_dir()),
        bot_token=source.get("BOT_TOKEN", "").strip() or None,
    )
