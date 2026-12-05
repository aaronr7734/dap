"""Whether the Discord app on this computer is in a voice call.

Used by `dap --auto` to tell a voice channel joined from this computer apart
from one joined from a phone: Discord only opens the microphone while it is
in a call, and keeps it open while muted. (Its audio output also runs for
notification sounds, so output alone doesn't mean a call.)

macOS 14 and later only, through Core Audio's per-process audio state. Other
platforms could report the same thing through their own audio APIs.
"""

import ctypes
import math
import platform
import sys
import threading
import time

# Bundle ID prefix shared by Discord, Discord PTB and Discord Canary.
DISCORD_BUNDLE_PREFIX = "com.hnc.Discord"


def is_supported() -> bool:
    if sys.platform != "darwin":
        return False
    major = int(platform.mac_ver()[0].split(".")[0] or 0)
    return major >= 14


def discord_in_call() -> bool:
    """True if any Discord process is using audio input."""
    return any(_running_input(process) for process in _discord_processes())


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


_PROCESS_OBJECT_LIST = _fourcc("prs#")
_PROCESS_BUNDLE_ID = _fourcc("pbid")
_PROCESS_RUNNING_INPUT = _fourcc("piri")
_SCOPE_GLOBAL = _fourcc("glob")
_SYSTEM_OBJECT = 1
_UTF8 = 0x08000100


class _Address(ctypes.Structure):
    _fields_ = [
        ("selector", ctypes.c_uint32),
        ("scope", ctypes.c_uint32),
        ("element", ctypes.c_uint32),
    ]


_core_audio = None
_core_foundation = None


def _libraries():
    global _core_audio, _core_foundation
    if _core_audio is None:
        _core_audio = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        _core_foundation = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        for name in ("AudioObjectGetPropertyDataSize", "AudioObjectGetPropertyData"):
            getattr(_core_audio, name).restype = ctypes.c_int32
        _core_foundation.CFStringGetCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_long,
            ctypes.c_uint32,
        ]
        _core_foundation.CFRelease.argtypes = [ctypes.c_void_p]
    return _core_audio, _core_foundation


def _get(object_id: int, selector: int, value) -> bool:
    core_audio, _ = _libraries()
    address = _Address(selector, _SCOPE_GLOBAL, 0)
    size = ctypes.c_uint32(ctypes.sizeof(value))
    status = core_audio.AudioObjectGetPropertyData(
        object_id, ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(value)
    )
    return status == 0


def _process_objects() -> list[int]:
    """Core Audio's object for each of its client processes."""
    core_audio, _ = _libraries()
    address = _Address(_PROCESS_OBJECT_LIST, _SCOPE_GLOBAL, 0)
    size = ctypes.c_uint32(0)
    if core_audio.AudioObjectGetPropertyDataSize(
        _SYSTEM_OBJECT, ctypes.byref(address), 0, None, ctypes.byref(size)
    ):
        return []
    ids = (ctypes.c_uint32 * (size.value // 4))()
    if core_audio.AudioObjectGetPropertyData(
        _SYSTEM_OBJECT, ctypes.byref(address), 0, None, ctypes.byref(size), ids
    ):
        return []
    return list(ids)


def _bundle_id(process: int) -> str:
    _, core_foundation = _libraries()
    bundle_ref = ctypes.c_void_p()
    bundle = ""
    if _get(process, _PROCESS_BUNDLE_ID, bundle_ref) and bundle_ref.value:
        buffer = ctypes.create_string_buffer(512)
        if core_foundation.CFStringGetCString(bundle_ref, buffer, len(buffer), _UTF8):
            bundle = buffer.value.decode()
        core_foundation.CFRelease(bundle_ref)
    return bundle


def _running_input(process: int) -> bool:
    running_input = ctypes.c_uint32()
    return _get(process, _PROCESS_RUNNING_INPUT, running_input) and bool(running_input.value)


# Asking a process whether it is running input makes coreaudiod do real work,
# about a millisecond per process on a quiet Mac and more on one that sees many
# AirPlay devices, so only Discord's processes are asked. Bundle IDs are kept
# by process object, and an empty one is read again on the next poll in case
# the process reports it later. Object IDs can be reused after coreaudiod
# restarts, so every BUNDLE_REFRESH_SECONDS all of them are read again.
BUNDLE_REFRESH_SECONDS = 5.0
_bundles: dict[int, str] = {}
_bundles_read_at = -math.inf
_bundles_lock = threading.Lock()


def _discord_processes() -> list[int]:
    global _bundles, _bundles_read_at
    with _bundles_lock:
        now = time.monotonic()
        known = _bundles
        if now - _bundles_read_at >= BUNDLE_REFRESH_SECONDS:
            known = {}
            _bundles_read_at = now
        _bundles = {
            process: known.get(process) or _bundle_id(process) for process in _process_objects()
        }
        return [
            process
            for process, bundle in _bundles.items()
            if bundle.startswith(DISCORD_BUNDLE_PREFIX)
        ]
