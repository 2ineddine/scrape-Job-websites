"""The app stopped (Ctrl+C in its terminal, `kill`, the launcher closed): everything it started stops at once.

Python's own exit first waits for every thread pool to run the work queued in it: after Ctrl+C a scan went on reading
websites and the AI went on analysing offers until the end (the user's request, 26 Dec 2026: "all the process will stop,
and I can resume if the analysis didn't finish"). `install` puts the app's own stop before that wait: the scan is told to
stop and recorded as interrupted (the next launch offers to resume it), the processes the app started (its browsers,
pdflatex) are ended, then the process ends without waiting for its threads."""
from __future__ import annotations

import concurrent.futures.thread  # noqa: F401 - its exit wait is registered first, so the stop below runs before it
import logging
import os
import signal
import threading
import time
from pathlib import Path

LOG = logging.getLogger("jobfinder")
_STOPPED = threading.Event()


def descendants(pid: int | None = None) -> list[int]:
    """Every process started by this one, and by those, from /proc (Linux); [] elsewhere."""
    pid = pid or os.getpid()
    kids: dict[int, list[int]] = {}
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return []
    for p in entries:
        if not p.name.isdigit():
            continue
        try:
            stat = (p / "stat").read_text()
            ppid = int(stat[stat.rindex(")") + 2:].split()[1])  # after the name, which may hold spaces
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(p.name))
    out, todo = [], [pid]
    while todo:
        for c in kids.get(todo.pop(), []):
            out.append(c)
            todo.append(c)
    return out


def _running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat[stat.rindex(")") + 2] != "Z"  # a zombie has ended
    except (OSError, ValueError, IndexError):
        return False


def end_processes(pids: list[int], grace: float = 3.0) -> None:
    """Asked to end (SIGTERM: a browser closes its windows properly), killed after `grace` seconds if still there."""
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    end = time.time() + grace
    while time.time() < end and any(_running(p) for p in pids):
        time.sleep(0.1)
    for pid in pids:
        if _running(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def stop_now(on_stop) -> None:
    """on_stop(), then every process started by the app ended, then the app's own process ended at once (its threads
    are not waited for). Runs once."""
    if _STOPPED.is_set():
        return
    _STOPPED.set()
    try:
        on_stop()
    except Exception:  # noqa: BLE001 - the processes are ended anyway
        LOG.exception("the app's stop failed")
    end_processes(descendants())
    logging.shutdown()
    os._exit(0)


def install(on_stop) -> None:
    """on_stop runs when the app stops, before Python waits for the threads still working; then the process ends."""
    try:
        threading._register_atexit(lambda: stop_now(on_stop))  # noqa: SLF001 - run before the thread pools are waited for
    except (AttributeError, RuntimeError):  # another Python: after them (the stop still happens)
        import atexit
        atexit.register(lambda: stop_now(on_stop))
