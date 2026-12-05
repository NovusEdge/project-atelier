"""Tokenize a slice of TinyStories into /data/cache/tinystories/{train,val}.bin for the `arch` template.

Runs inside the training image (setup.sh calls it), so jobs never download or tokenize. Tokens are GPT-2 BPE ids
stored as uint16, the nanoGPT layout: np.memmap(path, dtype=np.uint16, mode="r").

  python prep_tinystories.py [OUT_DIR] [TRAIN_STORIES]
"""

import json
import pathlib
import sys

import numpy as np
from datasets import load_dataset
from transformers import AutoTokenizer

out = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "/data/cache/tinystories")
n_train = int(sys.argv[2]) if len(sys.argv) > 2 else 300_000
out.mkdir(parents=True, exist_ok=True)
if (out / "meta.json").exists():
    print("already prepared:", (out / "meta.json").read_text())
    sys.exit(0)

tok = AutoTokenizer.from_pretrained("gpt2")
eot = tok.eos_token_id
meta = {"tokenizer": "gpt2", "vocab_size": tok.vocab_size, "dtype": "uint16"}
for split, hf_split in (("train", f"train[:{n_train}]"), ("val", "validation")):
    ds = load_dataset("roneneldan/TinyStories", split=hf_split)
    # Newer `datasets` returns a Column for ds["text"]; the tokenizer accepts only a real list of str.
    ids = tok([str(t) for t in ds["text"]], add_special_tokens=False)["input_ids"]
    flat = np.fromiter((t for seq in ids for t in (*seq, eot)), dtype=np.uint16)
    flat.tofile(out / f"{split}.bin")
    meta[f"{split}_tokens"] = int(flat.size)
    print(split, flat.size, "tokens")
(out / "meta.json").write_text(json.dumps(meta))
