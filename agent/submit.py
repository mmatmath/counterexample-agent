"""Pack found hacks into a flat ZIP: <t>-<s>.in files in the archive root.

Sending is a separate, manual step (the official client's exact syntax is
confirmed in the team cabinet). Hacks already accepted officially, listed in
work/official.json as {"4-1": "accepted"}, are skipped.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from .tools import WORK


def collect(include_doubtful: bool = False) -> list[tuple[Path, dict]]:
    official = {}
    off = WORK / "official.json"
    if off.exists():
        official = json.loads(off.read_text(encoding="utf-8"))
    out = []
    for meta in sorted(WORK.glob("*/hacks.json")):
        tid = meta.parent.name
        for sid, h in json.loads(meta.read_text(encoding="utf-8")).items():
            key = f"{tid}-{sid}"
            if official.get(key) == "accepted":
                continue
            if not h["reliable"] and not include_doubtful:
                continue
            f = meta.parent / "hacks" / f"{key}.in"
            if f.exists():
                out.append((f, h))
    # reliable first, then by verdict (WA is the most portable)
    rank = {"WA": 0, "RE": 1, "TL": 2, "ML": 3}
    out.sort(key=lambda x: (not x[1]["reliable"], rank.get(x[1]["verdict"], 9), x[0].name))
    return out


def pack(dest: Path, include_doubtful: bool = False, log=print) -> Path | None:
    items = collect(include_doubtful)
    if not items:
        log("nothing to pack")
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for f, h in items:
            z.write(f, arcname=f.name)  # flat: no folders inside the archive
    size = dest.stat().st_size
    log(f"packed {len(items)} tests into {dest} ({size / 1024:.0f} KiB)")
    for f, h in items:
        flag = "" if h["reliable"] else "  [doubtful]"
        log(f"  {f.name:<10} {h['verdict']:<3} {h['method']}{flag}")
    if size > 15 * 2**20:
        log("WARNING: archive is larger than the client's 15 MiB upload limit; split it")
    return dest
