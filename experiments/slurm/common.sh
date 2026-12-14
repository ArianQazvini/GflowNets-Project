#!/bin/bash
# Shared setup sourced by every Slurm job script in this folder.
#
# Submit jobs from the repository root, for example:
#   mkdir -p logs
#   sbatch --account=<your-account> experiments/slurm/run_tb_vs_sgfn.sh
#
# Environment variables you can override (export them before calling sbatch):
#   PROJECT_DIR  repository root (default: the directory sbatch was called from)
#   RUNS_BASE    parent directory for run outputs (default: $SCRATCH/gfn_skill_runs, or ./gfn_skill_runs)
#   VENV_DIR     virtual environment used on Alliance clusters (default: $SCRATCH/venvs/gfn-skill)
#   HF_HOME      Hugging Face cache holding the three models (see download_models.sh)

PROJECT_DIR="${PROJECT_DIR:-${SLURM_SUBMIT_DIR:-$(pwd)}}"
RUNS_BASE="${RUNS_BASE:-${SCRATCH:-$PROJECT_DIR}/gfn_skill_runs}"
cd "$PROJECT_DIR"

# On Alliance (DRAC) clusters, load the modules and the virtual environment.
# Elsewhere, activate your own environment (pip install -r requirements.txt) before sbatch;
# sbatch passes the active environment on to the job.
if command -v module >/dev/null 2>&1 && [ -z "${VIRTUAL_ENV:-}" ]; then
    # shellcheck disable=SC1091
    source "$PROJECT_DIR/experiments/slurm/setup_gfn_env.sh" "${VENV_DIR:-${SCRATCH:-$HOME}/venvs/gfn-skill}"
fi

# The jobs run offline: download the models once with download_models.sh.
export HF_HOME="${HF_HOME:-${SCRATCH:-$HOME}/hf_cache}"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
