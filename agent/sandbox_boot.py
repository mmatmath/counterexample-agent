"""Launcher for model-written helper scripts (gen.py, validate.py, checker.py, targeted generators).

    python -I -B -X utf8 sandbox_boot.py SCRIPT [ARGS...]

Installs a Python audit hook before running SCRIPT that denies network access, starting
processes, loading native code, and creating, writing or deleting files outside the
temporary working directory the runner gives every script. Reading files and stdin/stdout
stay allowed. This is a guard against accidents in generated code, not a hardened jail:
the script still runs with the user's OS permissions.
"""
import os
import runpy
import sys

ROOT = os.path.realpath(os.getcwd())
DENY_PREFIXES = ("socket.", "subprocess.", "os.exec", "os.spawn", "os.posix_spawn", "os.system",
                 "os.fork", "os.startfile", "ctypes.", "winreg.", "_winapi.CreateProcess", "webbrowser.")
FS_CHANGES = {"os.remove", "os.unlink", "os.rmdir", "os.rename", "os.replace", "os.mkdir", "os.chmod",
              "os.chown", "os.truncate", "os.link", "os.symlink", "shutil.rmtree", "shutil.move", "shutil.copyfile"}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC


def _inside(path) -> bool:
    try:
        p = os.path.realpath(os.fsdecode(path))
    except (TypeError, ValueError):
        return False
    return p == ROOT or p.startswith(ROOT + os.sep)


def _hook(event, args):
    if event.startswith(DENY_PREFIXES) and event != "socket.gethostname":
        raise PermissionError(f"sandbox: '{event}' is not allowed in generated code")
    if event == "open":
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        if isinstance(path, int):
            return
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
                  (isinstance(flags, int) and flags & WRITE_FLAGS)
        if writing and not _inside(path):
            raise PermissionError(f"sandbox: writing {path!r} outside the working directory is not allowed")
    elif event in FS_CHANGES:
        for target in args[:2]:
            if isinstance(target, (str, bytes, os.PathLike)) and not _inside(target):
                raise PermissionError(f"sandbox: '{event}' on {target!r} is not allowed")


if __name__ == "__main__":
    script = sys.argv[1]
    sys.argv = sys.argv[1:]
    sys.addaudithook(_hook)
    runpy.run_path(script, run_name="__main__")
