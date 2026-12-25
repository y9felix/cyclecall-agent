import os
from pathlib import Path
import pytest
from cyclecall_agent.config import load_config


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
    assert cfg.modules_dir == Path("/home/felix/.local/src/cyclecall-agent/modules")


def test_load_config_missing_or_invalid_required():
    with pytest.raises(ValueError):
        load_config({"API_HASH": "abc"})
    with pytest.raises(ValueError):
        load_config({"API_ID": "not-an-int", "API_HASH": "abc"})
    with pytest.raises(ValueError):
        load_config({"API_ID": "12345"})
