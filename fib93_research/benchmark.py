"""Sequential Windows process measurements with CPU, memory and output verification."""
import argparse
import csv
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from validate import describe, expected

ROOT = Path(__file__).resolve().parent
FIELDS = ['phase', 'candidate', 'sha256', 'runtime', 'digit_limit', 'bytes', 'queries', 'yes', 'no',
          'user_seconds', 'system_seconds', 'cpu_seconds', 'wall_seconds', 'cpu_cycles',
          'peak_working_set_bytes', 'peak_commit_bytes', 'page_faults', 'status', 'returncode']
kernel = ct.WinDLL('kernel32', use_last_error=True)
kernel.GetCurrentProcess.restype = wt.HANDLE
kernel.SetProcessAffinityMask.argtypes = (wt.HANDLE, ct.c_size_t)
kernel.GetProcessTimes.argtypes = (wt.HANDLE, *([ct.POINTER(wt.FILETIME)] * 4))
kernel.QueryProcessCycleTime.argtypes = (wt.HANDLE, ct.POINTER(ct.c_ulonglong))


class Memory(ct.Structure):
    _fields_ = [('cb', wt.DWORD), ('PageFaultCount', wt.DWORD),
               *[(name, ct.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage',
                 'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]]


memory_info = ct.WinDLL('psapi', use_last_error=True).GetProcessMemoryInfo
memory_info.argtypes = (wt.HANDLE, ct.POINTER(Memory), wt.DWORD)


def measure(data, name, phase, runtime=None, unlimited=True):
    metadata = describe(data)
    answer = expected(data)
    runtime = str(Path(runtime or os.sys.executable).resolve())
    assert kernel.SetProcessAffinityMask(kernel.GetCurrentProcess(), 1 << 2)
    command = [runtime, '-I']
    if unlimited:
        command += ['-X', 'int_max_str_digits=0']
    source = ROOT / '9-3.py'
    original_hash = (ROOT / 'source.sha256').read_text().strip()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    command.append(str(source))
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'SYSTEMDRIVE', 'PATHEXT'}}
    peak_ws = peak_commit = faults = 0
    with tempfile.TemporaryFile() as inp, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        inp.write(data)
        inp.seek(0)
        start = time.perf_counter()
        with subprocess.Popen(command, stdin=inp, stdout=out, stderr=err, env=env) as process:
            status = 'ok'
            while True:
                snapshot = Memory()
                snapshot.cb = ct.sizeof(snapshot)
                if memory_info(int(process._handle), ct.byref(snapshot), snapshot.cb):
                    peak_ws = max(peak_ws, snapshot.PeakWorkingSetSize)
                    peak_commit = max(peak_commit, snapshot.PeakPagefileUsage)
                    faults = max(faults, snapshot.PageFaultCount)
                try:
                    process.wait(timeout=0.02)
                    break
                except subprocess.TimeoutExpired:
                    if time.perf_counter() - start > 15:
                        process.kill()
                        process.wait()
                        status = 'timeout'
                        break
            wall = time.perf_counter() - start
            stamps = [wt.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(int(process._handle), *(ct.byref(t) for t in stamps)):
                raise ct.WinError(ct.get_last_error())
            system, user = [((t.dwHighDateTime << 32) + t.dwLowDateTime) / 10**7 for t in stamps[2:]]
            cycles = ct.c_ulonglong()
            cycle_count = None
            if kernel.QueryProcessCycleTime(int(process._handle), ct.byref(cycles)):
                cycle_count = cycles.value
            out.seek(0)
            actual = out.read().split()
            if status == 'ok':
                status = 're' if process.returncode else ('ok' if actual == answer else 'wa')
            row = dict(phase=phase, candidate=name, runtime=runtime, digit_limit='unlimited' if unlimited else 'default',
                       **metadata, user_seconds=user, system_seconds=system, cpu_seconds=user+system,
                       wall_seconds=wall, cpu_cycles=cycle_count, peak_working_set_bytes=peak_ws,
                       peak_commit_bytes=peak_commit, page_faults=faults, status=status, returncode=process.returncode)
            path = ROOT / 'results.csv'
            exists = path.exists()
            with path.open('a', newline='', encoding='utf-8') as file:
                writer = csv.DictWriter(file, fieldnames=FIELDS)
                if not exists:
                    writer.writeheader()
                writer.writerow(row)
            if status != 'ok':
                findings = ROOT / 'local_findings'
                findings.mkdir(exist_ok=True)
                stem = metadata['sha256'] + '-' + str(process.pid)
                (findings / (stem + '.in')).write_bytes(data)
                err.seek(0)
                (findings / (stem + '.json')).write_text(
                    json.dumps({'measurement': row, 'stderr': err.read().decode(errors='replace')}, indent=2),
                    encoding='utf-8')
            return row


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('input', type=Path)
    cli.add_argument('--runtime')
    cli.add_argument('--repeats', type=int, default=3)
    cli.add_argument('--default-digit-limit', action='store_true')
    args = cli.parse_args()
    for _ in range(args.repeats):
        print(measure(args.input.read_bytes(), args.input.stem, 'manual', args.runtime,
                      not args.default_digit_limit), flush=True)
