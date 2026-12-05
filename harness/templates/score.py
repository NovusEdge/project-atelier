"""Score the base model and any LoRA adapters on held-out AG News rows. Prints one JSON object.

Usage: python score.py HELDOUT_JSONL [NAME=ADAPTER_DIR ...] [--base MODEL] [--limit N]
"""

import argparse
import json

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

LABELS = ["World", "Sports", "Business", "Sci/Tech"]
# Lenient parse: the label whose keyword appears first, so the base model is not marked wrong for "The topic is Sports".
KEYWORDS = {"World": ["world"], "Sports": ["sport"], "Business": ["business"], "Sci/Tech": ["sci", "tech"]}


def parse(answer: str) -> str | None:
    text = answer.lower()
    hits = [(text.find(k), label) for label, keys in KEYWORDS.items() for k in keys if k in text]
    return min(hits)[1] if hits else None


def predict(model, tok, prompts: list[str], batch_size: int = 64) -> list[str]:
    out = []
    for i in range(0, len(prompts), batch_size):
        texts = [
            tok.apply_chat_template(
                [{"role": "user", "content": p}], tokenize=False, add_generation_prompt=True, enable_thinking=False
            )
            for p in prompts[i : i + batch_size]
        ]
        enc = tok(texts, return_tensors="pt", padding=True).to(model.device)
        with torch.no_grad():
            gen = model.generate(**enc, max_new_tokens=8, do_sample=False)
        out += tok.batch_decode(gen[:, enc["input_ids"].shape[1] :], skip_special_tokens=True)
    return out


def score(model, tok, rows: list[dict]) -> dict:
    answers = predict(model, tok, [r["prompt"] for r in rows])
    n = len(rows)
    return {
        "exact": sum(a.strip() == r["label"] for a, r in zip(answers, rows)) / n,
        "lenient": sum(parse(a) == r["label"] for a, r in zip(answers, rows)) / n,
        "samples": answers[:3],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("heldout")
    ap.add_argument("adapters", nargs="*", help="NAME=ADAPTER_DIR")
    ap.add_argument("--base", default="Qwen/Qwen3-0.6B")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()

    rows = [json.loads(line) for line in open(args.heldout)][: args.limit]
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(args.base, padding_side="left")

    def load_base():
        return AutoModelForCausalLM.from_pretrained(args.base, dtype=torch.bfloat16).to(device).eval()

    results = {"n": len(rows), "base": score(load_base(), tok, rows)}
    for spec in args.adapters:
        name, path = spec.split("=", 1)
        results[name] = score(PeftModel.from_pretrained(load_base(), path).eval(), tok, rows)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
