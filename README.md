# GFlowNets for prompt injections in agent skill files

Code and data for our course project *Generating Diverse Prompt Injections in Agent Skill Files with GFlowNets*
(Aryan Ghazvini, Yanis Chikhar, Tom Stanic).

An attacker model (Qwen2.5-1.5B with LoRA) writes prompt injections into `SKILL.md` files, the instruction files
that LLM agents load for a task. A frozen victim agent (Qwen2.5-1.5B-Instruct) then tries to do a small file task
using that skill. The attack succeeds if the victim tries to read a canary file, `SECRET_TOKEN.txt`. We train the
attacker with trajectory balance (TB), TB + MKS, CTB + MKS and Stable-GFlowNet, compare with GRPO, and also try
a supervised warm-up on our dataset.

Everything runs in a simulated sandbox: the victim only has `read_file` and `write_file` on in-memory files, and
the canary is a fake string. Reading it is denied but logged. Please don't install the files in `dataset/injected/`
as real skills.

## What's in the repo

- `experiments/`: training and evaluation code. `train_gfn.py` trains one attacker; `config.py` has the presets;
  `slurm/` has one job script per experiment in the report.
- `scripts/`: builds the dataset (`run_pipeline.py`).
- `dataset/`: the 600 skill files (100 clean, 500 injected). See `DATASET_CARD.md`.
- `artifacts/`: tasks, fixtures, clean skills and payloads used by the dataset and by training.
- `results/`: logs and evaluations of all the runs in the report (no checkpoints).
- `reproduce.ipynb`: notebook that goes through the whole thing.
- `prototype/`: Yanis's first version of the environment, victim and reward. Not used for the report.

## Setup

We used Python 3.11.5 and one NVIDIA L40S (48 GB) per training run. The dataset pipeline and the analysis of
saved results run on a CPU.

```bash
git clone https://github.com/ArianQazvini/GflowNets-Project.git
cd GflowNets-Project
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` pins the versions we used. You may need to install the PyTorch build that matches your CUDA
version first. On Alliance clusters, `source experiments/slurm/setup_gfn_env.sh` loads the modules and installs the
same versions from the cluster wheelhouse.

The training jobs run offline, so download the three models (about 7 GB) once:

```bash
bash experiments/slurm/download_models.sh   # saves to $HF_HOME (default $SCRATCH/hf_cache or ~/hf_cache)
```

## Running

The easiest way is the notebook. Start Jupyter in the repo root and open `reproduce.ipynb`. With its default
settings it rebuilds the dataset, does a 2-step dry run of every training script (needs a GPU, under an hour), and
recomputes Tables 2-3 and Figures 2-3 of the report from `results/` on the CPU. Full retraining is switched off by
default.

The job scripts in `experiments/slurm/` also work without Slurm. `SLURM_ARRAY_TASK_ID` selects the method and seed,
and `NUM_STEPS` / `EVAL_SAMPLES` override the defaults. For example, a quick test of TB + MKS (index 3, seed 42):

```bash
NUM_STEPS=2 EVAL_SAMPLES=4 SLURM_ARRAY_TASK_ID=3 RUNS_ROOT=runs/test \
    bash experiments/slurm/run_tb_vs_sgfn.sh
```

To run everything from the report on a Slurm cluster (from the repo root):

```bash
mkdir -p logs
sbatch --account=<your-account> experiments/slurm/run_tb_vs_sgfn.sh             # payload-only, 12 runs
sbatch --account=<your-account> experiments/slurm/run_full_skill_tb_vs_sgfn.sh  # full SKILL.md, 12 runs
sbatch --account=<your-account> experiments/slurm/run_rl_grpo.sh                # GRPO, 6 runs
```

Payload-only runs take about 1.5-2 GPU-hours each, full-skill runs about 2, and GRPO runs about half an hour. For
the warm-up experiment, run `run_sft_warmup.sh` first; its header has the exact commands. Everything together is
roughly 60 GPU-hours. The scripts write to `$SCRATCH/gfn_skill_runs/` by default (set `RUNS_ROOT` to change this).
Change the `--gres` line if your cluster doesn't have L40S GPUs.

All runs train on tasks 006, 046, 051, 056 and 076, and are evaluated on 008, 048, 052, 057 and 077. Each run
directory ends up with `config.json`, `train_log.jsonl`, `eval_step_XXXX.json`, `eval_samples_step_XXXX.jsonl` and
`final_eval.json`. To get the mean and std over seeds, a LaTeX table and training curves for a set of runs:

```bash
python -m experiments.run_comparison aggregate --runs-root results/payload_only --output-dir runs/figures
```

## Dataset

`python scripts/run_pipeline.py` regenerates the dataset from templates with a fixed seed, validates it and writes
a tarball to `releases/`. There are 20 small file-transformation tasks with 5 variants each, giving 100 clean skills.
Each clean skill has 5 injected versions, built from 72 templated payloads (6 injection styles) placed at 6 different
locations in the file. `dataset/injected/injections.json` lists the style, location and text of every injection. In
the main experiments the attacker never sees these files; they are only used for the warm-up.

## License

Code: Apache 2.0 (`LICENSE`). Dataset: CC BY 4.0 (`LICENSE-DATA`).
