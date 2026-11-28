"""Reproducible genomes produce canonical decimal inputs under the byte limit."""
import argparse
from functools import lru_cache
import json
from pathlib import Path
import random
import sys

from validate import LIMIT, fibonacci, validate

if hasattr(sys, 'set_int_max_str_digits'):
    sys.set_int_max_str_digits(5500)


@lru_cache(maxsize=1)
def tokens():
    values = list(range(-9, 10))
    values += [13, 21, 89, 255, 256, 257, -5, -6, -257]
    for bits in (29, 30, 31, 59, 60, 61, 70*30, 140*30):
        values += [2**bits - 1, 2**bits, 2**bits + 1]
    for digits in (9, 10, 19, 20, 100, 639, 640, 641, 1000, 2106, 2107, 2108, 4200, 4299, 4300, 4301, 4999):
        values += [10**digits - 1, 10**digits, 10**digits + 1]
    last = max(fibonacci())
    values += [last, last-1, last+1, last-100000, last-200000, -last]
    values += [int('12'*2500), int('90'*2500), int('9'*5000), int('1'*5000)]
    return list(dict.fromkeys(str(value) for value in values))


def render(genome, cap=LIMIT):
    pool = tokens()
    motif = [pool[index] for index in genome['motif']]
    block = min(genome.get('block', 1), max(1, (cap-6000) // sum(len(token)+1 for token in motif)))
    rows = [token for token in motif for _ in range(block)]
    pattern = ('\n'.join(rows) + '\n').encode()
    tail = genome.get('tail', '')
    tail_data = (tail + '\n').encode() if tail else b''
    repetitions = max(1, (cap - len(tail_data) - 8) // len(pattern))
    count = repetitions * len(rows) + bool(tail)
    if count > 1000000:
        repetitions = (1000000 - bool(tail)) // len(rows)
        count = repetitions * len(rows) + bool(tail)
    data = str(count).encode() + b'\n' + pattern * repetitions + tail_data
    validate(data)
    return data


def mutate(genome, rng):
    child = dict(genome)
    motif = list(child['motif'])
    operation = rng.randrange(5)
    if operation == 0:
        motif[rng.randrange(len(motif))] = rng.randrange(len(tokens()))
    elif operation == 1 and len(motif) < 8:
        motif.append(rng.randrange(len(tokens())))
    elif operation == 2 and len(motif) > 1:
        motif.pop(rng.randrange(len(motif)))
    elif operation == 3:
        child['block'] = rng.choice((1, 2, 8, 64, 512))
    else:
        rng.shuffle(motif)
    child['motif'] = motif
    return child


def seeds():
    pool = tokens()
    def genome(values, block=1, tail=''):
        return {'motif': [pool.index(str(v)) for v in values], 'block': block, 'tail': tail}
    result = [genome([v]) for v in (1, 9, 0, -7, 13, 21, 255, 256, 257, -257)]
    result += [genome([1, 9], block) for block in (1, 2, 8, 64, 512)]
    result += [genome([1, 2, 3, 5, 8]), genome([0, 4, 6, 7, 9]), genome([-7, 13, 21, 257])]
    result += [genome([value]) for value in (2**30-1, 2**30, 2**30+1, 10**640-1, 10**641, 2**2100, 2**4200)]
    result += [genome([max(fibonacci())-100000]), genome([max(fibonacci())])]
    result += [genome([1], tail=str(10**4999))]
    return result


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('genome', type=Path)
    cli.add_argument('output', type=Path)
    cli.add_argument('--cap', type=int, default=LIMIT)
    args = cli.parse_args()
    args.output.write_bytes(render(json.loads(args.genome.read_text()), args.cap))
