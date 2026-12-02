"""The dap command line."""

import argparse
import asyncio
import logging
import signal
import sys
import termios

import discord

from . import audio, config, detach, presence, voice

log = logging.getLogger("dap")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dap",
        description="Stream an audio input device into a Discord voice channel",
        epilog="Examples:\n"
        "  Query devices:         %(prog)s -D\n"
        "  Query channels:        %(prog)s -C\n"
        "  Connect and stream:    %(prog)s -c 1 -d 1\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-t",
        "--token",
        help="Discord bot token (or set DAP_TOKEN, or save it in ~/.config/dap/token)",
    )
    parser.add_argument(
        "-f",
        "--follow",
        metavar="WHO",
        help="Leave when this user leaves the channel: 'owner' (the bot's owner, the"
        " default), a Discord user ID, or 'off'. Can also be set in"
        " ~/.config/dap/config.toml",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Enable verbose logging to discord.log"
    )

    connect = parser.add_argument_group("Connection")
    connect.add_argument(
        "-c", "--channel", help="Voice channel index, name, or Discord channel ID (from -C)"
    )
    connect.add_argument("-d", "--device", help="Audio input device index or name (from -D)")
    connect.add_argument(
        "-a",
        "--auto",
        action="store_true",
        help="Instead of -c, wait for the followed user (see -f) to join a voice channel"
        " from this computer, join them, and repeat (macOS 14 or later)",
    )

    query = parser.add_argument_group("Discovery")
    query.add_argument(
        "-D",
        "--devices",
        action="store_true",
        help="List all compatible audio input devices with indices",
    )
    query.add_argument(
        "-C",
        "--channels",
        action="store_true",
        help="List all voice channels with indices (requires bot token)",
    )
    return parser


def print_devices() -> None:
    devices = audio.list_input_devices()
    stereo = [d for d in devices if d.is_stereo]
    mono = [d for d in devices if not d.is_stereo]

    if stereo:
        print("Stereo Audio Input Devices:\n")
        for device in stereo:
            print(f"  [{device.display_index}] {device.name}")

    if mono:
        if stereo:
            print("\n" + "─" * 60)
            print("For the sake of completeness, mono devices are supported too...")
            print(
                "Though why you'd use this when Discord already streams mono natively is beyond me."
            )
            print("─" * 60 + "\n")
        print("Mono Audio Input Devices:\n")
        for device in mono:
            print(f"  [{device.display_index}] {device.name}")

    first = devices[0]
    print(f'\nHint: Use -d {first.display_index} or -d "{first.name}"')
    print(f'      (Partial names work too, e.g., -d "{voice.partial_name_example(first.name)}")')


def parse_follow(value: str | int) -> str | int | None:
    """Turn a follow setting into FOLLOW_OWNER, a user ID, or None for off."""
    text = str(value).strip().lower()
    if text == "off":
        return None
    if text == voice.FOLLOW_OWNER:
        return voice.FOLLOW_OWNER
    if text.isdigit():
        return int(text)
    raise ValueError(f"follow must be 'owner', 'off' or a Discord user ID, not {value!r}")


def ask_for_token() -> str | None:
    print("No Discord bot token found.")
    print("\nWant to paste your token now? We'll securely store it at ~/.config/dap/token")
    print("(You can also use a DAP_TOKEN environment variable or the -t flag)")
    try:
        if input("\nPaste your token now? (y/n): ").strip().lower() != "y":
            print("Exiting. Run again with a token to continue.")
            return None
        token = input("Discord bot token: ").strip()
    except (KeyboardInterrupt, EOFError):
        print("\nExiting.")
        return None
    if not token:
        print("No token entered. Exiting.")
        return None
    config.save_token(token)
    print("✓ Token saved! You won't need to enter it again.\n")
    return token


async def run_async(args: argparse.Namespace) -> int:
    if args.devices:
        print_devices()
        return 0

    if args.auto:
        if args.channel is not None:
            print("Error: -a joins whichever channel you join, so it doesn't take -c")
            return 1
        if not presence.is_supported():
            print("Error: -a needs macOS 14 or later")
            return 1
    if not args.channels and args.device is None:
        print("Error: -d (device) is required to connect")
        print("Run with -h for help")
        return 1
    if not args.channels and not args.auto and args.channel is None:
        print("Error: -c (channel) is required to connect, or use -a")
        print("Run with -h for help")
        return 1

    device = channel = None
    if not args.channels:
        # Check these before connecting to Discord.
        device = audio.find_device(args.device)
        if device is None:
            print(f"Error: Device '{args.device}' not found")
            print("Run with -D to see available devices")
            return 1
    if not args.channels and not args.auto:
        channel = voice.resolve_channel(args.channel)
        if channel is None:
            if config.load_channels() is None:
                print("Error: No cached channel list. Run with -C first to cache channels.")
            else:
                print(f"Error: Channel '{args.channel}' not found")
                print("Run with -C to see available channels")
            return 1

    follow = None
    if not args.channels:
        try:
            follow = parse_follow(args.follow or config.load_settings().get("follow", "owner"))
        except ValueError as error:
            print(f"Error: {error}")
            return 1
    if args.auto and follow is None:
        print("Error: -a needs someone to follow, so it can't be used with -f off")
        return 1

    token = config.load_token(args.token) or ask_for_token()
    if token is None:
        return 1

    intents = discord.Intents.default()
    intents.guilds = True
    intents.voice_states = True
    client = discord.Client(intents=intents)

    # The first Ctrl-C closes the Discord connection, which ends everything
    # in order: discord.py can absorb the task cancellation asyncio would use
    # instead. A second Ctrl-C goes back to the default and stops at once.
    loop = asyncio.get_running_loop()
    interrupted = False
    closing: asyncio.Task | None = None  # kept so the task isn't garbage collected

    def on_interrupt() -> None:
        nonlocal interrupted, closing
        interrupted = True
        loop.remove_signal_handler(signal.SIGINT)
        print("\nDisconnecting...")
        closing = loop.create_task(client.close())

    loop.add_signal_handler(signal.SIGINT, on_interrupt)

    try:
        if args.channels:
            try:
                await voice.list_channels(client, token)
            except Exception:
                if interrupted:  # Ctrl-C closes the connection under it
                    return 130
                raise
            return 0

        print("Connecting...")
        print("(This may take a few seconds)\n")
        if args.auto:
            session = voice.auto_stream(client, device, follow)
        else:
            session = voice.stream_to_channel(client, channel[0], device, follow)
        streamer = asyncio.create_task(session)
        try:
            await client.start(token)
        except Exception:
            streamer.cancel()
            if interrupted:  # Ctrl-C during login closes the connection under it
                return 130
            raise
        except BaseException:
            streamer.cancel()
            raise
        # client.start() returns once the client is closed. Usually the
        # streamer closed it and is just finishing up, so wait for its result.
        # If something else closed the client first, the streamer is still
        # waiting for Discord; give it a moment, then give up on it.
        try:
            status = await asyncio.wait_for(streamer, timeout=1 if interrupted else 5)
            return 130 if interrupted else status
        except TimeoutError:
            if interrupted:
                return 130
            print("Error: The connection to Discord closed before streaming started")
            return 1
        except Exception as error:
            log.debug("Streaming failed", exc_info=True)
            print(f"Error: {error}")
            return 1
    except discord.LoginFailure:
        print("Login Failed: Please check if the token is correct")
        return 1
    finally:
        if not interrupted:
            loop.remove_signal_handler(signal.SIGINT)
        if not client.is_closed():
            await client.close()


def setup_logging(verbose: bool) -> None:
    if not verbose:
        return
    handler = logging.FileHandler(filename="discord.log", encoding="utf-8", mode="w")
    handler.setFormatter(logging.Formatter("%(asctime)s:%(levelname)s:%(name)s: %(message)s"))
    for name in ("discord", "dap"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.DEBUG)
        logger.addHandler(handler)


def run() -> None:
    """Entry point for the dap command."""
    args = build_parser().parse_args()
    streaming = not args.devices and not args.channels and (args.channel or args.auto)
    if streaming and detach.should_detach():
        status = detach.run_detached(sys.argv[1:])
        if status is not None:
            sys.exit(status)

    setup_logging(args.verbose)

    # Streaming puts the terminal in cbreak mode for the mute key. Whatever
    # way dap exits, put the terminal back as it was.
    saved_terminal = termios.tcgetattr(sys.stdin) if sys.stdin.isatty() else None
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(sig, lambda *_: sys.exit(1))
    status = 1
    try:
        status = asyncio.run(run_async(args))
    except KeyboardInterrupt:
        print("\nStopped.")
        status = 130
    except audio.DeviceNotFoundError as error:
        print(error)
    finally:
        if saved_terminal is not None:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved_terminal)
        detach.record_exit_status(status)
    sys.exit(status)
