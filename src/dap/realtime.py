"""Real-time scheduling for the thread that sends audio to Discord.

That thread must wake every 20 ms. When another app has focus in full
screen, macOS (Game Mode in particular) demotes everything else, and the
thread was seen stalling for over 100 ms at a time, which listeners hear as
crackle. A time-constraint thread, as audio apps use, is scheduled on time
regardless. macOS demotes it again if it overruns the time it asked for.
"""

import ctypes
import logging
import sys

log = logging.getLogger(__name__)

_THREAD_TIME_CONSTRAINT_POLICY = 2
_THREAD_TIME_CONSTRAINT_POLICY_COUNT = 4


class _TimeConstraintPolicy(ctypes.Structure):
    _fields_ = [
        ("period", ctypes.c_uint32),
        ("computation", ctypes.c_uint32),
        ("constraint", ctypes.c_uint32),
        ("preemptible", ctypes.c_int),
    ]


class _TimebaseInfo(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def make_current_thread_realtime(period_ms: float, computation_ms: float) -> bool:
    """Ask for `computation_ms` of CPU time every `period_ms` on this thread.
    Returns whether it was granted. Does nothing outside macOS."""
    if sys.platform != "darwin":
        return False
    libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
    timebase = _TimebaseInfo()
    libc.mach_timebase_info(ctypes.byref(timebase))

    def ticks(ms: float) -> int:
        return int(ms * 1_000_000 * timebase.denom / timebase.numer)

    policy = _TimeConstraintPolicy(
        period=ticks(period_ms),
        computation=ticks(computation_ms),
        constraint=ticks(computation_ms * 2),
        preemptible=1,
    )
    libc.mach_thread_self.restype = ctypes.c_uint32
    thread = libc.mach_thread_self()
    try:
        status = libc.thread_policy_set(
            thread,
            _THREAD_TIME_CONSTRAINT_POLICY,
            ctypes.byref(policy),
            _THREAD_TIME_CONSTRAINT_POLICY_COUNT,
        )
    finally:
        task = ctypes.c_uint32.in_dll(libc, "mach_task_self_").value
        libc.mach_port_deallocate(task, thread)
    log.debug("real-time scheduling for the audio sender: %s", "on" if status == 0 else status)
    return status == 0
