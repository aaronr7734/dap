"""Discord side: listing voice channels and streaming into one."""

import asyncio
import contextlib
import ctypes.util
import logging
import os
import select
import sys
import termios
import threading
import time
import tty

import discord

from . import config, presence
from .audio import InputDevice, PCMStream, format_level
from .names import find_by_name

# Channel arguments below this are indices into the cached list from
# `dap -C`; anything larger is a Discord channel ID.
CHANNEL_ID_MIN = 1000

OPUS_LOCATIONS = [
    "/opt/homebrew/lib/libopus.dylib",  # Homebrew on Apple Silicon
    "/usr/local/lib/libopus.dylib",  # Homebrew on Intel
]

LEVEL_INTERVAL = 0.2  # seconds between level meter updates

# `--follow owner`: the account that owns the bot in the Developer Portal.
FOLLOW_OWNER = "owner"

# How long after the followed user joins a channel `--auto` waits for the
# Discord app on this computer to start using audio.
JOIN_CHECK_SECONDS = 5

log = logging.getLogger(__name__)


def load_opus() -> bool:
    """Load libopus, which discord.py needs for voice."""
    if discord.opus.is_loaded():
        return True
    for path in [ctypes.util.find_library("opus"), *OPUS_LOCATIONS]:
        if not path:
            continue
        try:
            discord.opus.load_opus(path)
            return True
        except OSError:
            continue
    return False


def resolve_channel(spec: str) -> tuple[int, str | None] | None:
    """Turn a channel argument into (channel ID, name).

    `spec` is an index or name from the cached list, or a Discord channel ID.
    Returns None if it can't be found, including when an index or name is
    given and there is no cached list yet.
    """
    if spec.isdigit() and int(spec) >= CHANNEL_ID_MIN:
        return int(spec), None

    channels = config.load_channels()
    if channels is None:
        return None
    if spec.isdigit():
        info = channels.get(spec)
    else:
        info = find_by_name(spec, channels.values(), lambda c: c["name"])
    return (info["id"], info["name"]) if info else None


def partial_name_example(name: str) -> str:
    """A shortened form of a name, to show that partial names work."""
    words = name.split()
    if len(words) > 1:
        return words[0]
    return name[: max(2, len(name) // 2)]


async def list_channels(client: discord.Client, token: str) -> None:
    """Print every voice channel the bot can see and cache the list."""
    await client.login(token)
    try:
        channels: dict[str, dict] = {}
        async for guild in client.fetch_guilds(limit=150):
            print(f"\n{guild.name}")
            # Raw channel data rather than guild.fetch_channels(), which
            # fails on channel types newer than the installed discord.py.
            voice_channels = [
                c
                for c in await client.http.get_all_guild_channels(guild.id)
                if c["type"] == discord.ChannelType.voice.value
            ]
            if not voice_channels:
                print("  No voice channels found")
                continue
            print("  Voice Channels:")
            for channel in voice_channels:
                index = str(len(channels) + 1)
                channels[index] = {"id": int(channel["id"]), "name": channel["name"]}
                print(f"    [{index}] {channel['name']}")
    finally:
        await client.close()

    config.save_channels(channels)
    print("\n✓ Channels cached (run -C again if your bot joins new servers)")

    if channels:
        index, first = next(iter(channels.items()))
        print(f'\nHint: Use -c {index} or -c "{first["name"]}"')
        print(f'      (Partial names work too, e.g., -c "{partial_name_example(first["name"])}")')


async def stream_to_channel(
    client: discord.Client, channel_id: int, device: InputDevice, follow: str | int | None
) -> int:
    """Join the voice channel and stream the device until the session ends.

    `follow` is FOLLOW_OWNER, a Discord user ID, or None. When set, dap
    leaves once that user has been in the channel and leaves it.

    Returns an exit status. Closes the client when done, which ends
    `client.start()`; errors not handled here propagate to the caller.
    """
    try:
        if not await _prepare(client):
            return 1

        channel = client.get_channel(channel_id)
        if channel is None:
            print("Error: Could not find channel")
            print("The bot may not have access to this channel, or the ID is incorrect.")
            return 1
        if not isinstance(channel, discord.VoiceChannel | discord.StageChannel):
            print(f"Error: '{channel}' is not a voice channel")
            return 1

        followed = await _resolve_user(client, follow)
        if follow is not None and followed is None:
            return 1

        return await _stream_session(client, channel, device, followed)
    finally:
        await client.close()


async def auto_stream(client: discord.Client, device: InputDevice, follow: str | int) -> int:
    """Wait for the followed user to join a voice channel from this computer,
    stream into that channel until they leave it, and repeat.

    A join counts as being from this computer when the Discord app here is
    using audio at the time (see `presence`); joins from a phone are ignored.
    Closes the client when done.
    """
    try:
        if not await _prepare(client):
            return 1
        user = await _resolve_user(client, follow)
        if user is None:
            return 1

        waiting = f"✓ Waiting for {user.name} to join a voice channel from this computer"
        print(waiting)
        while True:
            channel = _voice_channel_of(client, user.id)
            if channel is None:
                await _next_channel_change(client, user.id)
                continue

            if await _discord_in_call_here():
                print(f"\n{user.name} joined {channel.name} from this computer")
                await _stream_session(client, channel, device, user)
                print(f"\n{waiting}")
                # They left that channel; if they moved to another one, the
                # loop joins them there. If the session failed instead, wait
                # for their next move rather than retrying straight away.
                if _voice_channel_of(client, user.id) == channel:
                    await _next_channel_change(client, user.id)
            else:
                print(f"\n{user.name} joined {channel.name} from another device; not joining")
                await _next_channel_change(client, user.id)
    finally:
        await client.close()


async def _prepare(client: discord.Client) -> bool:
    """Wait for the gateway and load Opus. False (after saying why) on failure."""
    await client.wait_until_ready()
    if not load_opus():
        print("Error: Failed to load Opus library")
        print("Voice functionality requires libopus to be installed")
        print("On macOS: brew install opus")
        return False
    # Give the gateway a moment to fully sync
    await asyncio.sleep(1)
    return True


async def _stream_session(
    client: discord.Client,
    channel: discord.VoiceChannel | discord.StageChannel,
    device: InputDevice,
    followed: discord.User | None,
) -> int:
    """Join `channel` and stream until the session ends. Returns an exit status."""
    for existing in client.voice_clients:
        if existing.guild.id == channel.guild.id:
            await existing.disconnect(force=True)
            await asyncio.sleep(0.5)

    try:
        voice = await channel.connect(timeout=30.0, reconnect=True)
    except TimeoutError:
        print("Error: Timed out connecting to voice channel.")
        print("Possible causes:")
        print("  - Bot lacks permission to join the voice channel")
        print("  - Voice region is unavailable")
        print("  - Network connectivity issues")
        log.debug("Timeout connecting to voice channel", exc_info=True)
        return 1

    # Open the device only once there is somewhere to send it; the player
    # closes it again when it stops.
    stream = PCMStream(device)
    loop = asyncio.get_running_loop()
    finished = asyncio.Event()

    def player_stopped(error: Exception | None) -> None:
        if error:
            log.error("Audio player stopped", exc_info=error)
        loop.call_soon_threadsafe(finished.set)

    # The player stops only when the session really ends; while discord.py
    # reconnects after a voice server drop it just waits.
    if log.isEnabledFor(logging.DEBUG):
        _count_packets(voice)  # before play(): the player looks up the send method once
    voice.play(stream, after=player_stopped)

    print(f"✓ Connected to channel: {channel.name}")
    print(f"✓ Using device: {device.name}")
    watcher = None
    if followed is not None:
        watcher = asyncio.create_task(_leave_with(client, voice, followed))
    print("\nTransmitting audio - Press 'm' to mute/unmute\n")

    try:
        show_level = sys.stdout.isatty()
        with _MuteKey(stream):
            while not finished.is_set():
                if show_level:
                    print(f"\r{format_level(stream.level, stream.muted)}", end="", flush=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(finished.wait(), LEVEL_INTERVAL)
        print()
        return 0
    finally:
        if watcher is not None:
            watcher.cancel()
        if voice.is_connected():
            await voice.disconnect()


def _voice_channel_of(
    client: discord.Client, user_id: int
) -> discord.VoiceChannel | discord.StageChannel | None:
    """The voice channel `user_id` is in, among those the bot can see."""
    for guild in client.guilds:
        for channel in [*guild.voice_channels, *guild.stage_channels]:
            if user_id in channel.voice_states:
                return channel
    return None


async def _next_channel_change(client: discord.Client, user_id: int) -> None:
    """Wait until `user_id` joins, leaves or moves between voice channels."""

    def channel_changed(member, before, after) -> bool:
        before_id = before.channel.id if before.channel else None
        after_id = after.channel.id if after.channel else None
        return member.id == user_id and before_id != after_id

    await client.wait_for("voice_state_update", check=channel_changed)


async def _discord_in_call_here() -> bool:
    """Whether the Discord app on this computer starts using audio within a
    few seconds; it can lag slightly behind the voice state update."""
    deadline = time.monotonic() + JOIN_CHECK_SECONDS
    while True:
        if presence.discord_audio_active():
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.25)


def _count_packets(voice: discord.VoiceClient) -> None:
    """Log, every ten seconds, how many voice packets went out and whether
    they were end-to-end encrypted (Discord's DAVE protocol)."""
    send = voice.send_audio_packet
    sent = 0
    last = time.monotonic()

    def counting_send(data: bytes, *, encode: bool = True) -> None:
        nonlocal sent, last
        send(data, encode=encode)
        sent += 1
        if (now := time.monotonic()) - last >= 10:
            connection = voice._connection
            log.debug(
                "sent %d voice packets in %.0f s; DAVE session %s, encrypting %s",
                sent,
                now - last,
                "present" if connection.dave_session else "absent",
                connection.can_encrypt,
            )
            sent, last = 0, now

    voice.send_audio_packet = counting_send


async def _resolve_user(client: discord.Client, follow: str | int | None) -> discord.User | None:
    """The user named by `follow`, or None (after printing why, if it was set)."""
    if follow is None:
        return None
    if follow == FOLLOW_OWNER:
        app = await client.application_info()
        return app.team.owner if app.team else app.owner
    try:
        return await client.fetch_user(int(follow))
    except discord.NotFound:
        print(f"Error: No Discord user with ID {follow} to follow")
        return None


async def _leave_with(client: discord.Client, voice: discord.VoiceClient, user: discord.User):
    """Disconnect once `user` has been in the bot's channel and leaves it."""

    def in_bot_channel(state: discord.VoiceState) -> bool:
        return (
            state.channel is not None
            and voice.channel is not None
            and (state.channel.id == voice.channel.id)
        )

    present = user.id in voice.channel.voice_states
    if present:
        print(f"✓ Leaving when {user.name} leaves the channel")
    else:
        print(f"✓ Leaving once {user.name} has joined the channel and left it")

    while True:
        _, before, after = await client.wait_for(
            "voice_state_update", check=lambda member, *_: member.id == user.id
        )
        if in_bot_channel(after):
            present = True
        elif present and in_bot_channel(before):
            print(f"\n{user.name} left {before.channel.name}, leaving too.")
            await voice.disconnect()
            return


class _MuteKey:
    """While active, pressing 'm' in the terminal toggles the stream's mute."""

    def __init__(self, stream: PCMStream):
        self._stream = stream
        self._saved = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read_keys, daemon=True)

    def __enter__(self):
        if sys.stdin.isatty():
            self._saved = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin.fileno())
            self._thread.start()
        return self

    def __exit__(self, *exc):
        if self._saved is None:
            return
        self._stop.set()
        self._thread.join()
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self._saved)

    def _read_keys(self):
        # Polls with select and reads the descriptor directly, so the thread
        # notices the stop request and never holds the stdin buffer lock.
        fd = sys.stdin.fileno()
        while not self._stop.is_set():
            ready, _, _ = select.select([fd], [], [], 0.2)
            if ready and os.read(fd, 1) == b"m":
                status = "MUTED" if self._stream.toggle_mute() else "UNMUTED"
                print(f"\n{status}", flush=True)
