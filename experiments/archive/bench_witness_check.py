"""Materialize published witnesses for a dataset/evaluator sanity check. Supply a new output directory."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("judges", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output directory already exists")
    manifest = json.loads((args.judges / "manifest.json").read_text())
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temporary:
        staged = Path(temporary) / "out"
        (staged / "hacks").mkdir(parents=True)
        hacks = {}
        for task in manifest:
            for target in task["targets"]:
                key = f"{task['id']}-{target['sol']}"
                witness = args.judges / str(task["id"]) / "tests" / f"{target['witness_test']}.in"
                shutil.copyfile(witness, staged / "hacks" / (key + ".in"))
                hacks[key] = {"verdict": target["dataset_failure"], "strategy": "dataset_witness"}
        (staged / "state.json").write_text(json.dumps({"hacks": hacks}, indent=1) + "\n")
        staged.rename(args.output)
    print(f"{len(hacks)} dataset witnesses written")


if __name__ == "__main__":
    main()
