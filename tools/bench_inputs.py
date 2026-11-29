"""Shared command-line paths for CodeContests benchmark builders."""
import argparse
from pathlib import Path

from hb.config import setting


def benchmark_inputs(include_manifest=False):
    parser = argparse.ArgumentParser(description="Build a benchmark from local CodeContests parquet files.")
    parser.add_argument("out_dir", metavar="OUT_DIR")
    parser.add_argument("judge_dir", metavar="JUDGE_DIR")
    parser.add_argument("max_tasks", metavar="MAX_TASKS", type=int)
    parser.add_argument("files", metavar="PARQUET", nargs="+")
    parser.add_argument("--holdout", type=Path, default=setting("HB_BENCH_HOLDOUT") or None,
                        help="Existing held-out tasks to exclude (default: holdout beside OUT_DIR).")
    if include_manifest:
        parser.add_argument("--exclude-manifest", type=Path, default=setting("HB_BENCH_MANIFEST") or None,
                            help="Prior benchmark to exclude (default: bench_judges/manifest.json beside OUT_DIR).")
    args = parser.parse_args()
    parent = Path(args.out_dir).resolve().parent
    args.holdout = args.holdout or parent / "holdout"
    if include_manifest and not args.exclude_manifest:
        args.exclude_manifest = parent / "bench_judges" / "manifest.json"
    return args
