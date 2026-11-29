"""Recreate the historical hardest-first slice, with original IDs recorded inside its judge manifest."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile


def difficulty(task):
    labels = [target["difficulty"] for target in task["targets"]]
    return labels.count("hard"), labels.count("medium")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", type=Path)
    parser.add_argument("judges", type=Path)
    parser.add_argument("output", type=Path, help="new directory for the selected tasks and hidden judges")
    parser.add_argument("--count", type=int, default=20)
    args = parser.parse_args()
    if args.output.exists() or args.count < 1:
        parser.error("use a new output directory and positive --count")
    manifest = json.loads((args.judges / "manifest.json").read_text())
    selected = sorted(manifest, key=difficulty, reverse=True)[:args.count]
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temporary:
        staged = Path(temporary) / "slice"
        (staged / "judges").mkdir(parents=True)
        records = []
        for index, task in enumerate(selected, 1):
            original = str(task["id"])
            dest = staged / "tasks" / str(index)
            dest.mkdir(parents=True)
            for source in (args.tasks / original).iterdir():
                name = source.name
                if name.startswith(original + "-"):
                    name = str(index) + name[len(original):]
                shutil.copyfile(source, dest / name)
            shutil.copytree(args.judges / original, staged / "judges" / str(index))
            records.append(dict(task, id=str(index), bench200_id=original))
        (staged / "judges" / "manifest.json").write_text(json.dumps(records, indent=1) + "\n")
        staged.rename(args.output)
    print(f"{len(selected)} tasks in {args.output}")


if __name__ == "__main__":
    main()
