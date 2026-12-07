#!/usr/bin/env bash
# Prep, LoRA training and scoring for one experiment, in one job on the GPU box:
#   atelier gpu <exp> -- bash -lc 'bash experiment.sh [RANK ...] [NAME=ADAPTER_DIR ...]'
# Each RANK trains its own adapter into out/r<RANK>/ from config.yaml, with lora_r = RANK and
# lora_alpha = 2 x RANK. With no RANK, config.yaml trains as written into out/. score.py then
# scores the base model, every adapter trained here and each NAME=ADAPTER_DIR in one pass, into
# out/score.json keyed base, NAME and r<RANK>.
#
# Halo resolves ./ paths in a config from its own directory (/workspace), not the working
# directory, so it gets copies with absolute paths. config.yaml stays as the agent wrote it,
# because atelier hashes it as the job's input.
set -euo pipefail
dir="${PH_EXP_DIR:-$PWD}"
ranks=()
score_args=()
for a in "$@"; do
  if [[ $a =~ ^[0-9]+$ ]]; then
    ranks+=("$((10#$a))")
  elif [[ $a == ?*=?* && $a != -* ]]; then
    score_args+=("$a")
  else
    # Checked before any work: an argument score.py rejects would otherwise fail the job after
    # every adapter had trained.
    echo "experiment.sh: unknown argument '$a'; usage: experiment.sh [RANK ...] [NAME=ADAPTER_DIR ...]" >&2
    exit 2
  fi
done
# The single-config form clears all of out/ for Halo, which would delete an earlier sweep's
# adapters after this job had paid for training.
if [ ${#ranks[@]} -eq 0 ] && compgen -G 'out/r[0-9]*' > /dev/null; then
  echo "experiment.sh: out/ holds an earlier rank sweep; pass ranks, or train this config in a new experiment" >&2
  exit 2
fi
absolute=(-e "s#\./data/#$dir/data/#g")

mkdir -p data
python prep_agnews.py data 4000 500
# The experiment directory on the GPU box outlives a job, and Halo refuses an output_dir that
# already exists, so a retry clears what the earlier attempt wrote.
if [ ${#ranks[@]} -eq 0 ]; then
  sed "${absolute[@]}" -e "s#^output_dir: \./#output_dir: $dir/#" config.yaml > config.abs.yaml
  rm -rf out
  halo launch sft config.abs.yaml
fi
for r in ${ranks[@]+"${ranks[@]}"}; do
  sed "${absolute[@]}" -e "s#^lora_r: .*#lora_r: $r#" -e "s#^lora_alpha: .*#lora_alpha: $((2 * r))#" \
    -e "s#^output_dir: .*#output_dir: $dir/out/r$r#" config.yaml > "config.r$r.yaml"
  rm -rf "out/r$r"
  halo launch sft "config.r$r.yaml"
  # The last checkpoint, whatever max_steps the agent set.
  last="$(ls -d "out/r$r"/checkpoint-* | sort -V | tail -n 1)"
  score_args+=("r$r=$last")
done
mkdir -p out
python score.py data/heldout.jsonl ${score_args[@]+"${score_args[@]}"} > out/score.json
