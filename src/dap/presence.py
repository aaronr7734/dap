"""Whether the Discord app on this computer is in a voice call.

Used by `dap --auto` to tell a voice channel joined from this computer apart
from one joined from a phone: Discord only opens the microphone while it is
in a call, and keeps it open while muted. (Its audio output also runs for
notification sounds, so output alone doesn't mean a call.)

macOS 14 and later only, through Core Audio's per-process audio state. Other
platforms could report the same thing through their own audio APIs.
"""

import ctypes
import platform
import sys

# Bundle ID prefix shared by Discord, Discord PTB and Discord Canary.
DISCORD_BUNDLE_PREFIX = "com.hnc.Discord"


def is_supported() -> bool:
    if sys.platform != "darwin":
        return False
    major = int(platform.mac_ver()[0].split(".")[0] or 0)
    return major >= 14


def discord_in_call() -> bool:
    """True if any Discord process is using audio input."""
    return any(
        bundle.startswith(DISCORD_BUNDLE_PREFIX) and running_input
        for bundle, running_input, _ in _audio_processes()
    )


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


_PROCESS_OBJECT_LIST = _fourcc("prs#")
_PROCESS_BUNDLE_ID = _fourcc("pbid")
_PROCESS_RUNNING_INPUT = _fourcc("piri")
_PROCESS_RUNNING_OUTPUT = _fourcc("piro")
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


def _audio_processes() -> list[tuple[str, bool, bool]]:
    """(bundle ID, running input, running output) for each audio client."""
    core_audio, core_foundation = _libraries()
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

    processes = []
    for process in ids:
        bundle_ref = ctypes.c_void_p()
        bundle = ""
        if _get(process, _PROCESS_BUNDLE_ID, bundle_ref) and bundle_ref.value:
            buffer = ctypes.create_string_buffer(512)
            if core_foundation.CFStringGetCString(bundle_ref, buffer, len(buffer), _UTF8):
                bundle = buffer.value.decode()
            core_foundation.CFRelease(bundle_ref)
        running_input, running_output = ctypes.c_uint32(), ctypes.c_uint32()
        _get(process, _PROCESS_RUNNING_INPUT, running_input)
        _get(process, _PROCESS_RUNNING_OUTPUT, running_output)
        processes.append((bundle, bool(running_input.value), bool(running_output.value)))
    return processes
