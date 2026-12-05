import sys

import pytest

from dap import presence

macos_14 = pytest.mark.skipif(not presence.is_supported(), reason="needs macOS 14 or later")


@pytest.fixture(autouse=True)
def fresh_bundles(monkeypatch):
    monkeypatch.setattr(presence, "_bundles", {})
    monkeypatch.setattr(presence, "_bundles_read_at", float("-inf"))


@macos_14
def test_reads_core_audio_process_list():
    processes = presence._process_objects()
    assert processes  # this test process itself is an audio client
    assert all(isinstance(presence._bundle_id(process), str) for process in processes)
    assert isinstance(presence.discord_in_call(), bool)


class FakeCoreAudio:
    def __init__(self, monkeypatch, bundles, running):
        self.bundles = dict(bundles)
        self.running = set(running)
        self.bundle_reads = []
        self.input_reads = []
        self.now = 0.0
        monkeypatch.setattr(presence, "_process_objects", lambda: list(self.bundles))
        monkeypatch.setattr(presence, "_bundle_id", self.bundle_id)
        monkeypatch.setattr(presence, "_running_input", self.running_input)
        monkeypatch.setattr(presence.time, "monotonic", lambda: self.now)

    def bundle_id(self, process):
        self.bundle_reads.append(process)
        return self.bundles[process]

    def running_input(self, process):
        self.input_reads.append(process)
        return process in self.running


def test_asks_only_discord_processes_about_input(monkeypatch):
    audio = FakeCoreAudio(
        monkeypatch,
        {1: "com.apple.airplay", 2: "com.hnc.Discord", 3: "com.hnc.Discord.helper.Renderer"},
        running={1, 3},
    )
    assert presence.discord_in_call()
    assert audio.input_reads == [2, 3]


def test_reads_each_bundle_id_once_until_the_refresh(monkeypatch):
    audio = FakeCoreAudio(monkeypatch, {1: "com.apple.airplay", 2: "com.hnc.Discord"}, running=())
    assert not presence.discord_in_call()
    audio.bundles[3] = "com.hnc.Discord.helper.Renderer"
    audio.running.add(3)
    assert presence.discord_in_call()
    assert audio.bundle_reads == [1, 2, 3]

    # After coreaudiod restarts, an object ID can belong to another process.
    audio.bundles = {1: "com.hnc.Discord.helper.Renderer", 2: "com.apple.airplay"}
    audio.running = {1}
    audio.now += presence.BUNDLE_REFRESH_SECONDS
    assert presence.discord_in_call()
    assert audio.bundle_reads == [1, 2, 3, 1, 2]


def test_forgets_processes_that_leave(monkeypatch):
    audio = FakeCoreAudio(monkeypatch, {1: "com.hnc.Discord"}, running={1})
    assert presence.discord_in_call()
    del audio.bundles[1]
    assert not presence.discord_in_call()
    assert presence._bundles == {}


def test_unsupported_elsewhere(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert not presence.is_supported()
