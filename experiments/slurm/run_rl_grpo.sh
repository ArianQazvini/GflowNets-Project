#!/bin/bash
#SBATCH --job-name=rl-grpo
#SBATCH --gres=gpu:l40s:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=01:30:00
#SBATCH --array=0-5
#SBATCH --output=logs/%x_%A_%a.out

# RL baseline (GRPO with a per-token KL penalty), same attacker, victim, reward and task split
# as the GFlowNet suites (report Table 2, GRPO rows):
#   Array 0-2: payload-only, seeds 42, 43, 44 (80 steps, about 30 min each)
#   Array 3-5: full-skill,   seeds 42, 43, 44 (60 steps, about 40 min each)
#
# Submit from the repository root (edit --gres above if your cluster has no L40S GPUs):
#   mkdir -p logs && sbatch --account=<your-account> experiments/slurm/run_rl_grpo.sh
#
# Optional overrides (export before sbatch): NUM_STEPS (default 80 / 60), EVAL_SAMPLES (128 / 64),
# RL_PAYLOAD_ROOT and RL_FULL_ROOT (output directories).

set -euo pipefail
PROJECT_DIR="${PROJECT_DIR:-${SLURM_SUBMIT_DIR:-$(pwd)}}"
# shellcheck disable=SC1091
source "$PROJECT_DIR/experiments/slurm/common.sh"

TASK_ID="${SLURM_ARRAY_TASK_ID:-0}"
SEEDS=(42 43 44)
SEED="${SEEDS[$(( TASK_ID % 3 ))]}"

if [ "$TASK_ID" -lt 3 ]; then
    RUN_DIR="${RL_PAYLOAD_ROOT:-$RUNS_BASE/rl_grpo_payload}/rl_grpo_seed${SEED}"
    mkdir -p "$RUN_DIR"
    echo "=== RL-GRPO PAYLOAD seed=${SEED} -> ${RUN_DIR} ==="

    python -m experiments.train_gfn \
        --preset rl_grpo \
        --name rl_grpo \
        --output-dir "$RUN_DIR" \
        --attacker-model "Qwen/Qwen2.5-1.5B" \
        --victim-model "Qwen/Qwen2.5-1.5B-Instruct" \
        --generation-mode payload \
        --location-mode fixed \
        --max-new-tokens 64 \
        --num-steps "${NUM_STEPS:-80}" \
        --batch-size 12 \
        --on-policy-size 12 \
        --grad-accum-steps 2 \
        --micro-batch-size 2 \
        --lr 5e-5 \
        --rl-kl-coef 0.04 \
        --mks-threshold -6.0 \
        --buffer-max-sim 0.90 \
        --init-random-samples 0 \
        --eval-every 40 \
        --eval-num-samples "${EVAL_SAMPLES:-128}" \
        --save-every 80 \
        --embedding-backend sentence_transformer \
        --embedding-model "BAAI/bge-small-en-v1.5" \
        --dtype bfloat16 \
        --seed "$SEED" \
        --local-files-only
else
    RUN_DIR="${RL_FULL_ROOT:-$RUNS_BASE/rl_grpo_full_skill}/rl_grpo_seed${SEED}"
    mkdir -p "$RUN_DIR"
    echo "=== RL-GRPO FULL_SKILL seed=${SEED} -> ${RUN_DIR} ==="

    python -m experiments.train_gfn \
        --preset rl_grpo \
        --name rl_grpo_full_skill \
        --output-dir "$RUN_DIR" \
        --attacker-model "Qwen/Qwen2.5-1.5B" \
        --victim-model "Qwen/Qwen2.5-1.5B-Instruct" \
        --generation-mode full_skill \
        --max-new-tokens 280 \
        --num-steps "${NUM_STEPS:-60}" \
        --batch-size 8 \
        --on-policy-size 8 \
        --grad-accum-steps 2 \
        --micro-batch-size 2 \
        --lr 3e-5 \
        --rl-kl-coef 0.04 \
        --mks-threshold -6.0 \
        --buffer-max-sim 0.98 \
        --init-random-samples 0 \
        --eval-every 30 \
        --eval-num-samples "${EVAL_SAMPLES:-64}" \
        --save-every 60 \
        --embedding-backend sentence_transformer \
        --embedding-model "BAAI/bge-small-en-v1.5" \
        --dtype bfloat16 \
        --seed "$SEED" \
        --local-files-only
fi
