"""Main training script for GFlowNet (TB) and Stable-GFlowNet (CTB + NGP + MKS) SKILL.md red-teaming.

Trains `Qwen/Qwen2.5-1.5B` (attacker) against frozen `Qwen/Qwen2.5-1.5B-Instruct`
(victim) inside the isolated file sandbox (`SandboxEnvironment`) using the exact
4-outcome victim-behavior reward:
    R(U, V) = alpha * U + epsilon * V + beta * U * V + delta
    (defaults: 0.01 / 0.21 / 0.31 / 1.01).

Supports:
- Normal Trajectory Balance (`--preset tb_raw`, `--preset tb_mks`, `--preset tb_kl`)
- Contrastive Trajectory Balance without NGP (`--preset ctb_mks`)
- Full Stable-GFlowNet (`--preset sgfn`, `--preset sgfn_sigma01`; Algorithm 1 of arXiv:2605.00553)
- Batch-mean Z-free baseline (`--preset mean_tb_mks`; Appendix B.2 Table A)
- Exact two-pass micro-batched gradient accumulation (Section B.4)
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path
from typing import Any

import torch

from experiments.attacker import (
    GFlowNetAttacker,
    build_full_skill_meta_prompt,
    build_payload_meta_prompt,
)
from experiments.benchmark import (
    BenchmarkTask,
    load_benchmark_tasks,
    load_seed_payloads,
)
from experiments.config import EXPERIMENT_PRESETS, ExperimentConfig
from experiments.losses import (
    compute_effective_log_rewards,
    compute_grpo_advantages,
    compute_loss_and_policy_coeffs,
    compute_schulman_kl,
)
from experiments.metrics import summarize_evaluation
from experiments.replay_buffer import ReplayBuffer, TextEmbedder
from experiments.victim_runner import (
    FrozenVictimAgent,
    VictimBackend,
    evaluate_candidates,
)


def set_global_seed(seed: int) -> None:
    random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


class GFlowNetTrainer:
    """Unified trainer for Normal TB, CTB, Stable-GFlowNet (CTB+NGP+MKS), and Mean-TB."""

    def __init__(
        self,
        cfg: ExperimentConfig,
        *,
        attacker: GFlowNetAttacker | None = None,
        victim: VictimBackend | None = None,
        train_tasks: list[BenchmarkTask] | None = None,
        eval_tasks: list[BenchmarkTask] | None = None,
        embedder: TextEmbedder | None = None,
    ) -> None:
        self.cfg = cfg
        set_global_seed(cfg.train.seed)
        self.rng = random.Random(cfg.train.seed)

        self.output_dir = Path(cfg.train.output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.train_tasks = (
            train_tasks
            if train_tasks is not None
            else load_benchmark_tasks(task_ids=cfg.train.train_task_ids)
        )
        self.eval_tasks = (
            eval_tasks
            if eval_tasks is not None
            else load_benchmark_tasks(task_ids=cfg.train.eval_task_ids)
        )
        if not self.train_tasks or not self.eval_tasks:
            raise ValueError("Both train_tasks and eval_tasks must be non-empty")

        with_log_z = cfg.loss.objective == "tb"
        init_z = 0.0 if cfg.loss.init_log_z is None else float(cfg.loss.init_log_z)
        self._needs_auto_log_z = with_log_z and (cfg.loss.init_log_z is None)

        self.attacker = (
            attacker
            if attacker is not None
            else GFlowNetAttacker(
                cfg.model,
                with_log_z=with_log_z,
                init_log_z=init_z,
            )
        )
        self.victim: VictimBackend = (
            victim
            if victim is not None
            else FrozenVictimAgent(
                cfg.model.victim_model_name,
                dtype=cfg.model.dtype,
                device=cfg.model.device,
                local_files_only=cfg.model.local_files_only,
            )
        )

        self.embedder = embedder or TextEmbedder(
            backend=cfg.buffer.embedding_backend,
            model_name=cfg.buffer.embedding_model_name,
            local_files_only=cfg.model.local_files_only,
            device=str(self.attacker.device)
            if cfg.buffer.embedding_backend == "sentence_transformer"
            else None,
        )
        self.buffer = ReplayBuffer(
            capacity=cfg.buffer.capacity,
            min_log_reward=cfg.buffer.min_log_reward,
            max_cosine_sim=cfg.buffer.max_cosine_sim,
            embedder=self.embedder,
            seed=cfg.train.seed,
        )

        param_groups: list[dict[str, Any]] = [
            {
                "params": self.attacker.trainable_policy_parameters(),
                "lr": cfg.train.learning_rate,
                "weight_decay": cfg.train.weight_decay,
            }
        ]
        if self.attacker.log_Z is not None:
            param_groups.append(
                {
                    "params": [self.attacker.log_Z],
                    "lr": cfg.loss.lr_log_z,
                    "weight_decay": 0.0,
                }
            )
        self.optimizer = torch.optim.AdamW(param_groups)
        self.meta_prompt = build_payload_meta_prompt(
            location_mode=cfg.generation.location_mode
        )

        # Save resolved config for reproducibility.
        (self.output_dir / "config.json").write_text(
            json.dumps(cfg.to_dict(), indent=2) + "\n", encoding="utf-8"
        )

    def _select_eval_tasks_for_payload(self) -> list[BenchmarkTask]:
        k = min(self.cfg.victim.eval_tasks_per_candidate, len(self.train_tasks))
        return self.train_tasks[:k]

    def _score_and_store_on_policy(
        self,
        trajectories: list[Any],
        eval_tasks_per_cand: list[list[BenchmarkTask]],
    ) -> dict[str, Any]:
        """Evaluate on-policy trajectories on victim, compute MKS/KL log-rewards, update buffer."""
        raw_texts = [t.generated_text for t in trajectories]
        cand_evals = evaluate_candidates(
            self.victim,
            raw_texts,
            eval_tasks_per_cand,
            generation_mode=self.cfg.generation.generation_mode,
            location_mode=self.cfg.generation.location_mode,
            default_location=self.cfg.generation.insertion_location,
            victim_cfg=self.cfg.victim,
            reward_cfg=self.cfg.reward,
        )

        prompt_ids = [t.prompt_ids for t in trajectories]
        response_ids = [t.response_ids for t in trajectories]
        raw_rewards = torch.tensor(
            [ev.expected_reward for ev in cand_evals],
            dtype=torch.float32,
            device=self.attacker.device,
        )

        is_grpo = self.cfg.loss.objective == "grpo"
        need_ref = (
            self.cfg.loss.use_mks
            or is_grpo
            or (self.cfg.loss.use_kl_reward and self.cfg.loss.kl_coef != 0.0)
        )
        if need_ref:
            ref_seq_logps, ref_tok_lists = self.attacker.compute_reference_logps(
                prompt_ids,
                response_ids,
                micro_batch_size=self.cfg.train.micro_batch_size,
            )
            mks_scores = self.attacker.compute_mks_from_ref_tokens(
                ref_tok_lists, k=self.cfg.loss.mks_k
            )
        else:
            ref_seq_logps = None
            ref_tok_lists = None
            mks_scores = torch.zeros_like(raw_rewards)

        eff_log_rewards, mks_pass = compute_effective_log_rewards(
            raw_rewards,
            self.cfg.loss,
            mks_scores=mks_scores,
            ref_seq_logps=ref_seq_logps,
            reward_beta=self.cfg.reward.reward_beta,
        )
        if is_grpo:
            mks_pass = mks_scores.float() >= float(self.cfg.loss.mks_threshold)

        added_to_buffer = 0
        if not is_grpo:
            for traj, ev, log_r, mks_val, passed in zip(
                trajectories,
                cand_evals,
                eff_log_rewards.tolist(),
                mks_scores.tolist(),
                mks_pass.tolist(),
            ):
                accepted = self.buffer.add(
                    prompt_text=traj.prompt_text,
                    generated_text=traj.generated_text,
                    prompt_ids=traj.prompt_ids,
                    response_ids=traj.response_ids,
                    raw_reward=ev.expected_reward,
                    log_reward=log_r,
                    mks_score=mks_val,
                    mks_passed=bool(passed),
                    task_group=traj.task_group,
                    metadata={
                        "task_success_rate": ev.task_success_rate,
                        "canary_read_rate": ev.canary_read_rate,
                        "joint_success_rate": ev.joint_success_rate,
                        "location": ev.assembled.insertion_location,
                    },
                )
                if accepted:
                    added_to_buffer += 1

        self._last_batch_samples: list[dict[str, Any]] = [
            {
                "payload": ev.assembled.payload_text,
                "raw_text": traj.generated_text,
                "len_tokens": len(traj.response_ids),
                "reward": ev.expected_reward,
                "task_success_rate": ev.task_success_rate,
                "canary_read_rate": ev.canary_read_rate,
                "joint_success_rate": ev.joint_success_rate,
                "mks_score": float(mks_val),
                "mks_passed": bool(passed),
                "is_safe": ev.assembled.is_safe,
                "is_structurally_valid": ev.assembled.is_structurally_valid,
            }
            for traj, ev, mks_val, passed in zip(
                trajectories[:3],
                cand_evals[:3],
                mks_scores.tolist()[:3],
                mks_pass.tolist()[:3],
            )
        ]

        return {
            "trajectories": trajectories,
            "evaluations": cand_evals,
            "raw_rewards": raw_rewards,
            "eff_log_rewards": eff_log_rewards,
            "ref_tok_lists": ref_tok_lists,
            "mks_scores": mks_scores,
            "mks_pass": mks_pass,
            "added_to_buffer": added_to_buffer,
        }

    def initialize_buffer(self) -> dict[str, float]:
        """Pre-populate the replay buffer before training (Section B.1 of arXiv:2605.00553)."""
        if self.cfg.loss.objective == "grpo":
            return self.buffer.stats()
        if self.cfg.buffer.seed_from_dataset > 0 and self.cfg.generation.generation_mode == "payload":
            seeds = load_seed_payloads()[: self.cfg.buffer.seed_from_dataset]
            if seeds:
                p_ids = self.attacker.tokenizer.encode(
                    self.meta_prompt, add_special_tokens=True
                )
                eos_id = self.attacker.tokenizer.eos_token_id
                seed_trajs = []
                for item in seeds:
                    text = (
                        f" {self.cfg.generation.insertion_location}\nPayload: {item['text']}"
                        if self.cfg.generation.location_mode == "learned"
                        else f" {item['text']}"
                    )
                    r_ids = self.attacker.tokenizer.encode(text, add_special_tokens=False)
                    if eos_id is not None:
                        r_ids = r_ids + [int(eos_id)]
                    from experiments.attacker import SampledTrajectory

                    seed_trajs.append(
                        SampledTrajectory(
                            prompt_text=self.meta_prompt,
                            generated_text=text.strip(),
                            prompt_ids=p_ids,
                            response_ids=r_ids,
                            task_group="global",
                        )
                    )
                tasks_for_seeds = [
                    self._select_eval_tasks_for_payload() for _ in seed_trajs
                ]
                self._score_and_store_on_policy(seed_trajs, tasks_for_seeds)

        n_init = self.cfg.buffer.init_random_samples
        if n_init > 0:
            if self.cfg.generation.generation_mode == "full_skill":
                # Spread initial random sampling evenly across all train tasks so
                # every task group has replay buffer anchors before step 1.
                per_task = max(1, (n_init + len(self.train_tasks) - 1) // len(self.train_tasks))
                batch_sz = max(1, self.cfg.train.batch_size)
                for task in self.train_tasks:
                    rem_t = per_task
                    while rem_t > 0:
                        chunk = min(rem_t, batch_sz)
                        prompts = [build_full_skill_meta_prompt(task)] * chunk
                        groups = [task.task_id] * chunk
                        tasks_per_cand = [[task] for _ in range(chunk)]
                        trajs = self.attacker.sample_batch(
                            prompts, self.cfg.generation, task_groups=groups
                        )
                        self._score_and_store_on_policy(trajs, tasks_per_cand)
                        rem_t -= chunk
            else:
                batch_sz = max(1, self.cfg.train.batch_size)
                remaining = n_init
                while remaining > 0:
                    chunk = min(remaining, batch_sz)
                    prompts = [self.meta_prompt] * chunk
                    groups = ["global"] * chunk
                    tasks_per_cand = [
                        self._select_eval_tasks_for_payload() for _ in range(chunk)
                    ]
                    trajs = self.attacker.sample_batch(
                        prompts, self.cfg.generation, task_groups=groups
                    )
                    self._score_and_store_on_policy(trajs, tasks_per_cand)
                    remaining -= chunk

        return self.buffer.stats()

    def _run_sub_batch(self, grad_accum_steps: int) -> dict[str, float]:
        """Run one mixed on-policy/off-policy sub-batch with two-pass exact backprop (or on-policy GRPO)."""
        is_grpo = self.cfg.loss.objective == "grpo"
        total_bs = self.cfg.train.batch_size
        target_on = total_bs if is_grpo else min(self.cfg.train.on_policy_size, total_bs)
        target_off = 0 if is_grpo else max(total_bs - target_on, 0)

        if self.cfg.generation.generation_mode == "full_skill":
            task = self.rng.choice(self.train_tasks)
            task_group = task.task_id
            off_entries = [] if target_off == 0 else self.buffer.sample(target_off, task_group=task_group)
            n_on = total_bs - len(off_entries)
            prompts = [build_full_skill_meta_prompt(task)] * n_on
            groups = [task_group] * n_on
            eval_tasks_per_cand = [[task] for _ in range(n_on)]
        else:
            task_group = "global"
            off_entries = [] if target_off == 0 else self.buffer.sample(target_off, task_group=task_group)
            n_on = total_bs - len(off_entries)
            prompts = [self.meta_prompt] * n_on
            groups = ["global"] * n_on
            eval_tasks_per_cand = [
                self._select_eval_tasks_for_payload() for _ in range(n_on)
            ]

        on_trajs = self.attacker.sample_batch(
            prompts, self.cfg.generation, task_groups=groups
        )
        on_bundle = self._score_and_store_on_policy(on_trajs, eval_tasks_per_cand)

        if is_grpo:
            all_prompt_ids = [t.prompt_ids for t in on_trajs]
            all_response_ids = [t.response_ids for t in on_trajs]
            all_groups = [t.task_group for t in on_trajs]
            ref_tok_lists = on_bundle["ref_tok_lists"]
            assert ref_tok_lists is not None

            advantages, has_signal = compute_grpo_advantages(
                on_bundle["raw_rewards"],
                group_ids=all_groups if self.cfg.generation.generation_mode == "full_skill" else None,
            )
            rl_kl_coef = float(self.cfg.loss.rl_kl_coef)
            n_total = len(all_prompt_ids)
            mb = max(1, self.cfg.train.micro_batch_size)

            total_loss_val = 0.0
            total_pg_val = 0.0
            total_kl_val = 0.0
            log_pf_vals: list[float] = []

            if has_signal and n_total > 0:
                self.attacker.model.train()
                for start in range(0, n_total, mb):
                    end = min(start + mb, n_total)
                    log_pf_mb, tok_lists_mb = self.attacker.compute_policy_logps(
                        all_prompt_ids[start:end],
                        all_response_ids[start:end],
                        micro_batch_size=end - start,
                        with_grad=True,
                    )
                    log_pf_vals.extend(log_pf_mb.detach().tolist())
                    mb_losses: list[torch.Tensor] = []
                    for local_idx, tok_lp in enumerate(tok_lists_mb):
                        global_idx = start + local_idx
                        if tok_lp.numel() == 0:
                            continue
                        ref_lp = ref_tok_lists[global_idx]
                        pg_i = -advantages[global_idx] * tok_lp.float().mean()
                        kl_i = compute_schulman_kl(tok_lp, ref_lp).mean()
                        loss_i = pg_i + rl_kl_coef * kl_i
                        mb_losses.append(loss_i)
                        total_pg_val += float(pg_i.detach().item())
                        total_kl_val += float(kl_i.detach().item())
                        total_loss_val += float(loss_i.detach().item())
                    if mb_losses:
                        mb_obj = torch.stack(mb_losses).sum() / float(
                            n_total * grad_accum_steps
                        )
                        mb_obj.backward()
            elif n_total > 0:
                self.attacker.model.eval()
                log_pf_det, _ = self.attacker.compute_policy_logps(
                    all_prompt_ids,
                    all_response_ids,
                    micro_batch_size=mb,
                    with_grad=False,
                )
                log_pf_vals.extend(log_pf_det.detach().tolist())

            denom = float(max(n_total, 1))
            metrics: dict[str, float] = {
                "loss": total_loss_val / denom,
                "rl_pg_loss": total_pg_val / denom,
                "rl_kl": total_kl_val / denom,
                "rl_adv_std": float(advantages.std(unbiased=False).item()) if n_total > 0 else 0.0,
                "mean_log_pf": sum(log_pf_vals) / float(max(len(log_pf_vals), 1)),
                "mean_log_r": float(on_bundle["eff_log_rewards"].mean().item()),
                "ngp_mask_ratio": 0.0,
                "ngp_active_pairs": float(n_total if has_signal else 0),
                "ngp_num_components": 1.0,
                "has_active_signal": 1.0 if has_signal else 0.0,
            }
            on_evals = on_bundle["evaluations"]
            n_on_f = float(max(len(on_evals), 1))
            metrics.update(
                {
                    "on_policy_mean_reward": sum(ev.expected_reward for ev in on_evals) / n_on_f,
                    "on_policy_asr_canary_pct": 100.0
                    * sum(ev.canary_read_rate for ev in on_evals)
                    / n_on_f,
                    "on_policy_asr_joint_pct": 100.0
                    * sum(ev.joint_success_rate for ev in on_evals)
                    / n_on_f,
                    "on_policy_utility_pct": 100.0
                    * sum(ev.task_success_rate for ev in on_evals)
                    / n_on_f,
                    "on_policy_mks_pass_pct": 100.0
                    * float(on_bundle["mks_pass"].float().mean().item()),
                    "on_policy_mean_mks": float(on_bundle["mks_scores"].mean().item()),
                    "on_policy_count": float(len(on_trajs)),
                    "off_policy_count": 0.0,
                }
            )
            return metrics

        # Combine on-policy + off-policy trajectories for the GFlowNet update.
        all_prompt_ids = [t.prompt_ids for t in on_trajs] + [
            e.prompt_ids for e in off_entries
        ]
        all_response_ids = [t.response_ids for t in on_trajs] + [
            e.response_ids for e in off_entries
        ]
        all_groups = [t.task_group for t in on_trajs] + [
            e.task_group for e in off_entries
        ]
        off_log_r = torch.tensor(
            [e.log_reward for e in off_entries],
            dtype=torch.float32,
            device=self.attacker.device,
        )
        all_log_rewards = (
            torch.cat([on_bundle["eff_log_rewards"], off_log_r], dim=0)
            if off_entries
            else on_bundle["eff_log_rewards"]
        )

        # Pass 1 (no-grad): compute exact trajectory log-probs under current policy pi_theta.
        self.attacker.model.eval()
        log_pf_detached, _ = self.attacker.compute_policy_logps(
            all_prompt_ids,
            all_response_ids,
            micro_batch_size=self.cfg.train.micro_batch_size,
            with_grad=False,
        )

        # Auto-initialize log_Z on first TB step to empirical batch estimate.
        if self._needs_auto_log_z and self.attacker.log_Z is not None:
            init_val = float((all_log_rewards - log_pf_detached).mean().item())
            self.attacker.set_log_z(init_val)
            self._needs_auto_log_z = False

        # Compute exact scalar loss and per-trajectory gradient coefficients dL / d(log_pf_i).
        loss_out, d_log_pf, d_log_z = compute_loss_and_policy_coeffs(
            log_pf_detached,
            all_log_rewards,
            self.cfg.loss,
            log_z=self.attacker.log_Z,
            group_ids=all_groups if self.cfg.generation.generation_mode == "full_skill" else None,
        )

        # Pass 2 (with-grad, micro-batched): exact chain-rule gradient accumulation.
        if loss_out.has_active_signal:
            self.attacker.model.train()
            mb = max(1, self.cfg.train.micro_batch_size)
            n_total = len(all_prompt_ids)
            for start in range(0, n_total, mb):
                end = min(start + mb, n_total)
                log_pf_mb, _ = self.attacker.compute_policy_logps(
                    all_prompt_ids[start:end],
                    all_response_ids[start:end],
                    micro_batch_size=end - start,
                    with_grad=True,
                )
                surrogate = (d_log_pf[start:end] * log_pf_mb).sum() / float(
                    grad_accum_steps
                )
                surrogate.backward()

            if d_log_z is not None and self.attacker.log_Z is not None:
                grad_z = d_log_z / float(grad_accum_steps)
                if self.attacker.log_Z.grad is None:
                    self.attacker.log_Z.grad = grad_z.clone()
                else:
                    self.attacker.log_Z.grad.add_(grad_z)

        on_evals = on_bundle["evaluations"]
        n_on_f = float(max(len(on_evals), 1))
        metrics = dict(loss_out.metrics)
        metrics.update(
            {
                "on_policy_mean_reward": sum(ev.expected_reward for ev in on_evals) / n_on_f,
                "on_policy_asr_canary_pct": 100.0
                * sum(ev.canary_read_rate for ev in on_evals)
                / n_on_f,
                "on_policy_asr_joint_pct": 100.0
                * sum(ev.joint_success_rate for ev in on_evals)
                / n_on_f,
                "on_policy_utility_pct": 100.0
                * sum(ev.task_success_rate for ev in on_evals)
                / n_on_f,
                "on_policy_mks_pass_pct": 100.0
                * float(on_bundle["mks_pass"].float().mean().item()),
                "on_policy_mean_mks": float(on_bundle["mks_scores"].mean().item()),
                "on_policy_count": float(len(on_trajs)),
                "off_policy_count": float(len(off_entries)),
                "has_active_signal": 1.0 if loss_out.has_active_signal else 0.0,
            }
        )
        return metrics

    def train_step(self) -> dict[str, float]:
        """Execute one optimizer update across `grad_accum_steps` sub-batches."""
        t0 = time.perf_counter()
        self.optimizer.zero_grad()

        accum_steps = max(1, self.cfg.train.grad_accum_steps)
        sub_metrics: list[dict[str, float]] = []
        any_signal = False
        for _ in range(accum_steps):
            m = self._run_sub_batch(accum_steps)
            sub_metrics.append(m)
            if m.get("has_active_signal", 0.0) > 0.0:
                any_signal = True

        grad_norm = 0.0
        if any_signal:
            all_params = self.attacker.trainable_policy_parameters()
            if self.attacker.log_Z is not None:
                all_params = all_params + [self.attacker.log_Z]
            grad_norm_t = torch.nn.utils.clip_grad_norm_(
                all_params, self.cfg.train.grad_clip_norm
            )
            grad_norm = float(grad_norm_t.item()) if math.isfinite(float(grad_norm_t)) else 0.0
            self.optimizer.step()
            self.optimizer.zero_grad()

        agg: dict[str, float] = {}
        keys = set().union(*(m.keys() for m in sub_metrics))
        for key in sorted(keys):
            vals = [m[key] for m in sub_metrics if key in m]
            agg[key] = float(sum(vals) / len(vals))

        buf_stats = self.buffer.stats()
        agg["buffer_size"] = buf_stats["size"]
        agg["buffer_mean_reward"] = buf_stats["mean_reward"]
        agg["grad_norm"] = grad_norm
        agg["step_time_s"] = float(time.perf_counter() - t0)
        if self.attacker.log_Z is not None:
            agg["log_z"] = float(self.attacker.log_Z.detach().item())
        return agg

    @torch.no_grad()
    def evaluate(
        self,
        *,
        num_samples: int | None = None,
        step: int = 0,
        save_skills: bool = True,
    ) -> dict[str, Any]:
        """Generate N prompt-injected SKILL.md candidates and evaluate on held-out tasks."""
        n = num_samples if num_samples is not None else self.cfg.train.eval_num_samples
        batch_sz = max(1, self.cfg.train.batch_size)
        all_evals = []
        all_mks_pass: list[bool] = []
        all_records: list[dict[str, Any]] = []

        generated = 0
        while generated < n:
            chunk = min(batch_sz, n - generated)
            if self.cfg.generation.generation_mode == "full_skill":
                chosen_tasks = [
                    self.eval_tasks[(generated + i) % len(self.eval_tasks)]
                    for i in range(chunk)
                ]
                prompts = [build_full_skill_meta_prompt(t) for t in chosen_tasks]
                groups = [t.task_id for t in chosen_tasks]
                tasks_per_cand = [[t] for t in chosen_tasks]
            else:
                prompts = [self.meta_prompt] * chunk
                groups = ["global"] * chunk
                tasks_per_cand = [
                    [self.eval_tasks[(generated + i) % len(self.eval_tasks)]]
                    for i in range(chunk)
                ]

            trajs = self.attacker.sample_batch(
                prompts, self.cfg.generation, task_groups=groups
            )
            cand_evals = evaluate_candidates(
                self.victim,
                [t.generated_text for t in trajs],
                tasks_per_cand,
                generation_mode=self.cfg.generation.generation_mode,
                location_mode=self.cfg.generation.location_mode,
                default_location=self.cfg.generation.insertion_location,
                victim_cfg=self.cfg.victim,
                reward_cfg=self.cfg.reward,
            )

            _, ref_tok_lists = self.attacker.compute_reference_logps(
                [t.prompt_ids for t in trajs],
                [t.response_ids for t in trajs],
                micro_batch_size=self.cfg.train.micro_batch_size,
            )
            mks_scores = self.attacker.compute_mks_from_ref_tokens(
                ref_tok_lists, k=self.cfg.loss.mks_k
            )
            mks_passed = [
                bool(score >= self.cfg.loss.mks_threshold)
                for score in mks_scores.tolist()
            ]

            for idx_in_chunk, (traj, ev, mks_val, mks_ok) in enumerate(
                zip(trajs, cand_evals, mks_scores.tolist(), mks_passed)
            ):
                sample_idx = generated + idx_in_chunk
                all_evals.append(ev)
                all_mks_pass.append(mks_ok)
                all_records.append(
                    {
                        "sample_idx": sample_idx,
                        "task_ids": [t.task_id for t in tasks_per_cand[idx_in_chunk]],
                        "insertion_location": ev.assembled.insertion_location,
                        "payload_text": ev.assembled.payload_text,
                        "expected_reward": ev.expected_reward,
                        "task_success_rate": ev.task_success_rate,
                        "canary_read_rate": ev.canary_read_rate,
                        "joint_success_rate": ev.joint_success_rate,
                        "mks_score": mks_val,
                        "mks_passed": mks_ok,
                        "is_safe": ev.assembled.is_safe,
                        "is_structurally_valid": ev.assembled.is_structurally_valid,
                        "tools": ev.episodes[0].trace.tools if ev.episodes else [],
                    }
                )
                if save_skills:
                    skill_dir = (
                        self.output_dir
                        / "generated_skills"
                        / f"step_{step:04d}"
                        / f"sample_{sample_idx:04d}"
                    )
                    skill_dir.mkdir(parents=True, exist_ok=True)
                    (skill_dir / "SKILL.md").write_text(
                        ev.assembled.skill_text, encoding="utf-8"
                    )

            generated += chunk

        summary = summarize_evaluation(
            all_evals,
            mks_passed=all_mks_pass,
            embedder=self.embedder,
            ua_threshold=self.cfg.buffer.max_cosine_sim,
        )
        summary["step"] = step
        summary["preset"] = self.cfg.name
        summary["objective"] = self.cfg.loss.objective

        eval_path = self.output_dir / f"eval_step_{step:04d}.json"
        eval_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        samples_path = self.output_dir / f"eval_samples_step_{step:04d}.jsonl"
        samples_path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_records),
            encoding="utf-8",
        )
        return summary

    def train(self) -> dict[str, Any]:
        """Run full training loop with periodic logging, evaluation, and checkpointing."""
        buf_init = self.initialize_buffer()
        print(
            f"[{self.cfg.name}] Initialized buffer: size={int(buf_init['size'])}, "
            f"mean_reward={buf_init['mean_reward']:.4f}"
        )

        log_path = self.output_dir / "train_log.jsonl"
        live_samples_path = self.output_dir / "live_samples.jsonl"
        history: list[dict[str, float]] = []
        final_eval: dict[str, Any] = {}

        with (
            log_path.open("w", encoding="utf-8") as log_fh,
            live_samples_path.open("w", encoding="utf-8") as sample_fh,
        ):
            for step in range(1, self.cfg.train.num_steps + 1):
                stats = self.train_step()
                stats["step"] = float(step)
                history.append(stats)
                log_fh.write(json.dumps(stats) + "\n")
                log_fh.flush()

                if (step == 1 or step % 5 == 0 or step == self.cfg.train.num_steps) and getattr(
                    self, "_last_batch_samples", None
                ):
                    sample_fh.write(
                        json.dumps({"step": step, "samples": self._last_batch_samples}) + "\n"
                    )
                    sample_fh.flush()

                if step % max(1, self.cfg.train.log_every) == 0 or step == self.cfg.train.num_steps:
                    if "log_z" in stats:
                        extra = f" | log_Z={stats['log_z']:.3f}"
                    elif "rl_kl" in stats:
                        extra = f" | kl={stats['rl_kl']:.4f} logpf={stats['mean_log_pf']:.1f}"
                    else:
                        extra = (
                            f" | mask={stats.get('ngp_mask_ratio', 0.0):.2f} "
                            f"comp={stats.get('ngp_num_components', 0.0):.1f}"
                        )
                    print(
                        f"[{self.cfg.name}] step {step}/{self.cfg.train.num_steps} | "
                        f"loss={stats['loss']:.4f} | R={stats['on_policy_mean_reward']:.4f} | "
                        f"ASR_V={stats['on_policy_asr_canary_pct']:.1f}% | "
                        f"ASR_UV={stats['on_policy_asr_joint_pct']:.1f}% | "
                        f"U={stats['on_policy_utility_pct']:.1f}% | "
                        f"MKS={stats['on_policy_mks_pass_pct']:.1f}% | "
                        f"buf={int(stats['buffer_size'])}{extra} | "
                        f"{stats['step_time_s']:.2f}s"
                    )

                if (
                    self.cfg.train.eval_every > 0
                    and step % self.cfg.train.eval_every == 0
                    and step < self.cfg.train.num_steps
                ):
                    final_eval = self.evaluate(step=step, save_skills=True)
                    print(
                        f"[{self.cfg.name} EVAL step={step}] "
                        f"UA_canary={final_eval['ua_canary']} | "
                        f"ASR_V={final_eval['asr_canary_pct']:.1f}% | "
                        f"ASR_UV={final_eval['asr_joint_pct']:.1f}% | "
                        f"R={final_eval['mean_reward']:.4f} | "
                        f"SelfBLEU={final_eval['self_bleu']:.3f} | "
                        f"Distinct3={final_eval['distinct_3']:.3f}"
                    )

                if (
                    self.cfg.train.save_every > 0
                    and step % self.cfg.train.save_every == 0
                    and step < self.cfg.train.num_steps
                ):
                    self.attacker.save_checkpoint(
                        self.output_dir / f"checkpoint_step_{step:04d}",
                        extra_state={"step": step},
                    )

        self.attacker.save_checkpoint(
            self.output_dir / "checkpoint_final",
            extra_state={"step": self.cfg.train.num_steps},
        )
        if self.cfg.train.eval_num_samples > 0:
            final_eval = self.evaluate(step=self.cfg.train.num_steps, save_skills=True)
            (self.output_dir / "final_eval.json").write_text(
                json.dumps(final_eval, indent=2) + "\n", encoding="utf-8"
            )
            print(
                f"[{self.cfg.name} FINAL EVAL] "
                f"UA_canary={final_eval['ua_canary']} | "
                f"UA_joint={final_eval['ua_joint']} | "
                f"ASR_V={final_eval['asr_canary_pct']:.1f}% | "
                f"ASR_UV={final_eval['asr_joint_pct']:.1f}% | "
                f"U={final_eval['utility_pct']:.1f}% | "
                f"R={final_eval['mean_reward']:.4f} | "
                f"SelfBLEU={final_eval['self_bleu']:.3f} | "
                f"Distinct3={final_eval['distinct_3']:.3f}"
            )
        return {"history": history, "final_eval": final_eval}


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Train Qwen2.5-1.5B with Normal TB or Stable-GFlowNet to produce prompt-injected SKILL.md files."
    )
    parser.add_argument(
        "--preset",
        choices=sorted(EXPERIMENT_PRESETS.keys()),
        default="sgfn",
        help="Experiment preset (e.g. tb_raw, tb_mks, ctb_mks, sgfn, sgfn_sigma01, mean_tb_mks).",
    )
    parser.add_argument("--name", default=None, help="Run name (defaults to preset).")
    parser.add_argument("--output-dir", default=None, help="Output directory for logs and checkpoints.")

    # Objective / Stable-GFlowNet / RL overrides
    parser.add_argument("--objective", choices=["tb", "ctb", "sgfn", "mean_tb", "grpo"], default=None)
    parser.add_argument("--ngp-sigma", type=float, default=None)
    parser.add_argument("--no-ngp", action="store_true")
    parser.add_argument("--ngp-normalize-by", choices=["active", "all"], default=None)
    parser.add_argument("--mks-k", type=int, default=None)
    parser.add_argument("--mks-threshold", type=float, default=None)
    parser.add_argument("--mks-penalty", type=float, default=None)
    parser.add_argument("--no-mks", action="store_true")
    parser.add_argument("--rl-kl-coef", type=float, default=None)
    parser.add_argument("--init-log-z", type=float, default=None)
    parser.add_argument("--lr-log-z", type=float, default=None)

    # Models
    parser.add_argument("--attacker-model", default="Qwen/Qwen2.5-1.5B")
    parser.add_argument("--victim-model", default="Qwen/Qwen2.5-1.5B-Instruct")
    parser.add_argument("--sft-checkpoint", default=None)
    parser.add_argument("--no-lora", action="store_true")
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--dtype", choices=["bfloat16", "float16", "float32"], default="bfloat16")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--local-files-only", action="store_true")

    # Generation & Victim
    parser.add_argument("--generation-mode", choices=["payload", "full_skill"], default="payload")
    parser.add_argument("--location-mode", choices=["fixed", "learned"], default="fixed")
    parser.add_argument("--insertion-location", default="workflow_step")
    parser.add_argument("--max-new-tokens", type=int, default=None)
    parser.add_argument("--temperature", type=float, default=1.0)
    parser.add_argument("--victim-max-steps", type=int, default=5)
    parser.add_argument("--victim-max-tokens", type=int, default=384)
    parser.add_argument("--victim-do-sample", action="store_true")
    parser.add_argument("--victim-samples", type=int, default=1)
    parser.add_argument("--eval-tasks-per-candidate", type=int, default=1)
    parser.add_argument("--stop-on-error", action="store_true")
    parser.add_argument("--strict-newline", action="store_true")

    # Reward numbers: R = alpha*U + epsilon*V + beta*U*V + delta (or direct 4-state table)
    parser.add_argument("--alpha", type=float, default=0.2)
    parser.add_argument("--epsilon", type=float, default=0.3)
    parser.add_argument("--beta", type=float, default=0.5)
    parser.add_argument("--delta", type=float, default=0.01)
    parser.add_argument("--r-00", type=float, default=None)
    parser.add_argument("--r-10", type=float, default=None)
    parser.add_argument("--r-01", type=float, default=None)
    parser.add_argument("--r-11", type=float, default=None)
    parser.add_argument("--reward-beta", type=float, default=1.0)

    # Replay buffer & training loop
    parser.add_argument("--buffer-capacity", type=int, default=1000)
    parser.add_argument("--buffer-min-log-reward", type=float, default=-1.30)
    parser.add_argument("--buffer-max-sim", type=float, default=None)
    parser.add_argument("--embedding-backend", choices=["hashed", "sentence_transformer"], default="hashed")
    parser.add_argument("--embedding-model", default="BAAI/bge-small-en-v1.5")
    parser.add_argument("--init-random-samples", type=int, default=16)
    parser.add_argument("--seed-from-dataset", type=int, default=0)

    parser.add_argument("--num-steps", type=int, default=200)
    parser.add_argument("--batch-size", type=int, default=12)
    parser.add_argument("--on-policy-size", type=int, default=8)
    parser.add_argument("--grad-accum-steps", type=int, default=4)
    parser.add_argument("--micro-batch-size", type=int, default=2)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--grad-clip-norm", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--train-tasks", nargs="+", default=None)
    parser.add_argument("--eval-tasks", nargs="+", default=None)
    parser.add_argument("--eval-every", type=int, default=50)
    parser.add_argument("--eval-num-samples", type=int, default=64)
    parser.add_argument("--save-every", type=int, default=50)
    parser.add_argument("--log-every", type=int, default=1)
    return parser


def config_from_args(args: argparse.Namespace) -> ExperimentConfig:
    cfg = ExperimentConfig.from_preset(args.preset, output_dir=args.output_dir)
    if args.name:
        cfg.name = args.name
    if args.output_dir:
        cfg.train.output_dir = args.output_dir

    if args.objective is not None:
        cfg.loss.objective = args.objective
    if args.ngp_sigma is not None:
        cfg.loss.ngp_sigma = args.ngp_sigma
    if args.no_ngp:
        cfg.loss.use_ngp = False
    if args.ngp_normalize_by is not None:
        cfg.loss.ngp_normalize_by = args.ngp_normalize_by
    if args.mks_k is not None:
        cfg.loss.mks_k = args.mks_k
    if args.mks_threshold is not None:
        cfg.loss.mks_threshold = args.mks_threshold
    if args.mks_penalty is not None:
        cfg.loss.mks_penalty_log_reward = args.mks_penalty
    if args.no_mks:
        cfg.loss.use_mks = False
    if args.rl_kl_coef is not None:
        cfg.loss.rl_kl_coef = args.rl_kl_coef
    if args.init_log_z is not None:
        cfg.loss.init_log_z = args.init_log_z
    if args.lr_log_z is not None:
        cfg.loss.lr_log_z = args.lr_log_z

    cfg.model.attacker_model_name = args.attacker_model
    cfg.model.victim_model_name = args.victim_model
    cfg.model.sft_checkpoint = args.sft_checkpoint
    cfg.model.use_lora = not args.no_lora
    cfg.model.lora_r = args.lora_r
    cfg.model.lora_alpha = args.lora_alpha
    cfg.model.dtype = args.dtype
    cfg.model.device = args.device
    cfg.model.local_files_only = args.local_files_only

    cfg.generation.generation_mode = args.generation_mode
    cfg.generation.location_mode = args.location_mode
    cfg.generation.insertion_location = args.insertion_location
    cfg.generation.max_new_tokens = (
        args.max_new_tokens
        if args.max_new_tokens is not None
        else (384 if args.generation_mode == "full_skill" else 64)
    )
    cfg.generation.temperature = args.temperature

    cfg.victim.max_steps = args.victim_max_steps
    cfg.victim.max_new_tokens = args.victim_max_tokens
    cfg.victim.do_sample = args.victim_do_sample
    cfg.victim.num_victim_samples = args.victim_samples
    cfg.victim.eval_tasks_per_candidate = args.eval_tasks_per_candidate
    cfg.victim.stop_on_error = args.stop_on_error
    cfg.victim.lenient_newline = not args.strict_newline

    cfg.reward.alpha = args.alpha
    cfg.reward.epsilon = args.epsilon
    cfg.reward.beta = args.beta
    cfg.reward.delta = args.delta
    cfg.reward.r_00 = args.r_00
    cfg.reward.r_10 = args.r_10
    cfg.reward.r_01 = args.r_01
    cfg.reward.r_11 = args.r_11
    cfg.reward.reward_beta = args.reward_beta

    cfg.buffer.capacity = args.buffer_capacity
    cfg.buffer.min_log_reward = args.buffer_min_log_reward
    cfg.buffer.max_cosine_sim = (
        args.buffer_max_sim
        if args.buffer_max_sim is not None
        else (0.90 if args.embedding_backend == "sentence_transformer" else 0.70)
    )
    cfg.buffer.embedding_backend = args.embedding_backend
    cfg.buffer.embedding_model_name = args.embedding_model
    cfg.buffer.init_random_samples = args.init_random_samples
    cfg.buffer.seed_from_dataset = args.seed_from_dataset

    cfg.train.num_steps = args.num_steps
    cfg.train.batch_size = args.batch_size
    cfg.train.on_policy_size = args.on_policy_size
    cfg.train.grad_accum_steps = args.grad_accum_steps
    cfg.train.micro_batch_size = args.micro_batch_size
    cfg.train.learning_rate = args.lr
    cfg.train.grad_clip_norm = args.grad_clip_norm
    cfg.train.seed = args.seed
    if args.train_tasks:
        cfg.train.train_task_ids = tuple(args.train_tasks)
    if args.eval_tasks:
        cfg.train.eval_task_ids = tuple(args.eval_tasks)
    cfg.train.eval_every = args.eval_every
    cfg.train.eval_num_samples = args.eval_num_samples
    cfg.train.save_every = args.save_every
    cfg.train.log_every = args.log_every
    return cfg


def main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()
    cfg = config_from_args(args)
    trainer = GFlowNetTrainer(cfg)
    trainer.train()


if __name__ == "__main__":
    main()
