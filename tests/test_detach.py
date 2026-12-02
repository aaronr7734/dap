import os
import signal
import subprocess
import sys

import pytest

from dap import detach


def test_only_detaches_on_macos_from_a_terminal(monkeypatch):
    monkeypatch.delenv(detach.LAUNCHED_ENV, raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert detach.should_detach()
    monkeypatch.setenv(detach.LAUNCHED_ENV, "/tmp/status")
    assert not detach.should_detach()  # already the launched dap
    monkeypatch.delenv(detach.LAUNCHED_ENV)
    monkeypatch.setattr(sys, "platform", "linux")
    assert not detach.should_detach()


def test_launched_dap_reports_its_exit_status(tmp_path, monkeypatch):
    status_file = tmp_path / "status"
    monkeypatch.setenv(detach.LAUNCHED_ENV, str(status_file))
    detach.record_exit_status(130)
    assert status_file.read_text() == "130"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_launcher_runs_its_program_and_passes_on_the_exit_status(tmp_path, monkeypatch):
    monkeypatch.setattr(detach, "SUPPORT_DIR", tmp_path)
    monkeypatch.setattr(detach, "LAUNCHER", tmp_path / "dap")
    launcher = detach._ensure_launcher()
    if launcher is None:
        pytest.skip("no C compiler")
    assert os.access(launcher, os.X_OK)
    result = subprocess.run([launcher, "/bin/sh", "-c", "exit 7"])
    assert result.returncode == 7
    assert detach._ensure_launcher() == launcher  # reused, not rebuilt


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_launcher_passes_on_signals(tmp_path, monkeypatch):
    monkeypatch.setattr(detach, "SUPPORT_DIR", tmp_path)
    monkeypatch.setattr(detach, "LAUNCHER", tmp_path / "dap")
    launcher = detach._ensure_launcher()
    if launcher is None:
        pytest.skip("no C compiler")
    child = (
        "import signal, sys, time\n"
        "signal.signal(signal.SIGHUP, lambda *_: sys.exit(42))\n"
        "print('ready', flush=True)\n"
        "time.sleep(10)\n"
    )
    process = subprocess.Popen(
        [launcher, sys.executable, "-c", child], stdout=subprocess.PIPE, text=True
    )
    assert process.stdout.readline().strip() == "ready"
    process.send_signal(signal.SIGHUP)
    assert process.wait(timeout=5) == 42
