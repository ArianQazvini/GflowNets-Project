#!/bin/bash
# Environment for Alliance clusters (we used Vulcan): loads the modules, creates the venv
# the first time (packages from the Alliance wheelhouse) and activates it.
#
#   source experiments/slurm/setup_gfn_env.sh [venv_dir]
#
# On other machines use a normal venv + pip install -r requirements.txt instead.


module --force purge
module load StdEnv/2023 gcc/12.3 cuda/13.2 cudnn/9.21.1.3 python/3.11.5

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEFAULT_VENV="${SCRATCH:-$HOME}/venvs/gfn-skill"
VENV_DIR="${1:-$DEFAULT_VENV}"

if [ ! -d "$VENV_DIR/bin" ]; then
    python -m venv "$VENV_DIR"
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"
    pip install --no-index --upgrade pip -q
    pip install --no-index -q -r "$REPO_ROOT/requirements.txt"
else
    # shellcheck disable=SC1091
    source "$VENV_DIR/bin/activate"
fi

export HF_HOME="${HF_HOME:-${SCRATCH:-$HOME}/hf_cache}"
export TOKENIZERS_PARALLELISM=false

echo "Environment active at: $VENV_DIR"
