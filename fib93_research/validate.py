"""Independent input validation and exact Fibonacci oracle."""
from functools import lru_cache
import hashlib
from pathlib import Path
import re
import sys

LIMIT = 1048576
INTEGER = re.compile(rb'-?(?:0|[1-9][0-9]*)')


@lru_cache(maxsize=1)
def fibonacci():
    a, b = 1, 2
    values = {1}
    bound = 10**5000
    while b < bound:
        values.add(b)
        a, b = b, a + b
    return values


def validate(data):
    if not data or len(data) > LIMIT:
        raise ValueError('input byte limit')
    lines = data.splitlines()
    if not lines[0].isdigit() or not 1 <= int(lines[0]) <= 1000000:
        raise ValueError('query count')
    count = int(lines[0])
    if count != len(lines) - 1:
        raise ValueError('incorrect number of lines')
    if any(not INTEGER.fullmatch(line) or len(line.lstrip(b'-')) > 5000 for line in lines[1:]):
        raise ValueError('integer syntax or digit limit')
    return count


def expected(data):
    validate(data)
    if hasattr(sys, 'set_int_max_str_digits'):
        sys.set_int_max_str_digits(5500)
    valid = fibonacci()
    return [b'Yes' if int(word) in valid else b'No' for word in data.splitlines()[1:]]


def describe(data):
    answer = expected(data)
    return {'bytes': len(data), 'queries': len(answer), 'yes': answer.count(b'Yes'),
            'no': answer.count(b'No'), 'sha256': hashlib.sha256(data).hexdigest()}


if __name__ == '__main__':
    import argparse
    import json
    cli = argparse.ArgumentParser()
    cli.add_argument('input', type=Path)
    cli.add_argument('--output', type=Path)
    args = cli.parse_args()
    raw = args.input.read_bytes()
    print(json.dumps(describe(raw), indent=2))
    if args.output:
        args.output.write_bytes(b'\n'.join(expected(raw)) + b'\n')
