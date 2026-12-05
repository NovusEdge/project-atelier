"""Write AG News as Halo SFT data: train.jsonl (conversations) and heldout.jsonl (prompt + label).

Usage: python prep_agnews.py OUT_DIR [N_TRAIN] [N_HELDOUT]
"""

import json
import sys

from datasets import load_dataset

LABELS = ["World", "Sports", "Business", "Sci/Tech"]
PROMPT = (
    "Classify the topic of this news article. "
    "Answer with exactly one of: World, Sports, Business, Sci/Tech.\n\n{text}"
)


def main(out_dir: str, n_train: int = 4000, n_heldout: int = 500, seed: int = 0) -> None:
    ds = load_dataset("fancyzhx/ag_news")
    # Held-out rows come from the test split, so no training row can leak into scoring.
    train = ds["train"].shuffle(seed=seed).select(range(n_train))
    heldout = ds["test"].shuffle(seed=seed).select(range(n_heldout))
    with open(f"{out_dir}/train.jsonl", "w") as f:
        for r in train:
            convo = [
                {"role": "user", "content": PROMPT.format(text=r["text"])},
                {"role": "assistant", "content": LABELS[r["label"]]},
            ]
            f.write(json.dumps({"prompt": convo}) + "\n")
    with open(f"{out_dir}/heldout.jsonl", "w") as f:
        for r in heldout:
            f.write(json.dumps({"prompt": PROMPT.format(text=r["text"]), "label": LABELS[r["label"]]}) + "\n")


if __name__ == "__main__":
    main(sys.argv[1], *map(int, sys.argv[2:]))
