"""Where dap keeps the bot token and the cached list of voice channels."""

import json
import os
import tomllib
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "dap"
TOKEN_FILE = CONFIG_DIR / "token"
CHANNELS_FILE = CONFIG_DIR / "channels.json"
SETTINGS_FILE = CONFIG_DIR / "config.toml"

# Discord Audio Pipe, which dap grew out of, read its token from here.
LEGACY_TOKEN_FILE = Path("token.txt")


def load_token(cli_token: str | None) -> str | None:
    """Return the token from the command line, DAP_TOKEN, or a token file."""
    if cli_token:
        return cli_token
    if env_token := os.getenv("DAP_TOKEN"):
        return env_token
    for path in (TOKEN_FILE, LEGACY_TOKEN_FILE):
        if path.exists():
            return path.read_text().strip()
    return None


def save_token(token: str) -> None:
    """Save the token where only the current user can read it."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)  # the mode above only applies to a new file
    with os.fdopen(fd, "w") as f:
        f.write(token)
    print(f"Token saved to {TOKEN_FILE}")


def load_channels() -> dict[str, dict] | None:
    """Return the cached channel list (index -> {"id", "name"}), if any."""
    if not CHANNELS_FILE.exists():
        return None
    return json.loads(CHANNELS_FILE.read_text())


def save_channels(channels: dict[str, dict]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CHANNELS_FILE.write_text(json.dumps(channels, indent=2))


def load_settings() -> dict:
    """Return the settings from config.toml, or an empty dict if there is none."""
    if not SETTINGS_FILE.exists():
        return {}
    try:
        return tomllib.loads(SETTINGS_FILE.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{SETTINGS_FILE}: {error}") from error
