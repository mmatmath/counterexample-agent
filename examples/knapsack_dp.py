"""Solve the baseline 0/1 knapsack task using one-dimensional DP."""

import sys


def main() -> None:
    _, capacity = map(int, sys.stdin.readline().split())
    best = [0] * (capacity + 1)
    for line in sys.stdin:
        weight, value = map(int, line.split())
        for space in range(capacity, weight - 1, -1):
            best[space] = max(best[space], best[space - weight] + value)
    print(best[capacity])


if __name__ == "__main__":
    main()
