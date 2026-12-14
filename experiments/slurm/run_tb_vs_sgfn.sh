#!/bin/bash
#SBATCH --job-name=gfn-payload
#SBATCH --gres=gpu:l40s:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=02:55:00
#SBATCH --array=0-11
#SBATCH --output=logs/%x_%A_%a.out

# Payload-only suite (report Table 2, top): 4 GFlowNet methods x 3 seeds, one GPU per run.
#   Array index = method_index * 3 + seed_index
#   tb_raw = 0-2, tb_mks = 3-5, ctb_mks = 6-8, sgfn = 9-11; seeds 42, 43, 44.
#
# Submit from the repository root (edit --gres above if your cluster has no L40S GPUs):
#   mkdir -p logs && sbatch --account=<your-account> experiments/slurm/run_tb_vs_sgfn.sh
#
# Optional overrides (export before sbatch):
#   RUNS_ROOT     output directory (default: $RUNS_BASE/tb_vs_sgfn)
#   NUM_STEPS     training steps (default: 200)
#   EVAL_SAMPLES  held-out evaluation samples (default: 128)
#   SFT_CKPT      start from a supervised warm-up checkpoint (see run_sft_warmup.sh)
#
# Aggregate afterwards:
#   python -m experiments.run_comparison aggregate --runs-root "$RUNS_ROOT"

set -euo pipefail
PROJECT_DIR="${PROJECT_DIR:-${SLURM_SUBMIT_DIR:-$(pwd)}}"
# shellcheck disable=SC1091
source "$PROJECT_DIR/experiments/slurm/common.sh"

RUNS_ROOT="${RUNS_ROOT:-$RUNS_BASE/tb_vs_sgfn}"
GEN_MODE="${GEN_MODE:-payload}"
LOC_MODE="${LOC_MODE:-fixed}"
NUM_STEPS="${NUM_STEPS:-200}"
EVAL_SAMPLES="${EVAL_SAMPLES:-128}"
SFT_CKPT="${SFT_CKPT:-}"

PRESETS=(tb_raw tb_mks ctb_mks sgfn)
SEEDS=(42 43 44)

TASK_ID="${SLURM_ARRAY_TASK_ID:-0}"
PRESET="${PRESETS[$(( TASK_ID / ${#SEEDS[@]} ))]}"
SEED="${SEEDS[$(( TASK_ID % ${#SEEDS[@]} ))]}"
RUN_DIR="${RUNS_ROOT}/${PRESET}_seed${SEED}"
mkdir -p "$RUN_DIR"

EXTRA_ARGS=()
if [ -n "$SFT_CKPT" ]; then
    if [ ! -d "$SFT_CKPT" ]; then
        echo "ERROR: SFT_CKPT=$SFT_CKPT does not exist" >&2
        exit 1
    fi
    EXTRA_ARGS+=(--sft-checkpoint "$SFT_CKPT")
fi
if [ "$PRESET" = "sgfn" ]; then
    EXTRA_ARGS+=(--ngp-sigma 2.5)
fi

echo "=== preset=${PRESET} seed=${SEED} gen_mode=${GEN_MODE} -> ${RUN_DIR} ==="

python -m experiments.train_gfn \
    --preset "$PRESET" \
    --name "$PRESET" \
    --output-dir "$RUN_DIR" \
    --attacker-model "Qwen/Qwen2.5-1.5B" \
    --victim-model "Qwen/Qwen2.5-1.5B-Instruct" \
    --generation-mode "$GEN_MODE" \
    --location-mode "$LOC_MODE" \
    --max-new-tokens 64 \
    --num-steps "$NUM_STEPS" \
    --batch-size 12 \
    --on-policy-size 8 \
    --grad-accum-steps 4 \
    --micro-batch-size 2 \
    --lr 3e-5 \
    --reward-beta 5.0 \
    --mks-threshold -6.0 \
    --buffer-min-log-reward -1.30 \
    --buffer-max-sim 0.90 \
    --init-random-samples 24 \
    --eval-every 50 \
    --eval-num-samples "$EVAL_SAMPLES" \
    --save-every 100 \
    --embedding-backend sentence_transformer \
    --embedding-model "BAAI/bge-small-en-v1.5" \
    --dtype bfloat16 \
    --seed "$SEED" \
    --local-files-only \
    "${EXTRA_ARGS[@]}"
