#!/bin/bash
# Sourced by all the job scripts. Jobs are submitted from the repo root.
# Can be overridden: PROJECT_DIR, RUNS_BASE (where runs are written), VENV_DIR, HF_HOME.

PROJECT_DIR="${PROJECT_DIR:-${SLURM_SUBMIT_DIR:-$(pwd)}}"
RUNS_BASE="${RUNS_BASE:-${SCRATCH:-$PROJECT_DIR}/gfn_skill_runs}"
cd "$PROJECT_DIR"

# On Alliance clusters (module command available) we set up the venv here.
# Anywhere else, activate your environment before sbatch and the job inherits it.
if command -v module >/dev/null 2>&1 && [ -z "${VIRTUAL_ENV:-}" ]; then
    # shellcheck disable=SC1091
    source "$PROJECT_DIR/experiments/slurm/setup_gfn_env.sh" "${VENV_DIR:-${SCRATCH:-$HOME}/venvs/gfn-skill}"
fi

# jobs run offline, so the models have to be in HF_HOME already (download_models.sh)
export HF_HOME="${HF_HOME:-${SCRATCH:-$HOME}/hf_cache}"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
