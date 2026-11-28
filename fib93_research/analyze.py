"""Collect local environment, bytecode, and clearly labelled diagnostic profiles."""
import csv
import ctypes as ct
import dis
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import pstats
import shutil
import statistics
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent


def diagnostic_profile():
    source = (ROOT / '9-3.py').read_text()
    prefix, suffix = source.split('n = int(input())', 1)
    # Only diagnostic copies receive timing checkpoints. benchmark.py uses 9-3.py.
    code = ('import time,json\n__start=time.process_time()\n' + prefix +
            '\n__prepared=time.process_time()\n' +
            'n = int(input())' + suffix +
            '\n__done=time.process_time()\n' +
            "sys.stderr.write(json.dumps({'preprocessing':__prepared-__start,"
            "'queries':__done-__prepared,'bucket_count':len(a),"
            "'max_bucket':max(map(len,a)), 'fib_count':sum(map(len,a)),"
            "'table_bytes':sys.getsizeof(a)+sum(sys.getsizeof(v)+sum(sys.getsizeof(x) for x in v) for v in a)})+'\\n')")
    measurements = {}
    for label, raw in [('single', b'1\n1\n'),
                       ('control_ones', (ROOT / 'controls/accepted_by_solution_ones.in').read_bytes())]:
        values = []
        for _ in range(3):
            p = subprocess.run([sys.executable, '-I', '-X', 'int_max_str_digits=0', '-c', code],
                               input=raw, capture_output=True, timeout=15)
            assert p.returncode == 0, p.stderr
            values.append(json.loads(p.stderr))
        measurements[label] = values
    (ROOT / 'diagnostic-times.json').write_text(json.dumps(measurements, indent=2))
    profile = ROOT / 'profile.pstats'
    statement = f"runpy.run_path({str(ROOT / '9-3.py')!r},run_name='__main__')"
    command = f"import cProfile,runpy; cProfile.runctx({statement!r},globals(),locals(),{str(profile)!r})"
    p = subprocess.run([sys.executable, '-I', '-X', 'int_max_str_digits=0', '-c', command],
                       input=b'1\n1\n', capture_output=True, timeout=15)
    assert p.returncode == 0, p.stderr
    stream = io.StringIO()
    pstats.Stats(str(profile), stream=stream).strip_dirs().sort_stats('cumulative').print_stats(30)
    (ROOT / 'profile.txt').write_text(stream.getvalue())
    stream = io.StringIO()
    compiled = compile(source, str(ROOT / '9-3.py'), 'exec')
    dis.dis(compiled, file=stream, adaptive=True, show_caches=True)
    (ROOT / 'bytecode.txt').write_text(stream.getvalue())
    stdin, stdout = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO('1\n1\n'), io.StringIO()
    try:
        exec(compiled, {'__name__': '__main__'})
        assert sys.stdout.getvalue().split() == ['Yes']
    finally:
        sys.stdin, sys.stdout = stdin, stdout
    stream = io.StringIO()
    dis.dis(compiled, file=stream, adaptive=True, show_caches=True)
    (ROOT / 'bytecode-warmed.txt').write_text(stream.getvalue())


def environment():
    info = {'platform': platform.platform(), 'architecture': platform.machine(), 'python': sys.version,
            'implementation': platform.python_implementation(), 'int_info': list(sys.int_info),
            'bits_per_digit': sys.int_info.bits_per_digit, 'sizeof_digit': sys.int_info.sizeof_digit,
            'default_digit_limit': sys.get_int_max_str_digits(),
            'executable': sys.executable, 'affinity_logical_processor': 2,
            'perf': shutil.which('perf'), 'pypy': shutil.which('pypy3') or shutil.which('pypy'),
            'counter_apis': ['GetProcessTimes', 'QueryProcessCycleTime', 'GetProcessMemoryInfo'],
            'unavailable_counters': ['retired instructions', 'IPC', 'branch misses', 'cache misses'],
            'source_sha256': hashlib.sha256((ROOT / '9-3.py').read_bytes()).hexdigest()}
    cmd = ('Get-CimInstance Win32_Processor | Select-Object Name,Architecture,L2CacheSize,L3CacheSize,'
           'NumberOfCores,NumberOfLogicalProcessors | ConvertTo-Json -Compress')
    p = subprocess.run(['powershell', '-NoProfile', '-Command', cmd], capture_output=True, timeout=15)
    info['cpu'] = json.loads(p.stdout)
    command = ('Get-CimInstance Win32_CacheMemory | Select-Object Level,CacheType,InstalledSize,MaxCacheSize '
               '| ConvertTo-Json -Compress')
    p = subprocess.run(['powershell', '-NoProfile', '-Command', command], capture_output=True, timeout=15)
    info['cache_inventory'] = json.loads(p.stdout)
    gpu = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.total', '--format=csv,noheader'],
                         capture_output=True, timeout=10)
    info['gpu'] = gpu.stdout.decode(errors='replace').strip()
    runtimes = [sys.executable, 'C:/Program Files/Python310/python.exe',
                str(Path(os.environ['APPDATA']) / 'uv/python/cpython-3.14.6-windows-x86_64-none/python.exe')]
    info['runtimes'] = []
    for runtime in runtimes:
        script = ("import sys,json,platform;print(json.dumps({'version':sys.version,'implementation':"
                  "platform.python_implementation(),'int_info':list(sys.int_info),'default_digit_limit':"
                  "getattr(sys,'get_int_max_str_digits',lambda:None)()}))")
        p = subprocess.run([runtime, '-I', '-c', script], capture_output=True, timeout=10)
        info['runtimes'].append({'path': runtime, 'returncode': p.returncode,
                                 'result': json.loads(p.stdout) if p.returncode == 0 else p.stderr.decode(errors='replace')})
    (ROOT / 'environment.json').write_text(json.dumps(info, indent=2))


def isolate_constant_power():
    source = (ROOT / '9-3.py').read_text().split('n = int(input())', 1)[0]
    alternatives = {'original_prefix': source,
                    'hoisted_power_diagnostic': '_fixed_limit=10**5001\n' + source.replace('10 ** 5001', '_fixed_limit')}
    measurements = {name: [] for name in alternatives}
    for repeat in range(5):
        order = list(alternatives) if repeat % 2 == 0 else list(reversed(alternatives))
        for name in order:
            code = ('import time,json\nstart=time.process_time()\n' + alternatives[name] +
                    "\nprint(json.dumps({'cpu_seconds':time.process_time()-start,'count':sum(map(len,a))}))")
            result = subprocess.run([sys.executable, '-I', '-X', 'int_max_str_digits=0', '-c', code],
                                    capture_output=True, timeout=15)
            assert result.returncode == 0, result.stderr
            data = json.loads(result.stdout)
            assert data['count'] == 23931
            measurements[name].append(data['cpu_seconds'])
    (ROOT / 'constant-power-diagnostic.json').write_text(json.dumps(measurements, indent=2))


def append_diagnostics_csv():
    from benchmark import FIELDS
    path = ROOT / 'results.csv'
    with path.open(encoding='utf-8', newline='') as file:
        existing = list(csv.DictReader(file))
    if any(row['phase'] == 'instrumented_stages' for row in existing):
        return
    additions = []
    stages = json.loads((ROOT / 'diagnostic-times.json').read_text())
    for name, measurements in stages.items():
        for sample in measurements:
            additions.append({'phase': 'instrumented_stages', 'candidate': name, 'runtime': sys.executable,
                              'digit_limit': 'unlimited', 'cpu_seconds': sample['preprocessing']+sample['queries'],
                              'status': 'diagnostic', 'returncode': 0})
    powers = json.loads((ROOT / 'constant-power-diagnostic.json').read_text())
    for name, measurements in powers.items():
        for cpu in measurements:
            additions.append({'phase': 'constant_power_diagnostic', 'candidate': name,
                              'runtime': sys.executable, 'digit_limit': 'unlimited', 'cpu_seconds': cpu,
                              'status': 'diagnostic', 'returncode': 0})
    with path.open('a', encoding='utf-8', newline='') as file:
        csv.DictWriter(file, fieldnames=FIELDS).writerows(additions)


def sources():
    destination = ROOT / 'cpython_sources'
    destination.mkdir(exist_ok=True)
    urls = {
        'longobject.c': 'https://raw.githubusercontent.com/python/cpython/v3.12.0/Objects/longobject.c',
        'bltinmodule.c': 'https://raw.githubusercontent.com/python/cpython/v3.12.0/Python/bltinmodule.c',
        'longintrepr.h': 'https://raw.githubusercontent.com/python/cpython/v3.12.0/Include/cpython/longintrepr.h',
    }
    for name, url in urls.items():
        with urllib.request.urlopen(url, timeout=15) as f:
            (destination / name).write_bytes(f.read())


if __name__ == '__main__':
    from benchmark import kernel
    if not kernel.SetProcessAffinityMask(kernel.GetCurrentProcess(), 1 << 2):
        raise ct.WinError(ct.get_last_error())
    environment()
    sources()
    diagnostic_profile()
    isolate_constant_power()
    append_diagnostics_csv()
    print('environment and diagnostic profiles saved', flush=True)
