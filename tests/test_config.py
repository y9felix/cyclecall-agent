import os
from pathlib import Path
import pytest
from cyclecall_agent.config import Config, load_config


def test_load_config_defaults_and_required_ids():
    cfg = load_config({"API_ID": "12345", "API_HASH": "abc"})
    assert cfg.api_id == 12345
    assert cfg.api_hash == "abc"
    assert cfg.allowed_user_id == 6323172
    assert cfg.self_user_id == 67840493
    assert cfg.workspace_dir == Path("/home/felix")
    assert cfg.session_path == Path("/home/felix/.local/share/cyclecall-agent/session")
    assert cfg.db_path == Path("/home/felix/.local/share/cyclecall-agent/state.db")
    assert cfg.scratch_dir == Path("/home/felix/.local/share/cyclecall-agent/scratch")
    assert cfg.socket_path == Path(f"/run/user/{os.getuid()}/cyclecall/mtproto.sock")


def test_load_config_xdg_and_overrides():
    cfg = load_config(
        {
            "API_ID": "99",
            "API_HASH": "xyz",
            "HOME": "/tmp/fakehome",
            "XDG_DATA_HOME": "/tmp/data",
            "XDG_RUNTIME_DIR": "/tmp/run",
        }
    )
    assert cfg.workspace_dir == Path("/tmp/fakehome")
    assert cfg.session_path == Path("/tmp/data/cyclecall-agent/session")
    assert cfg.db_path == Path("/tmp/data/cyclecall-agent/state.db")
    assert cfg.scratch_dir == Path("/tmp/data/cyclecall-agent/scratch")
    assert cfg.socket_path == Path("/tmp/run/cyclecall/mtproto.sock")

    custom = load_config(
        {
            "API_ID": "99",
            "API_HASH": "xyz",
            "ALLOWED_USER_ID": "111",
            "SELF_USER_ID": "222",
            "SESSION_PATH": "/var/lib/cc/sess",
            "SOCKET_PATH": "/run/cc.sock",
            "DB_PATH": "/var/lib/cc/db.sqlite",
            "WORKSPACE_DIR": "/srv/work",
            "SCRATCH_DIR": "/tmp/scratch",
        }
    )
    assert custom == Config(
        api_id=99,
        api_hash="xyz",
        allowed_user_id=111,
        self_user_id=222,
        session_path=Path("/var/lib/cc/sess"),
        socket_path=Path("/run/cc.sock"),
        db_path=Path("/var/lib/cc/db.sqlite"),
        workspace_dir=Path("/srv/work"),
        scratch_dir=Path("/tmp/scratch"),
    )


def test_load_config_missing_or_invalid_required():
    with pytest.raises(ValueError):
        load_config({"API_HASH": "abc"})
    with pytest.raises(ValueError):
        load_config({"API_ID": "not-an-int", "API_HASH": "abc"})
    with pytest.raises(ValueError):
        load_config({"API_ID": "12345"})


def test_load_config_optional_bot_token():
    assert load_config({"API_ID": "123", "API_HASH": "abc"}).bot_token is None
    assert load_config({"API_ID": "123", "API_HASH": "abc", "BOT_TOKEN": "   "}).bot_token is None
    assert load_config({"API_ID": "123", "API_HASH": "abc", "BOT_TOKEN": " 123:ABC "}).bot_token == "123:ABC"


def test_load_config_modules_dir_default_and_override():
    default_cfg = load_config({"API_ID": "123", "API_HASH": "abc"})
    assert default_cfg.modules_dir == Path("/home/felix/.local/src/cyclecall-agent/modules")
    override_cfg = load_config({"API_ID": "123", "API_HASH": "abc", "MODULES_DIR": "/tmp/custom-mods"})
    assert override_cfg.modules_dir == Path("/tmp/custom-mods")
