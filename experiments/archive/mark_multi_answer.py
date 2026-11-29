"""Write a copy of the benchmark manifest with heuristic multiple-answer flags from the statements."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from run import MULTI_RE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path, help="new JSON file")
    args = parser.parse_args()
    records = json.loads(args.manifest.read_text())
    for task in records:
        statement = (args.tasks / str(task["id"]) / "statement.md").read_text()
        task["multi_by_statement"] = bool(MULTI_RE.search(statement))
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(records, out, indent=1, ensure_ascii=False)
        out.write("\n")
    print(dict(Counter(task["multi_by_statement"] for task in records)))


if __name__ == "__main__":
    main()
