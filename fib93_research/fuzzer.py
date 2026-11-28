"""Seeded evolutionary screening, promotion and independent finalist measurements."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import sys

from benchmark import ROOT, measure
from generate import mutate, render, seeds
from validate import describe


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('--generations', type=int, default=2)
    cli.add_argument('--offspring', type=int, default=10)
    cli.add_argument('--screen-bytes', type=int, default=131072)
    cli.add_argument('--repeats', type=int, default=5)
    args = cli.parse_args()
    rng = random.Random(930711)
    population = {}
    counter = 0
    state = {'seed': 930711, 'arguments': vars(args), 'screening': [], 'promotion': [], 'finalists': {}}

    def save():
        (ROOT / 'search.json').write_text(json.dumps(state, indent=2), encoding='utf-8')

    startup = [measure(b'1\n1\n', 'startup', 'startup')['cpu_seconds'] for _ in range(3)]
    fixed = statistics.median(startup)
    state['startup_cpu_seconds'] = startup
    control_genome = seeds()[0]

    def screen(genome):
        nonlocal counter
        raw = render(genome, args.screen_bytes)
        digest = hashlib.sha256(raw).hexdigest()
        if digest in population:
            return
        name = f'g{counter:03d}'
        counter += 1
        if counter % 8 == 1:
            measure(render(control_genome, args.screen_bytes), 'screen_control', 'screen_control')
        row = measure(raw, name, 'screen')
        assert row['status'] == 'ok', row
        score = max(0, row['cpu_seconds'] - fixed) / row['bytes']
        item = {'id': name, 'genome': genome, 'fitness_input_cpu_per_byte': score, 'screen': row}
        population[digest] = item
        state['screening'].append(item)
        save()
        print('screen', name, round(row['cpu_seconds'], 3), row['bytes'], flush=True)

    for genome in seeds():
        screen(genome)
    for generation in range(args.generations):
        parents = sorted(population.values(), key=lambda x: x['fitness_input_cpu_per_byte'], reverse=True)[:8]
        for _ in range(args.offspring):
            screen(mutate(rng.choice(parents)['genome'], rng))
        print('generation', generation+1, 'finished', flush=True)

    known = {hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT / 'controls').glob('*.in')}
    promoted = []
    seen = set()
    for item in sorted(population.values(), key=lambda x: x['fitness_input_cpu_per_byte'], reverse=True):
        raw = render(item['genome'])
        digest = hashlib.sha256(raw).hexdigest()
        if digest in known or digest in seen:
            continue
        seen.add(digest)
        promoted.append((item, raw))
        if len(promoted) == 16:
            break
    for trial in range(2):
        order = promoted.copy()
        rng.shuffle(order)
        for item, raw in order:
            row = measure(raw, item['id'], 'promotion')
            assert row['status'] == 'ok'
            item.setdefault('promotion_cpu_seconds', []).append(row['cpu_seconds'])
        print('promotion', trial+1, 'finished', flush=True)
    promoted.sort(key=lambda pair: statistics.median(pair[0]['promotion_cpu_seconds']), reverse=True)
    state['promotion'] = [item for item, _ in promoted]
    tests = ROOT / 'tests'
    tests.mkdir(exist_ok=True)
    finalists = {}
    for rank, (item, raw) in enumerate(promoted[:10], 1):
        name = f'{rank:02d}-{item["id"]}'
        (tests / (name + '.in')).write_bytes(raw)
        (tests / (name + '.json')).write_text(json.dumps(item['genome'], indent=2))
        finalists[name] = {'file': 'tests/' + name + '.in', 'genome': item['genome'],
                           'input': describe(raw), 'measurements': []}
    state['finalists'] = finalists
    save()
    controls = {p.stem: p.read_bytes() for p in (ROOT / 'controls').glob('*.in')}
    selected_controls = {key: controls[key] for key in ('accepted_by_solution_ones', 'accepted_by_solution_mixed',
                                                       'accepted_by_solution_long_tail')}
    final_jobs = [(name, (ROOT / info['file']).read_bytes(), 'final') for name, info in finalists.items()]
    final_jobs += [(name, raw, 'final_control') for name, raw in selected_controls.items()]
    for trial in range(args.repeats):
        rng.shuffle(final_jobs)
        for name, raw, phase in final_jobs:
            row = measure(raw, name, phase)
            assert row['status'] == 'ok', row
            if phase == 'final':
                finalists[name]['measurements'].append(row)
            save()
        print('final validation round', trial+1, 'finished', flush=True)

    runtimes = [Path(r'C:/Program Files/Python310/python.exe'),
                Path(os.environ['APPDATA']) / 'uv/python/cpython-3.14.6-windows-x86_64-none/python.exe']
    for runtime in runtimes:
        if not runtime.exists():
            continue
        probe = __import__('subprocess').run([str(runtime), '-I', '-c', 'import sys; print(sys.version)'],
                                            capture_output=True, timeout=10)
        if probe.returncode:
            state.setdefault('unavailable_runtimes', []).append({'path': str(runtime), 'stderr': probe.stderr.decode(errors='replace')})
            continue
        for trial in range(2):
            rng.shuffle(final_jobs)
            for name, raw, _ in final_jobs:
                row = measure(raw, name, 'cross_version', runtime)
                assert row['status'] == 'ok', row
        print('cross version finished', runtime, flush=True)
    save()


if __name__ == '__main__':
    main()
