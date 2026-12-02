import sys
import threading

import pytest

from dap import realtime


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_time_constraint_policy_is_granted():
    result = {}
    thread = threading.Thread(
        target=lambda: result.update(ok=realtime.make_current_thread_realtime(20, 5))
    )
    thread.start()
    thread.join()
    assert result["ok"]


def test_does_nothing_elsewhere(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert realtime.make_current_thread_realtime(20, 5) is False
