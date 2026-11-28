from itertools import combinations, pairwise
from pathlib import Path
import sys


def compatible(intervals):
    return all(left[1] <= right[0] for left, right in pairwise(sorted(intervals)))


def accepts(raw, output):
    try:
        n, *values = map(int, raw.split())
        k, *ids = map(int, output.split())
    except ValueError:
        return False
    intervals = list(zip(values[::2], values[1::2]))
    if k != len(ids) or len(set(ids)) != k or any(not 1 <= i <= n for i in ids):
        return False
    if not compatible([intervals[i - 1] for i in ids]):
        return False
    return not any(compatible(choice) for choice in combinations(intervals, k + 1))


if __name__ == "__main__":
    raw, output = (Path(arg).read_text(encoding="utf-8") for arg in sys.argv[1:3])
    sys.exit(0 if accepts(raw, output) else 1)
