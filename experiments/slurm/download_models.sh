#!/bin/bash
# Download the attacker, victim and embedding models into HF_HOME. Run once, somewhere with
# internet (the login node on Alliance clusters), before submitting jobs.

set -euo pipefail

export HF_HOME="${HF_HOME:-${SCRATCH:-$HOME}/hf_cache}"

python -c "
from huggingface_hub import snapshot_download

for repo_id in ['Qwen/Qwen2.5-1.5B', 'Qwen/Qwen2.5-1.5B-Instruct', 'BAAI/bge-small-en-v1.5']:
    print(f'Downloading {repo_id} ...')
    print('  ->', snapshot_download(repo_id=repo_id))
"
