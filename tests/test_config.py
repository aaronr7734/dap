import stat

import pytest

from dap import config


def test_token_sources_in_priority_order(config_dir, monkeypatch):
    assert config.load_token(None) is None
    config.TOKEN_FILE.write_text("from-file\n")
    assert config.load_token(None) == "from-file"
    monkeypatch.setenv("DAP_TOKEN", "from-env")
    assert config.load_token(None) == "from-env"
    assert config.load_token("from-flag") == "from-flag"


def test_saved_token_is_private_even_if_the_file_existed(config_dir):
    config.TOKEN_FILE.write_text("")
    config.TOKEN_FILE.chmod(0o644)
    config.save_token("secret")
    assert config.TOKEN_FILE.read_text() == "secret"
    assert stat.S_IMODE(config.TOKEN_FILE.stat().st_mode) == 0o600


def test_settings(config_dir):
    assert config.load_settings() == {}
    config.SETTINGS_FILE.write_text('follow = "off"\n')
    assert config.load_settings() == {"follow": "off"}
    config.SETTINGS_FILE.write_text("follow = \n")
    with pytest.raises(ValueError, match=r"config\.toml"):
        config.load_settings()


def test_channels_round_trip(config_dir):
    assert config.load_channels() is None
    channels = {"1": {"id": 123456789012345678, "name": "Lounge"}}
    config.save_channels(channels)
    assert config.load_channels() == channels
