from pathlib import Path
import sys

n, _, *values = map(int, Path(sys.argv[1]).read_text(encoding="utf-8").split())
array = values[:n]
expected = [str(sum(array[left - 1:right])) for left, right in zip(values[n::2], values[n + 1::2])]
out = Path(sys.argv[2]).read_text(encoding="utf-8").split()
sys.exit(0 if out == expected else 1)
