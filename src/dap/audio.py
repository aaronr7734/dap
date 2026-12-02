"""Audio input: listing devices and streaming one to Discord."""

import math
import threading
from array import array
from dataclasses import dataclass
from pprint import pformat

import discord
import sounddevice as sd

from . import realtime
from .names import find_by_name

SAMPLE_RATE = 48000
FRAMES_PER_READ = SAMPLE_RATE // 50  # Discord reads 20 ms at a time
SAMPLE_BYTES = 2  # int16

# Host API 0 is the platform's native one (Core Audio on macOS).
NATIVE_HOST_API = 0

# Most audio kept waiting for Discord. The device and Discord's 20 ms timer
# run on different clocks, so the backlog slowly grows or shrinks; capping it
# keeps the delay from creeping up.
MAX_BUFFERED_SECONDS = 0.1

# Audio collected before reads begin, and again after the queue runs dry, so
# small delays in the device's callbacks don't reach Discord as gaps.
CUSHION_SECONDS = 0.04


@dataclass(frozen=True)
class InputDevice:
    index: int  # PortAudio's device index
    display_index: int  # the number shown by `dap -D`
    name: str
    channels: int

    @property
    def is_stereo(self) -> bool:
        return self.channels >= 2


class DeviceNotFoundError(Exception):
    def __init__(self):
        self.devices = sd.query_devices()
        self.host_apis = sd.query_hostapis()
        super().__init__("No Devices Found")

    def __str__(self):
        return f"Devices \n{self.devices} \n Host APIs \n{pformat(self.host_apis)}"


def list_input_devices() -> list[InputDevice]:
    """Input devices on the native host API, stereo first, then by name."""
    found = [
        (index, device["name"], device["max_input_channels"])
        for index, device in enumerate(sd.query_devices())
        if device["max_input_channels"] > 0 and device["hostapi"] == NATIVE_HOST_API
    ]
    if not found:
        raise DeviceNotFoundError()

    found.sort(key=lambda d: (d[2] < 2, d[1]))
    return [
        InputDevice(index=index, display_index=n, name=name, channels=channels)
        for n, (index, name, channels) in enumerate(found, start=1)
    ]


def find_device(spec: str) -> InputDevice | None:
    """Find a device by the number `dap -D` shows, or by part of its name."""
    devices = list_input_devices()
    if spec.isdigit():
        return next((d for d in devices if d.display_index == int(spec)), None)
    return find_by_name(spec, devices, lambda d: d.name)


class AudioQueue:
    """Audio waiting between the device's callback and Discord's reads.

    Thread-safe: the callback pushes on PortAudio's thread and Discord reads
    on its player thread.
    """

    def __init__(self, frame_bytes: int):
        self.frame_bytes = frame_bytes
        self.underruns = 0  # reads that had to be padded with silence
        self._pending = bytearray()
        self._ready = threading.Condition()
        self._primed = False
        self._discarding = False

    def push(self, data: bytes) -> None:
        with self._ready:
            if self._discarding:
                return
            self._pending += data
            limit = int(MAX_BUFFERED_SECONDS * SAMPLE_RATE) * self.frame_bytes
            excess = len(self._pending) - limit
            if excess > 0:
                excess += -excess % self.frame_bytes  # drop whole frames only
                del self._pending[:excess]
            self._ready.notify()

    def take(self, size: int) -> bytes:
        """Return `size` bytes of queued audio. Returns silence while the
        cushion fills, and pads with silence if the device falls behind."""
        cushion = int(CUSHION_SECONDS * SAMPLE_RATE) * self.frame_bytes
        with self._ready:
            if not self._primed:
                if len(self._pending) < size + cushion:
                    return bytes(size)
                # Start from exactly the cushion; reads only check every
                # 20 ms, so the queue may have overshot it by then.
                del self._pending[: len(self._pending) - size - cushion]
                self._primed = True
            self._ready.wait_for(lambda: len(self._pending) >= size, timeout=0.02)
            data = bytes(self._pending[:size])
            del self._pending[:size]
            if len(data) < size:
                self.underruns += 1
                self._primed = False
        return data + bytes(size - len(data))

    def set_discarding(self, discarding: bool) -> None:
        """While discarding, pushed audio is dropped. Either way the queue
        empties and refills its cushion, so nothing captured while discarding
        is sent later and the delay doesn't grow."""
        with self._ready:
            self._discarding = discarding
            self._pending.clear()
            self._primed = False

    def queued_frames(self) -> int:
        with self._ready:
            return len(self._pending) // self.frame_bytes


class PCMStream(discord.AudioSource):
    """Streams an input device to Discord as 48 kHz stereo 16-bit PCM.

    The device delivers audio through a callback into an AudioQueue, and
    Discord's 20 ms reads take from it. A blocking read of 20 ms at a time
    would overflow on devices that report very low latency, because PortAudio
    sizes its buffer from that latency; the overflows are heard as crackle.
    """

    def __init__(self, device: InputDevice):
        super().__init__()
        self.muted = False
        self.level = 0.0  # RMS of the latest read, 0 to 1; shown by the caller
        self._realtime_requested = False

        self._channels = min(device.channels, 2)
        self.queue = AudioQueue(self._channels * SAMPLE_BYTES)
        self._stream = None  # set first: discord.py calls cleanup() from __del__
        self._stream = sd.RawInputStream(
            device=device.index,
            samplerate=SAMPLE_RATE,
            channels=self._channels,
            dtype="int16",
            latency="low",
            callback=lambda indata, *_: self.queue.push(bytes(indata)),
        )
        self._stream.start()

    def read(self) -> bytes:
        # discord.py calls this from the thread that sends to Discord.
        if not self._realtime_requested:
            self._realtime_requested = True
            realtime.make_current_thread_realtime(period_ms=20, computation_ms=5)
        if self.muted:
            self.level = 0.0
            return bytes(FRAMES_PER_READ * 2 * SAMPLE_BYTES)
        data = self.queue.take(FRAMES_PER_READ * self.queue.frame_bytes)
        pcm, self.level = to_discord_pcm(data, self._channels)
        return pcm

    def toggle_mute(self) -> bool:
        self.muted = not self.muted
        self.queue.set_discarding(self.muted)
        return self.muted

    def cleanup(self) -> None:
        # discord.py calls this when the player stops and again when the
        # source is garbage collected; closing a closed stream makes
        # PortAudio report an error.
        if self._stream is not None and not self._stream.closed:
            self._stream.close()


def to_discord_pcm(data: bytes, channels: int) -> tuple[bytes, float]:
    """Convert mono or stereo int16 PCM to the stereo Discord expects.
    Also returns the audio's RMS level, from 0 to 1."""
    samples = array("h")
    samples.frombytes(data)
    level = math.sqrt(math.sumprod(samples, samples) / len(samples)) / 32767
    if channels == 1:
        stereo = array("h", bytes(len(samples) * 2 * SAMPLE_BYTES))
        stereo[0::2] = samples
        stereo[1::2] = samples
        samples = stereo
    return samples.tobytes(), level


def format_level(level: float, muted: bool = False) -> str:
    db = 20 * math.log10(level) if level >= 0.0001 else -96.0
    return f"Audio level: {db:6.1f} dB{' [MUTED]' if muted else ''}"
