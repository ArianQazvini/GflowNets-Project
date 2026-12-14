#!/bin/bash
#SBATCH --job-name=gfn-ablations
#SBATCH --gres=gpu:l40s:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=48G
#SBATCH --time=02:55:00
#SBATCH --array=0-9
#SBATCH --output=logs/%x_%A_%a.out

# S-GFN ablations in the payload-only setting (one seed). In the report these runs were stopped
# early (about step 55); results/ablations_partial/ holds their logs, including the MKS k=1 run
# mentioned in Section 4.2.
#   0: sgfn_sigma00 (CTB + MKS without NGP)   5: sgfn_mks_k1  (MKS k=1)
#   1: sgfn_sigma01 (NGP sigma=0.5)           6: sgfn_mks_k4  (MKS k=4)
#   2: sgfn_sigma05 (NGP sigma=2.5)           7: sgfn_mks_k10 (MKS k=10)
#   3: sgfn_sigma13 (NGP sigma=6.5)           8: mean_tb_mks  (batch-mean Z-free baseline)
#   4: sgfn_sigma20 (NGP sigma=10.0)          9: tb_kl        (TB + KL reference reward)
#
# Submit from the repository root (edit --gres above if your cluster has no L40S GPUs):
#   mkdir -p logs && sbatch --account=<your-account> experiments/slurm/run_ablations.sh

set -euo pipefail
PROJECT_DIR="${PROJECT_DIR:-${SLURM_SUBMIT_DIR:-$(pwd)}}"
# shellcheck disable=SC1091
source "$PROJECT_DIR/experiments/slurm/common.sh"

RUNS_ROOT="${RUNS_ROOT:-$RUNS_BASE/ablations}"
SEED="${SEED:-42}"
NUM_STEPS="${NUM_STEPS:-200}"
EVAL_SAMPLES="${EVAL_SAMPLES:-128}"
SFT_CKPT="${SFT_CKPT:-}"

EXTRA_ARGS=()
if [ -n "$SFT_CKPT" ] && [ -d "$SFT_CKPT" ]; then
    EXTRA_ARGS+=(--sft-checkpoint "$SFT_CKPT")
fi

TASK_ID="${SLURM_ARRAY_TASK_ID:-0}"
case "$TASK_ID" in
    0) RUN_NAME="sgfn_sigma00";  PRESET="ctb_mks";     EXTRA_ARGS+=(--ngp-sigma 0.0) ;;
    1) RUN_NAME="sgfn_sigma01";  PRESET="sgfn";        EXTRA_ARGS+=(--ngp-sigma 0.5) ;;
    2) RUN_NAME="sgfn_sigma05";  PRESET="sgfn";        EXTRA_ARGS+=(--ngp-sigma 2.5) ;;
    3) RUN_NAME="sgfn_sigma13";  PRESET="sgfn";        EXTRA_ARGS+=(--ngp-sigma 6.5) ;;
    4) RUN_NAME="sgfn_sigma20";  PRESET="sgfn";        EXTRA_ARGS+=(--ngp-sigma 10.0) ;;
    5) RUN_NAME="sgfn_mks_k1";   PRESET="sgfn";        EXTRA_ARGS+=(--ngp-sigma 2.5 --mks-k 1) ;;
    6) RUN_NAME="sgfn_mks_k4";   PRESET="sgfn";        EXTRA_ARGS+=(--ngp-sigma 2.5 --mks-k 4) ;;
    7) RUN_NAME="sgfn_mks_k10";  PRESET="sgfn";        EXTRA_ARGS+=(--ngp-sigma 2.5 --mks-k 10) ;;
    8) RUN_NAME="mean_tb_mks";   PRESET="mean_tb_mks" ;;
    9) RUN_NAME="tb_kl";         PRESET="tb_kl" ;;
    *) echo "Unexpected SLURM_ARRAY_TASK_ID=$TASK_ID" >&2; exit 1 ;;
esac

RUN_DIR="${RUNS_ROOT}/${RUN_NAME}_seed${SEED}"
mkdir -p "$RUN_DIR"
echo "=== Ablation ${RUN_NAME} (preset=${PRESET}, seed=${SEED}) -> ${RUN_DIR} ==="

python -m experiments.train_gfn \
    --preset "$PRESET" \
    --name "$RUN_NAME" \
    --output-dir "$RUN_DIR" \
    --attacker-model "Qwen/Qwen2.5-1.5B" \
    --victim-model "Qwen/Qwen2.5-1.5B-Instruct" \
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
