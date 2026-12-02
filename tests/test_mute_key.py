"""The mute key's announcement. The level meter is printed from the event loop
while keys are read on another thread, so the announcement must reach the
terminal in one write: if the meter landed between the word and its line
break, the meter's carriage return would overwrite the word."""

import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from dap import voice

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="select() needs a Unix pipe")


def test_mute_announcement_is_one_write(monkeypatch):
    read_end, write_end = os.pipe()
    writes = []
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(fileno=lambda: read_end))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(write=writes.append, flush=lambda: None))
    key = voice._MuteKey(SimpleNamespace(toggle_mute=lambda: True))
    reader = threading.Thread(target=key._read_keys)
    reader.start()
    try:
        os.write(write_end, b"m")
        deadline = time.monotonic() + 5
        while not writes and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        key._stop.set()
        reader.join()
        os.close(read_end)
        os.close(write_end)
    assert "\nMUTED\n" in writes, writes
