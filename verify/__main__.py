"""python -m verify RUN_DIR [RUN_DIR ...]: prints each run's problems, and exits 1 when there are any.
python -m verify --json RUN_DIR: prints {"problems": [...], "left_out": N} for one run, and exits 0
whatever they are."""

import json
import sys

from . import check

# What the registry reads back from the child: a run whose problems number in the hundreds of
# thousands would otherwise cost it megabytes to parse for five lines of reason.
MAX_JSON_PROBLEMS = 100


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    if argv[0] == "--json" and len(argv) == 2:
        problems = check(argv[1])
        left_out = max(0, len(problems) - MAX_JSON_PROBLEMS)
        print(json.dumps({"problems": problems[:MAX_JSON_PROBLEMS], "left_out": left_out}))
        return 0
    bad = 0
    for run_dir in argv:
        for problem in check(run_dir):
            print(f"{run_dir}: {problem}")
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
