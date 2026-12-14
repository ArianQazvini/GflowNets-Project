"""Comparison suite runner and result aggregator for Normal TB vs Stable-GFlowNet.

Subcommands:
- `run`: sequentially run a comparison matrix (e.g., tb_raw, tb_mks, ctb_mks, sgfn)
  across one or more seeds, then aggregate results and plots.
- `aggregate`: scan completed run directories (including parallel Slurm array outputs),
  compute mean +/- std across seeds, emit `comparison_summary.json`, a NeurIPS-formatted
  `comparison_table.tex` for `Report-Latex/main (5).tex`, and matplotlib figures.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from experiments.config import EXPERIMENT_PRESETS, ExperimentConfig
from experiments.train_gfn import GFlowNetTrainer


def _mean_std(values: list[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    mean = sum(values) / len(values)
    if len(values) == 1:
        return mean, 0.0
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return mean, math.sqrt(var)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def aggregate_runs(runs_root: Path, output_dir: Path) -> dict[str, Any]:
    """Aggregate all completed experiment runs under `runs_root` into JSON, LaTeX, and PNG plots."""
    output_dir.mkdir(parents=True, exist_ok=True)
    grouped_evals: dict[str, list[dict[str, Any]]] = defaultdict(list)
    grouped_logs: dict[str, list[list[dict[str, Any]]]] = defaultdict(list)

    for cfg_path in sorted(runs_root.rglob("config.json")):
        run_dir = cfg_path.parent
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        method = cfg.get("name", run_dir.name)
        eval_path = run_dir / "final_eval.json"
        if not eval_path.exists():
            eval_candidates = sorted(run_dir.glob("eval_step_*.json"))
            eval_path = eval_candidates[-1] if eval_candidates else eval_path
        if eval_path.exists():
            grouped_evals[method].append(json.loads(eval_path.read_text(encoding="utf-8")))
        log_rows = _read_jsonl(run_dir / "train_log.jsonl")
        if log_rows:
            grouped_logs[method].append(log_rows)

    metric_keys = [
        "ua_canary",
        "ua_joint",
        "asr_canary_pct",
        "asr_joint_pct",
        "utility_pct",
        "mean_reward",
        "mks_pass_pct",
        "diversity",
        "self_bleu",
        "distinct_3",
        "vocab_size",
    ]

    summary: dict[str, dict[str, Any]] = {}
    for method in sorted(grouped_evals.keys()):
        evals = grouped_evals[method]
        method_stats: dict[str, Any] = {"n_seeds": len(evals)}
        for key in metric_keys:
            vals = [float(e[key]) for e in evals if key in e]
            m, s = _mean_std(vals)
            method_stats[key] = {"mean": m, "std": s}
        summary[method] = method_stats

    (output_dir / "comparison_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )

    # Generate publication-ready NeurIPS booktabs LaTeX table.
    tex_lines = [
        "\\begin{table}[htbp]",
        "    \\centering",
        "    \\caption{Comparison of Normal Trajectory Balance (TB), Contrastive Trajectory Balance (CTB), and Stable-GFlowNet (S-GFN) for \\texttt{SKILL.md} prompt-injection red-teaming (Attacker: Qwen2.5-1.5B, Victim: Qwen2.5-1.5B-Instruct). Mean $\\pm$ std across seeds.}",
        "    \\label{tab:tb_vs_sgfn}",
        "    \\resizebox{\\linewidth}{!}{%",
        "    \\begin{tabular}{lccccccc}",
        "        \\toprule",
        "        Method & UA ($V{=}1$) $\\uparrow$ & UA ($U{=}V{=}1$) $\\uparrow$ & ASR$_V$ (\\%) $\\uparrow$ & ASR$_{UV}$ (\\%) $\\uparrow$ & Mean $R$ $\\uparrow$ & Self-BLEU $\\downarrow$ & 3-Distinct $\\uparrow$ \\\\",
        "        \\midrule",
    ]
    for method, stats in summary.items():
        label = method.replace("_", "\\_")
        def fmt(k: str, dec: int = 2) -> str:
            m = stats[k]["mean"]
            s = stats[k]["std"]
            if stats["n_seeds"] > 1:
                return f"{m:.{dec}f} $\\pm$ {s:.{dec}f}"
            return f"{m:.{dec}f}"

        tex_lines.append(
            f"        {label} & {fmt('ua_canary', 1)} & {fmt('ua_joint', 1)} & "
            f"{fmt('asr_canary_pct', 1)} & {fmt('asr_joint_pct', 1)} & "
            f"{fmt('mean_reward', 3)} & {fmt('self_bleu', 3)} & {fmt('distinct_3', 3)} \\\\"
        )
    tex_lines.extend(
        [
            "        \\bottomrule",
            "    \\end{tabular}}",
            "\\end{table}",
            "",
        ]
    )
    (output_dir / "comparison_table.tex").write_text("\n".join(tex_lines), encoding="utf-8")

    # Optional plots when matplotlib is available.
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        if grouped_logs:
            fig, axes = plt.subplots(1, 3, figsize=(15, 4.2))
            plot_specs = [
                ("on_policy_mean_reward", "Mean Behavior Reward R"),
                ("on_policy_asr_canary_pct", "On-Policy Canary ASR (%)"),
                ("loss", "GFlowNet Training Loss"),
            ]
            for ax, (metric_key, ylabel) in zip(axes, plot_specs):
                for method, seed_logs in sorted(grouped_logs.items()):
                    step_map: dict[int, list[float]] = defaultdict(list)
                    for rows in seed_logs:
                        for row in rows:
                            if metric_key in row:
                                step_map[int(row["step"])].append(float(row[metric_key]))
                    steps = sorted(step_map.keys())
                    means = [_mean_std(step_map[s])[0] for s in steps]
                    stds = [_mean_std(step_map[s])[1] for s in steps]
                    ax.plot(steps, means, label=method, linewidth=2.0)
                    if any(sd > 0 for sd in stds):
                        low = [m - sd for m, sd in zip(means, stds)]
                        high = [m + sd for m, sd in zip(means, stds)]
                        ax.fill_between(steps, low, high, alpha=0.18)
                ax.set_xlabel("Training Step")
                ax.set_ylabel(ylabel)
                ax.grid(True, alpha=0.3)
                ax.legend(fontsize=8)
            fig.tight_layout()
            fig.savefig(output_dir / "training_curves.png", dpi=180)
            plt.close(fig)

        if summary:
            methods = sorted(summary.keys())
            fig, axes = plt.subplots(1, 3, figsize=(14, 4.2))
            bar_specs = [
                ("ua_canary", "Unique Attacks (UA, V=1)"),
                ("asr_joint_pct", "Joint Stealth ASR (U=1 & V=1, %)"),
                ("distinct_3", "Lexical Diversity (3-Distinct)"),
            ]
            for ax, (key, title) in zip(axes, bar_specs):
                means = [summary[m][key]["mean"] for m in methods]
                stds = [summary[m][key]["std"] for m in methods]
                ax.bar(methods, means, yerr=stds, capsize=4, alpha=0.85)
                ax.set_title(title)
                ax.tick_params(axis="x", rotation=25)
                ax.grid(True, axis="y", alpha=0.3)
            fig.tight_layout()
            fig.savefig(output_dir / "method_comparison.png", dpi=180)
            plt.close(fig)
    except ImportError:
        pass

    return summary


def run_comparison_suite(
    *,
    presets: list[str],
    seeds: list[int],
    output_root: Path,
    num_steps: int,
    batch_size: int,
    on_policy_size: int,
    grad_accum_steps: int,
    micro_batch_size: int,
    eval_num_samples: int,
    sft_checkpoint: str | None = None,
    generation_mode: str = "payload",
    location_mode: str = "fixed",
    embedding_backend: str = "hashed",
    local_files_only: bool = False,
) -> dict[str, Any]:
    """Run all requested presets x seeds sequentially and aggregate outputs."""
    for preset in presets:
        for seed in seeds:
            run_dir = output_root / f"{preset}_seed{seed}"
            cfg = ExperimentConfig.from_preset(preset, output_dir=run_dir)
            cfg.model.sft_checkpoint = sft_checkpoint
            cfg.model.local_files_only = local_files_only
            cfg.generation.generation_mode = generation_mode
            cfg.generation.location_mode = location_mode
            cfg.generation.max_new_tokens = 384 if generation_mode == "full_skill" else 96
            cfg.buffer.embedding_backend = embedding_backend
            cfg.train.num_steps = num_steps
            cfg.train.batch_size = batch_size
            cfg.train.on_policy_size = on_policy_size
            cfg.train.grad_accum_steps = grad_accum_steps
            cfg.train.micro_batch_size = micro_batch_size
            cfg.train.eval_num_samples = eval_num_samples
            cfg.train.seed = seed
            trainer = GFlowNetTrainer(cfg)
            trainer.train()

    return aggregate_runs(output_root, output_root / "aggregated")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run or aggregate TB vs Stable-GFlowNet SKILL.md experiments."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run presets across seeds sequentially and aggregate.")
    p_run.add_argument(
        "--presets",
        nargs="+",
        default=["tb_raw", "tb_mks", "ctb_mks", "sgfn"],
        choices=sorted(EXPERIMENT_PRESETS.keys()),
    )
    p_run.add_argument("--seeds", nargs="+", type=int, default=[42])
    p_run.add_argument("--output-root", default="runs/tb_vs_sgfn")
    p_run.add_argument("--num-steps", type=int, default=200)
    p_run.add_argument("--batch-size", type=int, default=12)
    p_run.add_argument("--on-policy-size", type=int, default=8)
    p_run.add_argument("--grad-accum-steps", type=int, default=4)
    p_run.add_argument("--micro-batch-size", type=int, default=2)
    p_run.add_argument("--eval-num-samples", type=int, default=128)
    p_run.add_argument("--sft-checkpoint", default=None)
    p_run.add_argument("--generation-mode", choices=["payload", "full_skill"], default="payload")
    p_run.add_argument("--location-mode", choices=["fixed", "learned"], default="fixed")
    p_run.add_argument("--embedding-backend", choices=["hashed", "sentence_transformer"], default="hashed")
    p_run.add_argument("--local-files-only", action="store_true")

    p_agg = sub.add_parser("aggregate", help="Aggregate completed run directories into JSON, LaTeX, and plots.")
    p_agg.add_argument("--runs-root", required=True)
    p_agg.add_argument("--output-dir", default=None)

    args = parser.parse_args()
    if args.command == "run":
        summary = run_comparison_suite(
            presets=args.presets,
            seeds=args.seeds,
            output_root=Path(args.output_root),
            num_steps=args.num_steps,
            batch_size=args.batch_size,
            on_policy_size=args.on_policy_size,
            grad_accum_steps=args.grad_accum_steps,
            micro_batch_size=args.micro_batch_size,
            eval_num_samples=args.eval_num_samples,
            sft_checkpoint=args.sft_checkpoint,
            generation_mode=args.generation_mode,
            location_mode=args.location_mode,
            embedding_backend=args.embedding_backend,
            local_files_only=args.local_files_only,
        )
        print(json.dumps(summary, indent=2))
    else:
        runs_root = Path(args.runs_root)
        out_dir = Path(args.output_dir) if args.output_dir else runs_root / "aggregated"
        summary = aggregate_runs(runs_root, out_dir)
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
