# dap

dap streams an audio input device on your Mac into a Discord voice channel through a bot account. The input can be a microphone, an audio interface, or a virtual device carrying another app's sound, and the bot sends it to the channel in stereo at 48 kHz.

It began as a fork of [Discord Audio Pipe](https://github.com/QiCuiHub/discord-audio-pipe) by QiCuiHub and has since been largely rewritten as a command-line tool.

## Setup

You need [uv](https://docs.astral.sh/uv/), Python 3.12 or later, and libopus (`brew install opus`).

Install the `dap` command:

```sh
uv tool install git+https://github.com/aaronr7734/dap
```

You also need a Discord bot to do the streaming. Create one in the [Discord Developer Portal](https://discord.com/developers/applications), copy its token, and invite it to your server with permission to connect and speak in voice channels. The first time dap needs the token it offers to save it in `~/.config/dap/token`. You can also pass it with `-t` or set `DAP_TOKEN`.

## Use

```sh
dap -D                     # list input devices
dap -C                     # list the voice channels the bot can see
dap -c 1 -d 1              # stream device 1 into channel 1
dap -c lounge -d "chat m"  # names work too, and so does part of a name
```

A channel can also be given as its Discord channel ID. `dap -C` caches the channel list in `~/.config/dap/channels.json`; run it again when the bot joins new servers.

While streaming, dap shows the input level. Press `m` to mute or unmute, and Ctrl-C to disconnect.

### Leaving with you

By default dap follows the account that owns the bot, found automatically from the Developer Portal. Once you're in the channel dap is streaming to, it disconnects when you leave that channel, so it can't keep playing to people after you've gone. If you weren't in the channel when dap joined, it waits for you to arrive before it starts watching.

To follow someone else, pass their Discord user ID with `-f`. To turn it off, use `-f off`. The same setting can go in `~/.config/dap/config.toml`:

```toml
follow = "off"  # or "owner", or a user ID such as "123456789012345678"
```

## Development

```sh
uv sync
uv run dap -D
uv run ruff check
uv run ruff format
```

## License

MIT. See [LICENSE](LICENSE), which keeps the copyright notice from Discord Audio Pipe.
