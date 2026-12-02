"""Run dap outside the terminal's app on macOS, so Game Mode doesn't throttle it.

While a full-screen game has focus, macOS throttles every other app together
with everything it launched: a dap started from a terminal had all its
threads, real-time ones included, dropped to priority 4, and its packets to
Discord stalled for over 100 ms at a time. Processes that launchd starts
directly don't belong to an app and aren't throttled.

So a streaming dap started from a terminal asks launchd to start a second
dap, connected to the same terminal, and waits for it, passing Ctrl-C on.
launchd starts it through a small compiled launcher. macOS then credits
microphone access to the launcher (shown as "dap") rather than to the
Python interpreter, which would let any Python script use the microphone.
"""

import hashlib
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

# Set in the environment of the dap that launchd starts.
LAUNCHED_ENV = "DAP_LAUNCHED"

SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "dap"
LAUNCHER = SUPPORT_DIR / "dap"

# Starts the program given as its arguments and passes on the signals
# launchd delivers. As the child's parent it stays the process macOS holds
# responsible for the child's microphone use.
LAUNCHER_SOURCE = r"""
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>

extern char **environ;
static pid_t child;

static void forward(int sig) {
    if (child > 0) kill(child, sig);
}

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    signal(SIGINT, forward);
    signal(SIGTERM, forward);
    signal(SIGHUP, forward);
    if (posix_spawn(&child, argv[1], NULL, NULL, argv + 1, environ) != 0) {
        perror("dap launcher");
        return 127;
    }
    int status;
    while (waitpid(child, &status, 0) < 0) {
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
"""

# Environment the launched dap needs; launchd starts jobs with almost none.
PASSED_ENV = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TERM", "TMPDIR", "DAP_TOKEN")


def should_detach() -> bool:
    return (
        sys.platform == "darwin"
        and not os.environ.get(LAUNCHED_ENV)
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )


def run_detached(argv: list[str]) -> int | None:
    """Run dap with `argv` under launchd and return its exit status, or None
    if that isn't possible (dap then runs in this process as before)."""
    launcher = _ensure_launcher()
    if launcher is None:
        return None

    tty = os.ttyname(sys.stdin.fileno())
    label = f"dap.session.{os.getpid()}"
    domain = f"gui/{os.getuid()}"
    with tempfile.TemporaryDirectory(prefix="dap-") as work:
        status_file = Path(work) / "status"
        plist = Path(work) / f"{label}.plist"
        environment = {name: os.environ[name] for name in PASSED_ENV if name in os.environ}
        environment[LAUNCHED_ENV] = str(status_file)
        plist.write_bytes(
            plistlib.dumps(
                {
                    "Label": label,
                    "ProgramArguments": [str(launcher), sys.executable, "-m", "dap", *argv],
                    "EnvironmentVariables": environment,
                    "WorkingDirectory": os.getcwd(),
                    "StandardInPath": tty,
                    "StandardOutPath": tty,
                    "StandardErrorPath": tty,
                    "ProcessType": "Interactive",
                    "RunAtLoad": True,
                }
            )
        )
        saved_terminal = termios.tcgetattr(sys.stdin)

        def forward(sig, _frame):
            _launchctl("kill", signal.Signals(sig).name, f"{domain}/{label}")

        previous = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            if _launchctl("bootstrap", domain, str(plist)) != 0:
                return None
            while _job_state(f"{domain}/{label}") not in (None, "not running"):
                time.sleep(0.2)
            try:
                return int(status_file.read_text())
            except (OSError, ValueError):
                return 1
        finally:
            _launchctl("bootout", f"{domain}/{label}")
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved_terminal)


def record_exit_status(status: int) -> None:
    """In the launched dap, report the exit status to the waiting one."""
    if path := os.environ.get(LAUNCHED_ENV):
        Path(path).write_text(str(status))


def _ensure_launcher() -> Path | None:
    """Build the launcher if it's missing or out of date."""
    digest = hashlib.sha256(LAUNCHER_SOURCE.encode()).hexdigest()
    stamp = SUPPORT_DIR / "launcher.sha256"
    if LAUNCHER.exists() and stamp.exists() and stamp.read_text() == digest:
        return LAUNCHER
    compiler = shutil.which("cc")
    if compiler is None:
        print("Note: no C compiler found, so dap can't avoid Game Mode throttling.")
        print("Install Xcode's command-line tools with: xcode-select --install")
        return None
    SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "launcher.c"
        source.write_text(LAUNCHER_SOURCE)
        built = Path(work) / "dap"
        steps = [
            [compiler, "-O2", "-o", str(built), str(source)],
            ["codesign", "--force", "--sign", "-", "--identifier", "dap", str(built)],
        ]
        for step in steps:
            if subprocess.run(step, capture_output=True).returncode != 0:
                print("Note: couldn't build dap's launcher; running without Game Mode protection.")
                return None
        shutil.move(built, LAUNCHER)
    stamp.write_text(digest)
    return LAUNCHER


def _launchctl(*args: str) -> int:
    return subprocess.run(["launchctl", *args], capture_output=True).returncode


def _job_state(target: str) -> str | None:
    """The job's launchd state ("running", "not running", ...), or None if
    launchd doesn't know it."""
    result = subprocess.run(["launchctl", "print", target], capture_output=True, text=True)
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if line.strip().startswith("state = "):
            return line.split("=", 1)[1].strip()
    return None
