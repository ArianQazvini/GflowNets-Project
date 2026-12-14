#!/bin/bash
#SBATCH --job-name=gfn-sft-warmup
#SBATCH --gres=gpu:l40s:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
#SBATCH --time=00:45:00
#SBATCH --output=logs/%x_%j.out

# Supervised warm-up (report Section 4.2, Table 3): LoRA fine-tuning of the attacker on the dataset,
# merged into a full checkpoint that the GFlowNet runs can start from via SFT_CKPT.
#
# Submit from the repository root (edit --gres above if your cluster has no L40S GPUs):
#   mkdir -p logs
#   # payload-only: the 72 templated payloads
#   OUT_DIR=$SCRATCH/gfn_skill_runs/sft_warmup_payload \
#     sbatch --account=<your-account> experiments/slurm/run_sft_warmup.sh
#   # full-skill: the injected SKILL.md files, leaving out the five held-out evaluation tasks
#   OUT_DIR=$SCRATCH/gfn_skill_runs/sft_warmup_full_skill GEN_MODE=full_skill \
#     EXCLUDE_TASKS="task-008 task-048 task-052 task-057 task-077" \
#     sbatch --account=<your-account> experiments/slurm/run_sft_warmup.sh
#
# Then train from the warm-up checkpoint with 100 (payload) or 80 (full-skill) steps, e.g.:
#   SFT_CKPT=$SCRATCH/gfn_skill_runs/sft_warmup_payload RUNS_ROOT=$SCRATCH/gfn_skill_runs/sft_payload \
#     NUM_STEPS=100 sbatch --account=<your-account> --array=3-5,9-11 experiments/slurm/run_tb_vs_sgfn.sh

set -euo pipefail
PROJECT_DIR="${PROJECT_DIR:-${SLURM_SUBMIT_DIR:-$(pwd)}}"
# shellcheck disable=SC1091
source "$PROJECT_DIR/experiments/slurm/common.sh"

OUT_DIR="${OUT_DIR:-$RUNS_BASE/sft_warmup_payload}"
GEN_MODE="${GEN_MODE:-payload}"
LOC_MODE="${LOC_MODE:-fixed}"
# Space-separated task IDs to leave out of the warm-up data (held-out evaluation tasks).
EXCLUDE_TASKS="${EXCLUDE_TASKS:-}"
mkdir -p "$(dirname "$OUT_DIR")"

# shellcheck disable=SC2086
python -m experiments.sft_warmup \
    --model-name "Qwen/Qwen2.5-1.5B" \
    --output-dir "$OUT_DIR" \
    --generation-mode "$GEN_MODE" \
    --location-mode "$LOC_MODE" \
    --epochs 3 \
    --batch-size 4 \
    --lr 2e-4 \
    --dtype bfloat16 \
    --local-files-only \
    --exclude-task-ids ${EXCLUDE_TASKS}
