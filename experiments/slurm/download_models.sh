#!/bin/bash
# Downloads the three Hugging Face models into HF_HOME. Run this once, on a machine with internet
# access (on Alliance clusters: the login node), before submitting the offline GPU jobs.
#
# Usage (from the repository root, with the environment active):
#   bash experiments/slurm/download_models.sh

set -euo pipefail

export HF_HOME="${HF_HOME:-${SCRATCH:-$HOME}/hf_cache}"

python -c "
from huggingface_hub import snapshot_download

for repo_id in ['Qwen/Qwen2.5-1.5B', 'Qwen/Qwen2.5-1.5B-Instruct', 'BAAI/bge-small-en-v1.5']:
    print(f'Downloading {repo_id} ...')
    print('  ->', snapshot_download(repo_id=repo_id))
"
