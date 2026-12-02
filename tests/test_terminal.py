"""dap puts the terminal in cbreak mode for the mute key; it must restore it
on every exit. These run dap's entry point in a pseudo-terminal."""

import os
import subprocess
import sys
import textwrap

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a Unix terminal")

PROGRAM = textwrap.dedent(
    """
    import asyncio, os, signal, subprocess, sys, tty
    from dap import app, voice

    PENDIN = 0x20000000  # transient kernel marker, not a setting

    def settings():
        out = subprocess.run(["stty", "-g"], stdin=sys.stdin, capture_output=True, text=True)
        fields = out.stdout.strip().split(":")
        return [f"lflag={int(f[6:], 16) & ~PENDIN:x}" if f.startswith("lflag=") else f
                for f in fields]

    class Stream:
        def toggle_mute(self):
            return True

    async def ctrl_c_while_streaming(args):
        with voice._MuteKey(Stream()):
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(5)

    async def cbreak_left_on(args):
        tty.setcbreak(sys.stdin.fileno())
        raise KeyboardInterrupt

    before = settings()
    app.run_async = {"streaming": ctrl_c_while_streaming, "left_on": cbreak_left_on}[sys.argv[1]]
    sys.argv = ["dap"]
    try:
        app.run()
    except SystemExit:
        pass
    print("RESTORED" if settings() == before else "CHANGED")
    """
)


@pytest.mark.parametrize("case", ["streaming", "left_on"])
def test_terminal_restored(case):
    controller, terminal = os.openpty()
    process = subprocess.Popen(
        [sys.executable, "-c", PROGRAM, case],
        stdin=terminal,
        stdout=terminal,
        stderr=terminal,
        start_new_session=True,
    )
    os.close(terminal)
    output = b""
    while True:
        try:
            chunk = os.read(controller, 4096)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
    process.wait(timeout=30)
    assert b"RESTORED" in output, output.decode(errors="replace")
