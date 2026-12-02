import sys

import pytest

from dap import presence

pytestmark = pytest.mark.skipif(not presence.is_supported(), reason="needs macOS 14 or later")


def test_reads_core_audio_process_list():
    processes = presence._audio_processes()
    assert processes  # this test process itself is an audio client
    assert all(isinstance(b, str) and isinstance(i, bool) for b, i, _ in processes)
    assert isinstance(presence.discord_in_call(), bool)


def test_unsupported_elsewhere(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert not presence.is_supported()
