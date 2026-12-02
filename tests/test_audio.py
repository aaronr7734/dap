from array import array

from dap.audio import (
    CUSHION_SECONDS,
    FRAMES_PER_READ,
    MAX_BUFFERED_SECONDS,
    SAMPLE_RATE,
    AudioQueue,
    format_level,
    to_discord_pcm,
)

STEREO = 4  # bytes per stereo int16 frame
READ = FRAMES_PER_READ * STEREO
CUSHION_FRAMES = int(CUSHION_SECONDS * SAMPLE_RATE)


def frames(count, value=1000):
    return array("h", [value] * (count * 2)).tobytes()


def test_silence_until_the_cushion_fills_then_exactly_the_cushion_remains():
    queue = AudioQueue(STEREO)
    queue.push(frames(FRAMES_PER_READ))
    assert queue.take(READ) == bytes(READ)  # cushion not full yet
    queue.push(frames(CUSHION_FRAMES + 500))  # overshoot
    assert queue.take(READ) == frames(FRAMES_PER_READ)
    assert queue.queued_frames() == CUSHION_FRAMES


def test_backlog_is_capped():
    queue = AudioQueue(STEREO)
    queue.push(frames(SAMPLE_RATE))  # a whole second
    assert queue.queued_frames() == int(MAX_BUFFERED_SECONDS * SAMPLE_RATE)


def test_underrun_pads_with_silence_and_refills_the_cushion():
    queue = AudioQueue(STEREO)
    queue.push(frames(FRAMES_PER_READ + CUSHION_FRAMES))
    for _ in range(3):  # one read plus the cushion's worth
        assert queue.take(READ) == frames(FRAMES_PER_READ)
    queue.push(frames(FRAMES_PER_READ // 2))
    data = queue.take(READ)  # only half a read is there
    assert data == frames(FRAMES_PER_READ // 2) + bytes(READ // 2)
    assert queue.underruns == 1
    queue.push(frames(FRAMES_PER_READ))
    assert queue.take(READ) == bytes(READ)  # waiting for the cushion again


def test_nothing_captured_while_discarding_is_sent_later():
    queue = AudioQueue(STEREO)
    queue.push(frames(FRAMES_PER_READ + CUSHION_FRAMES))
    queue.set_discarding(True)
    queue.push(frames(FRAMES_PER_READ, value=7777))
    assert queue.queued_frames() == 0
    queue.set_discarding(False)
    assert queue.take(READ) == bytes(READ)


def test_mono_is_duplicated_to_stereo():
    mono = array("h", range(FRAMES_PER_READ)).tobytes()
    pcm, _ = to_discord_pcm(mono, channels=1)
    stereo = array("h")
    stereo.frombytes(pcm)
    assert stereo[0:6].tolist() == [0, 0, 1, 1, 2, 2]


def test_level():
    _, level = to_discord_pcm(frames(FRAMES_PER_READ, 32767), channels=2)
    assert level > 0.99
    _, level = to_discord_pcm(bytes(READ), channels=2)
    assert level == 0
    assert "-96.0 dB [MUTED]" in format_level(0, muted=True)
