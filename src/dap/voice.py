"""Discord side: listing voice channels and streaming into one."""

import asyncio
import contextlib
import ctypes.util
import enum
import logging
import os
import select
import sys
import termios
import threading
import time
import tty
from collections.abc import Awaitable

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

# `--auto` timing. Discord here must be in a call this long before dap joins,
# and out of one this long before dap decides the call moved to another
# device, so brief changes don't make it come and go.
CALL_STARTED_SECONDS = 0.2
CALL_ENDED_SECONDS = 0.5
PRESENCE_POLL_SECONDS = 0.1
# How long after the user joins before dap reports they're on another device.
FIRST_LOOK_SECONDS = 3.0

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

        end = await _stream_session(client, channel, device, followed)
        return 1 if end is SessionEnd.FAILED else 0
    finally:
        await client.close()


async def auto_stream(client: discord.Client, device: InputDevice, follow: str | int) -> int:
    """Stream into the followed user's voice channel whenever they're in it
    from this computer, and repeat until stopped.

    "From this computer" means the Discord app here is in a call (see
    `presence`). dap joins when the user is in a channel and that becomes
    true, whether they just joined or moved the call over from their phone,
    and leaves when they leave the channel or the call here ends.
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
        noted_elsewhere = None  # channel we last said they're in from another device
        while True:
            channel = _voice_channel_of(client, user.id)
            if channel is None:
                noted_elsewhere = None
                await _next_channel_change(client, user.id)
                continue

            here = await _call_here(
                True, CALL_STARTED_SECONDS, client, user.id, timeout=FIRST_LOOK_SECONDS
            )
            if here is None:  # not yet; say so once, then keep watching
                if noted_elsewhere != channel:
                    print(f"\n{user.name} is in {channel.name} from another device; not joining")
                    noted_elsewhere = channel
                here = await _call_here(True, CALL_STARTED_SECONDS, client, user.id)
            if not here:  # they changed channel; look again
                continue

            noted_elsewhere = None
            print(f"\n{user.name} is in {channel.name} from this computer")
            try:
                end = await _stream_session(client, channel, device, user, auto=True)
            except Exception as error:
                log.debug("Streaming failed", exc_info=True)
                print(f"\nError: {error}")
                end = SessionEnd.FAILED
            if end is SessionEnd.STOPPED:
                print(f"\ndap was disconnected from {channel.name}.")
            if end in (SessionEnd.FAILED, SessionEnd.STOPPED):
                # Don't go straight back in, which would make dap impossible
                # to kick and could loop on a persistent error. Wait until
                # they change channel or the call leaves this computer; the
                # loop then rejoins when they're next in a call here.
                print(
                    f"It will rejoin the next time {user.name} joins a channel from this computer."
                )
                if _voice_channel_of(client, user.id) is not None:
                    await _call_here(False, CALL_ENDED_SECONDS, client, user.id)
            print(f"\n{waiting}")
    finally:
        await client.close()


async def _call_here(
    expected: bool,
    hold: float,
    client: discord.Client | None = None,
    user_id: int | None = None,
    timeout: float | None = None,
) -> bool | None:
    """Wait until `presence.discord_in_call()` has been `expected` for `hold`
    seconds and return True. With `user_id`, return False instead as soon as
    that user changes voice channel, so the caller can look again. With
    `timeout`, return None if neither has happened by then."""
    channel_changed = None
    if user_id is not None:
        channel_changed = asyncio.ensure_future(_next_channel_change(client, user_id))
    deadline = None if timeout is None else time.monotonic() + timeout
    try:
        since = None
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                return None
            # Core Audio calls go to coreaudiod and can block; keep them off
            # the event loop.
            if await asyncio.to_thread(presence.discord_in_call) == expected:
                since = since or time.monotonic()
                if time.monotonic() - since >= hold:
                    return True
            else:
                since = None
            if channel_changed is None:
                await asyncio.sleep(PRESENCE_POLL_SECONDS)
            else:
                done, _ = await asyncio.wait({channel_changed}, timeout=PRESENCE_POLL_SECONDS)
                if done:
                    return False
    finally:
        if channel_changed is not None:
            channel_changed.cancel()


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


class SessionEnd(enum.Enum):
    """Why a streaming session ended."""

    FAILED = enum.auto()  # couldn't join
    USER_LEFT = enum.auto()  # the followed user left the channel
    CALL_MOVED = enum.auto()  # the call here ended; it moved to another device
    STOPPED = enum.auto()  # anything else: kicked, disconnected, dap closing


async def _stream_session(
    client: discord.Client,
    channel: discord.VoiceChannel | discord.StageChannel,
    device: InputDevice,
    followed: discord.User | None,
    auto: bool = False,
) -> SessionEnd:
    """Join `channel` and stream until the session ends.

    In auto mode the followed user must still be in the channel once dap has
    joined (they may have moved while it connected), and dap also leaves once
    the Discord app on this computer has been out of a call for a while.
    """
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
        return SessionEnd.FAILED

    watchers = []
    ended: list[SessionEnd] = []
    try:
        if auto and followed is not None and followed.id not in voice.channel.voice_states:
            print(f"\n{followed.name} left {channel.name} while dap was joining, leaving.")
            return SessionEnd.USER_LEFT

        # Open the device only once there is somewhere to send it; the
        # player closes it again when it stops.
        stream = PCMStream(device)
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()

        def player_stopped(error: Exception | None) -> None:
            if error:
                log.error("Audio player stopped", exc_info=error)
            loop.call_soon_threadsafe(finished.set)

        # The player stops only when the session really ends; while
        # discord.py reconnects after a voice server drop it just waits.
        if log.isEnabledFor(logging.DEBUG):
            _count_packets(voice)  # before play(): the player looks up the send method once
        voice.play(stream, after=player_stopped)

        print(f"✓ Connected to channel: {channel.name}")
        print(f"✓ Using device: {device.name}")
        if followed is not None:
            due = _user_leaves(client, voice, followed)
            watchers.append(
                asyncio.create_task(_leave_when(voice, due, SessionEnd.USER_LEFT, ended))
            )
        if auto:
            due = _call_ends()
            watchers.append(
                asyncio.create_task(_leave_when(voice, due, SessionEnd.CALL_MOVED, ended))
            )
        print("\nTransmitting audio - Press 'm' to mute/unmute\n")

        show_level = sys.stdout.isatty()
        with _MuteKey(stream):
            while not finished.is_set():
                if show_level:
                    print(f"\r{format_level(stream.level, stream.muted)}", end="", flush=True)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(finished.wait(), LEVEL_INTERVAL)
        print()
        return ended[0] if ended else SessionEnd.STOPPED
    finally:
        for watcher in watchers:
            watcher.cancel()
        if voice.is_connected():
            await voice.disconnect()


async def _leave_when(
    voice: discord.VoiceClient,
    due: Awaitable[None],
    reason: SessionEnd,
    ended: list[SessionEnd],
) -> None:
    """Once `due` finishes, record `reason` in `ended` and disconnect.

    The reason goes in first: disconnecting stops the player, which ends the
    session, and the session must already know why it ended."""
    await due
    ended.append(reason)
    await voice.disconnect()


async def _call_ends() -> None:
    """Return once the Discord app here has left its call."""
    await _call_here(False, CALL_ENDED_SECONDS)
    print("\nThe call moved off this computer, leaving.")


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


def _count_packets(voice: discord.VoiceClient) -> None:
    """Log, every ten seconds, how many voice packets went out, the longest
    gap between two of them, and whether they were end-to-end encrypted
    (Discord's DAVE protocol). Packets are due every 20 ms."""
    send = voice.send_audio_packet
    sent = late = 0
    longest = 0.0
    last_report = last_send = time.monotonic()

    def counting_send(data: bytes, *, encode: bool = True) -> None:
        nonlocal sent, late, longest, last_report, last_send
        send(data, encode=encode)
        now = time.monotonic()
        gap = now - last_send
        last_send = now
        sent += 1
        late += gap > 0.04
        longest = max(longest, gap)
        if now - last_report >= 10:
            connection = voice._connection
            log.debug(
                "sent %d voice packets in %.0f s; longest gap %.0f ms, %d gaps over 40 ms;"
                " DAVE session %s, encrypting %s",
                sent,
                now - last_report,
                longest * 1000,
                late,
                "present" if connection.dave_session else "absent",
                connection.can_encrypt,
            )
            sent = late = 0
            longest = 0.0
            last_report = now

    voice.send_audio_packet = counting_send


async def _resolve_user(client: discord.Client, follow: str | int | None) -> discord.User | None:
    """The user named by `follow`, or None (after printing why, if it was set)."""
    if follow is None:
        return None
    if follow == FOLLOW_OWNER:
        app = await client.application_info()
        owner = app.team.owner if app.team else app.owner
        if owner is None:
            print("Error: Couldn't find the bot's owner to follow; pass a user ID with -f")
        return owner
    try:
        return await client.fetch_user(int(follow))
    except discord.NotFound:
        print(f"Error: No Discord user with ID {follow} to follow")
        return None


async def _user_leaves(
    client: discord.Client, voice: discord.VoiceClient, user: discord.User
) -> None:
    """Return once `user` has been in the bot's channel and leaves it."""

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
                # One write: the level meter is printed from the event loop,
                # and if it landed between the word and its line break, its
                # carriage return would overwrite the word.
                print(f"\n{status}\n", end="", flush=True)
