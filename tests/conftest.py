import pytest

from dap import config


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    """Point dap's config files at a temporary directory."""
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "TOKEN_FILE", tmp_path / "token")
    monkeypatch.setattr(config, "CHANNELS_FILE", tmp_path / "channels.json")
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "config.toml")
    monkeypatch.delenv("DAP_TOKEN", raising=False)
    return tmp_path
