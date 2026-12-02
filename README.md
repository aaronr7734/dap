# dap

dap streams an audio input device on your Mac into a Discord voice channel through a bot account. Any input device works, including virtual devices that carry another app's sound. The bot sends it in stereo at 48 kHz.

It began as a fork of [Discord Audio Pipe](https://github.com/QiCuiHub/discord-audio-pipe) by QiCuiHub and has since been largely rewritten as a command-line tool.

## Setup

You need [uv](https://docs.astral.sh/uv/), Python 3.12 or later, libopus (`brew install opus`), and Xcode's command-line tools (`xcode-select --install`).

Install the `dap` command:

```sh
uv tool install git+https://github.com/aaronr7734/dap
```

dap streams through a Discord bot. Create one in the [Discord Developer Portal](https://discord.com/developers/applications) and invite it to your server with permission to connect and speak in voice channels. The first time dap needs the bot's token, it offers to save it in `~/.config/dap/token`. You can also pass the token with `-t` or set it in `DAP_TOKEN`.

## Usage

```sh
dap -D                     # list input devices
dap -C                     # list the voice channels the bot can see
dap -c 1 -d 1              # stream device 1 into channel 1
dap -c lounge -d "chat m"  # part of a name works too
dap -d 1                   # join whichever channel you join (see below)
```

A channel can also be given as its Discord channel ID. `dap -C` saves the channel list in `~/.config/dap/channels.json`, so run it again when the bot joins a new server.

While streaming, dap shows the input level. Press `m` to mute or unmute, and Ctrl-C to disconnect.

While a full-screen game has focus, macOS slows down other apps and everything they started, which made dap's audio choppy. So when you start dap from a terminal, it has launchd run it outside the terminal and stays attached to show its output and pass on Ctrl-C. launchd starts it through a small launcher that dap builds the first time it runs, so the microphone permission prompt asks about "dap".

### Leaving when you leave

dap follows the account that owns the bot in the Developer Portal. Once you're in the channel dap is streaming to, it disconnects when you leave that channel, so it doesn't keep playing to people after you've gone. If you weren't in the channel when dap joined, it waits for you to arrive before it starts watching.

To follow someone else, pass their Discord user ID with `-f`. To turn this off, use `-f off`. The setting can also go in `~/.config/dap/config.toml`:

```toml
follow = "off"  # or "owner", or a user ID such as "123456789012345678"
```

### Joining when you join

```sh
dap -d "chat m"
```

Without `-c`, dap waits instead of joining a channel. When you (or whoever `-f` names) join a voice channel the bot can see, dap joins it too, and it leaves when you do. It keeps doing this until you press Ctrl-C.

dap only joins while you're in the call from this computer. It tells by whether the Discord app here has its microphone open, which it does for a whole call, muted or not. If you join from your phone, dap stays out. If you move the call from your phone to this computer without leaving the channel, dap joins, and if you move it back, dap leaves about half a second later.

Any call in the Discord app here counts, including a direct message call or the microphone test in Discord's voice settings. If someone disconnects the bot, it stays out until you change channel or move the call off this computer and back. Joining automatically needs macOS 14 or later; elsewhere, give a channel with `-c`.

## Development

```sh
uv sync
uv run pytest
uv run ruff check
uv run ruff format
```

## License

MIT. See [LICENSE](LICENSE), which keeps the copyright notice from Discord Audio Pipe.
