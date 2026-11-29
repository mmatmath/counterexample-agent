"""Run a Linux command until a shared Unix deadline, reaping even descendants that call setsid()."""
import ctypes
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


class Interrupted(Exception):
    pass


def reap_descendants():
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid:
            continue
        # Each killed child reparents its descendants to this subreaper, including detached processes.
        for child in children.read_text().split():
            try:
                os.kill(int(child), signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.003)


def main():
    args = sys.argv[1:]
    outer = args[0] == "--total"
    if outer:
        args = args[1:]
    deadline, command = float(args[0]), args[1:]
    left = deadline - time.time()
    if left <= 0:
        print("Deadline already reached.", file=sys.stderr)
        return 124
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # Linux PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot supervise detached task processes")

    def interrupt(signum, frame):
        raise Interrupted(signum)

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, interrupt)
    try:
        child = subprocess.Popen(command)
        grace = min(0.02 if outer else 0.3, left * 0.1)
        try:
            return child.wait(timeout=max(0, deadline - time.time() - grace))
        except subprocess.TimeoutExpired:
            print(f"Stopped {Path(command[0]).name} at its deadline.", file=sys.stderr, flush=True)
            return 124
    except Interrupted as exc:
        return 128 + exc.args[0]
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        reap_descendants()


if __name__ == "__main__":
    sys.exit(main())
