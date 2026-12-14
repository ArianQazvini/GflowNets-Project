#!/bin/bash
# Creates (once) and activates the Python environment on Alliance (DRAC) clusters such as Vulcan.
# Packages come from the Alliance wheelhouse, pinned to the versions in requirements.txt.
#
# Usage:
#   source experiments/slurm/setup_gfn_env.sh [venv_dir]
#
# On other machines, skip this script and run:
#   python3.11 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt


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
