"""A deliberately incorrect solution for demonstrating the baseline."""

import sys


def main() -> None:
    _, capacity = map(int, sys.stdin.readline().split())
    items = [tuple(map(int, line.split())) for line in sys.stdin]
    total = 0
    for weight, value in sorted(items, key=lambda item: item[1] / item[0], reverse=True):
        if weight <= capacity:
            capacity -= weight
            total += value
    print(total)


if __name__ == "__main__":
    main()
