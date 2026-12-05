"""Writes index.json for a folder of run bundles: the facts a list of runs shows, newest first.

    python bundle/index.py RUNS_DIR
"""

import json
import sys
from datetime import datetime
from pathlib import Path

VIDEO = (".mp4", ".webm")


def build_index(runs_dir: Path) -> dict:
    runs = []
    for bundle_path in runs_dir.glob("*/bundle.json"):
        b = json.loads(bundle_path.read_text())
        counts = {"supported": 0, "refuted": 0, "inconclusive": 0}
        for v in b["verdicts"]:
            counts[v["verdict"]] += 1
        runs.append(
            {
                "id": b["id"],
                "question": b["question"],
                "kind": b["kind"],
                "origin": b["origin"],
                "status": b["status"],
                "created_at": b["created_at"],
                "verdicts": counts,
                "experiments": len(b["experiments"]),
                "has_video": any(m["path"].lower().endswith(VIDEO) for m in b["media"]),
            }
        )
    # By the moment itself: as text, a time with an offset or a fraction sorts in the wrong place.
    runs.sort(key=lambda r: (datetime.fromisoformat(r["created_at"]), r["id"]), reverse=True)
    return {"schema_version": 1, "runs": runs}


def main(argv: list[str]) -> int:
    runs_dir = Path(argv[0])
    (runs_dir / "index.json").write_text(json.dumps(build_index(runs_dir), indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
