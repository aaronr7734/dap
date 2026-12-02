"""Run dap outside the terminal's app on macOS, so Game Mode doesn't throttle it.

While a full-screen game has focus, macOS throttles every other app together
with everything it launched: a dap started from a terminal had all its
threads, real-time ones included, dropped to priority 4, and its packets to
Discord stalled for over 100 ms at a time. Processes that launchd starts
directly don't belong to an app and aren't throttled.

So a streaming dap started from a terminal asks launchd to start a second
dap, connected to the same terminal, and waits for it, passing on signals.
launchd starts it through a small compiled launcher. macOS then credits
microphone access to the launcher (shown as "dap") rather than to the
Python interpreter, which would let any Python script use the microphone.
"""

import hashlib
import os
import plistlib
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

# Set in the environment of the dap that launchd starts: where it reports
# its exit status.
LAUNCHED_ENV = "DAP_LAUNCHED"

SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "dap"
LAUNCHER = SUPPORT_DIR / "dap"

# Starts the program given as its arguments and passes on the signals it
# receives. As the child's parent it stays the process macOS holds
# responsible for the child's microphone use. Signals are blocked until the
# child exists, so none arriving during the spawn are lost.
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
    int signals[] = {SIGINT, SIGTERM, SIGHUP, SIGQUIT};
    sigset_t blocked, empty;
    sigemptyset(&blocked);
    sigemptyset(&empty);
    for (int i = 0; i < 4; i++) {
        sigaddset(&blocked, signals[i]);
        signal(signals[i], forward);
    }
    sigprocmask(SIG_BLOCK, &blocked, NULL);

    posix_spawnattr_t attributes;
    posix_spawnattr_init(&attributes);
    posix_spawnattr_setsigmask(&attributes, &empty);
    posix_spawnattr_setflags(&attributes, POSIX_SPAWN_SETSIGMASK);
    int failed = posix_spawn(&child, argv[1], NULL, &attributes, argv + 1, environ);
    sigprocmask(SIG_UNBLOCK, &blocked, NULL);
    if (failed) {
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

# Signals passed on to the launched dap. Its terminal is the same, but it is
# in a different session, so the kernel doesn't send it these itself.
FORWARDED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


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
    try:
        launcher = _ensure_launcher()
    except KeyboardInterrupt:
        return 130
    if launcher is None:
        return None

    label = f"dap.session.{os.getpid()}"
    target = f"gui/{os.getuid()}/{label}"
    with tempfile.TemporaryDirectory(prefix="dap-") as work:
        status_file = Path(work) / "status"
        plist = Path(work) / f"{label}.plist"
        plist.write_bytes(plistlib.dumps(_job(label, launcher, argv, status_file)))
        saved_terminal = termios.tcgetattr(sys.stdin)
        # Suspending dap's terminal side while the session keeps streaming
        # would leave the session reading keys meant for the shell.
        previous = {signal.SIGTSTP: signal.signal(signal.SIGTSTP, signal.SIG_IGN)}
        try:
            if _launchctl("bootstrap", f"gui/{os.getuid()}", str(plist)) != 0:
                print("Note: launchd couldn't start dap, so it runs without Game Mode protection.")
                return None

            def forward(sig, _frame):
                _launchctl("kill", signal.Signals(sig).name, target)

            for sig in FORWARDED:
                previous[sig] = signal.signal(sig, forward)
            _wait_for_exit(target)
            try:
                return int(status_file.read_text())
            except (OSError, ValueError):
                code = _job_field(target, "last exit code")
                print(f"dap's session ended without reporting a status (launchd: {code}).")
                return 1
        finally:
            _launchctl("bootout", target)
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved_terminal)


def record_exit_status(status: int) -> None:
    """In the launched dap, report the exit status to the waiting one."""
    if path := os.environ.get(LAUNCHED_ENV):
        Path(path).write_text(str(status))


def _job(label: str, launcher: Path, argv: list[str], status_file: Path) -> dict:
    tty = os.ttyname(sys.stdin.fileno())
    environment = {name: os.environ[name] for name in PASSED_ENV if name in os.environ}
    environment[LAUNCHED_ENV] = str(status_file)
    return {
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


def _wait_for_exit(target: str) -> None:
    """Wait until the job's process exits, using the kernel's exit
    notification rather than repeatedly asking launchd."""
    deadline = time.monotonic() + 5
    pid = None
    while pid is None:
        if (value := _job_field(target, "pid")) is not None:
            pid = int(value)
        elif _job_field(target, "last exit code") is not None or time.monotonic() > deadline:
            return  # already exited, or never started
        else:
            time.sleep(0.05)
    queue = select.kqueue()
    try:
        exit_event = select.kevent(
            pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD, fflags=select.KQ_NOTE_EXIT
        )
        queue.control([exit_event], 0)
        while not queue.control(None, 1, None):
            pass  # woken by a forwarded signal; keep waiting
    except ProcessLookupError:
        pass  # exited before we started watching
    finally:
        queue.close()


def _ensure_launcher() -> Path | None:
    """Build the launcher if it's missing or out of date."""
    digest = hashlib.sha256(LAUNCHER_SOURCE.encode()).hexdigest()
    stamp = SUPPORT_DIR / "launcher.sha256"
    if LAUNCHER.exists() and stamp.exists() and stamp.read_text() == digest:
        return LAUNCHER
    # /usr/bin/cc always exists, but without the command-line tools it only
    # opens Apple's install dialog. xcode-select -p checks without that.
    if subprocess.run(["xcode-select", "-p"], capture_output=True).returncode != 0:
        print("Note: dap can't avoid Game Mode throttling without Xcode's command-line tools.")
        print("Install them with: xcode-select --install")
        return None
    SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "launcher.c"
        source.write_text(LAUNCHER_SOURCE)
        built = Path(work) / "dap"
        steps = [
            ["cc", "-O2", "-o", str(built), str(source)],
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
    # In its own session, so a Ctrl-C in the terminal reaches only dap.
    return subprocess.run(
        ["launchctl", *args], capture_output=True, text=True, start_new_session=True
    ).returncode


def _job_field(target: str, name: str) -> str | None:
    """A field from `launchctl print`, such as "pid" or "last exit code"."""
    output = subprocess.run(
        ["launchctl", "print", target], capture_output=True, text=True, start_new_session=True
    ).stdout
    match = re.search(rf"^\s*{re.escape(name)} = (.+)$", output, re.MULTILINE)
    return match.group(1).strip() if match else None
