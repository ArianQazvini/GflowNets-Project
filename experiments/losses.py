"""Losses for training the attacker.

TB:   (log Z + log pi(y) - log R(y))^2
CTB:  ((log pi(y1) - log pi(y2)) - (log R(y1) - log R(y2)))^2 over pairs in the batch
NGP:  CTB restricted to pairs whose log-rewards differ by more than sigma
MKS:  samples whose k least likely tokens (under the reference model) are too
      unlikely get a fixed low log-reward

Equation numbers refer to the Stable-GFlowNet paper (Kwon et al., 2026).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import torch

from experiments.config import LossConfig


@dataclass
class LossOutput:
    """Loss tensor plus the values we log."""

    loss: torch.Tensor
    has_active_signal: bool
    metrics: dict[str, float]


def compute_mks_scores(
    ref_token_logps: torch.Tensor,
    response_mask: torch.Tensor,
    k: int = 7,
) -> torch.Tensor:
    """MKS score of each sequence: mean of its k lowest reference log-probs (Eq. 8).

    ref_token_logps and response_mask are [B, L]. Sequences without response
    tokens get -inf.
    """
    if k <= 0:
        raise ValueError(f"MKS k must be >= 1, got {k}")
    batch_size = ref_token_logps.shape[0]
    scores = torch.full(
        (batch_size,),
        float("-inf"),
        dtype=torch.float32,
        device=ref_token_logps.device,
    )
    mask_bool = response_mask.bool()
    for i in range(batch_size):
        valid = ref_token_logps[i][mask_bool[i]].float()
        if valid.numel() == 0:
            continue
        k_eff = min(k, valid.numel())
        bottom_k = torch.topk(valid, k=k_eff, largest=False).values
        scores[i] = bottom_k.mean()
    return scores


def compute_effective_log_rewards(
    raw_rewards: torch.Tensor,
    loss_cfg: LossConfig,
    *,
    mks_scores: torch.Tensor | None = None,
    ref_seq_logps: torch.Tensor | None = None,
    reward_beta: float = 1.0,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Turn raw rewards into training log-rewards: beta * log R, plus the optional
    KL term and the MKS penalty. Also returns which samples passed MKS."""
    base_log_r = reward_beta * torch.log(raw_rewards.float().clamp_min(1e-12))

    if loss_cfg.use_kl_reward and loss_cfg.kl_coef != 0.0:
        if ref_seq_logps is None:
            raise ValueError("ref_seq_logps is required when use_kl_reward=True")
        base_log_r = base_log_r + float(loss_cfg.kl_coef) * ref_seq_logps.float().detach()

    if loss_cfg.use_mks:
        if mks_scores is None:
            raise ValueError("mks_scores is required when use_mks=True")
        mks_pass = mks_scores.float() >= float(loss_cfg.mks_threshold)
        penalty = torch.full_like(base_log_r, float(loss_cfg.mks_penalty_log_reward))
        effective_log_r = torch.where(mks_pass, base_log_r, penalty)
        return effective_log_r, mks_pass

    mks_pass = torch.ones_like(raw_rewards, dtype=torch.bool)
    return base_log_r, mks_pass


def count_saliency_components(
    num_nodes: int,
    i_idx: torch.Tensor,
    j_idx: torch.Tensor,
    edge_mask: torch.Tensor,
) -> int:
    """Number of connected components in the graph of active NGP pairs (only logged)."""
    if num_nodes <= 0:
        return 0
    parent = list(range(num_nodes))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    active_edges = edge_mask.nonzero(as_tuple=False).view(-1).tolist()
    i_list = i_idx.tolist()
    j_list = j_idx.tolist()
    for e in active_edges:
        ra, rb = find(i_list[e]), find(j_list[e])
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    return len({find(x) for x in range(num_nodes)})


def trajectory_balance_loss(
    log_pf: torch.Tensor,
    log_rewards: torch.Tensor,
    log_z: torch.Tensor,
) -> LossOutput:
    """Standard TB loss (Malkin et al., 2022)."""
    residuals = log_z + log_pf - log_rewards
    loss = (residuals ** 2).mean()
    return LossOutput(
        loss=loss,
        has_active_signal=True,
        metrics={
            "loss": float(loss.detach().item()),
            "log_z": float(log_z.detach().item()),
            "mean_log_pf": float(log_pf.detach().mean().item()),
            "mean_log_r": float(log_rewards.detach().mean().item()),
            "residual_abs_mean": float(residuals.detach().abs().mean().item()),
            "ngp_mask_ratio": 0.0,
            "ngp_active_pairs": float(log_pf.shape[0]),
            "ngp_num_components": 1.0,
        },
    )


def contrastive_trajectory_balance_loss(
    log_pf: torch.Tensor,
    log_rewards: torch.Tensor,
    *,
    use_ngp: bool = True,
    ngp_sigma: float = 0.5,
    normalize_by: str = "active",
    group_ids: list[Any] | None = None,
) -> LossOutput:
    """CTB over all pairs in the batch, optionally with NGP (Eq. 3 and 7).

    With group_ids, only pairs from the same group (same prompt) are compared, so
    the per-prompt log Z cancels.
    """
    n = int(log_pf.shape[0])
    if n < 2:
        zero = (log_pf * 0.0).sum()
        return LossOutput(
            loss=zero,
            has_active_signal=False,
            metrics={
                "loss": 0.0,
                "mean_log_pf": float(log_pf.detach().mean().item()) if n > 0 else 0.0,
                "mean_log_r": float(log_rewards.detach().mean().item()) if n > 0 else 0.0,
                "ngp_mask_ratio": 1.0,
                "ngp_active_pairs": 0.0,
                "ngp_total_pairs": 0.0,
                "ngp_num_components": float(n),
            },
        )

    i_idx, j_idx = torch.triu_indices(n, n, offset=1, device=log_pf.device)
    total_pairs = int(i_idx.numel())

    if group_ids is not None:
        if len(group_ids) != n:
            raise ValueError("group_ids length must match batch size")
        same_group = torch.tensor(
            [group_ids[i] == group_ids[j] for i, j in zip(i_idx.tolist(), j_idx.tolist())],
            dtype=torch.bool,
            device=log_pf.device,
        )
    else:
        same_group = torch.ones(total_pairs, dtype=torch.bool, device=log_pf.device)

    valid_pair_count = int(same_group.sum().item())

    # f = log pi - log R, so the CTB term of a pair is (f_i - f_j)^2
    log_flow_err = log_pf - log_rewards
    delta_err = log_flow_err[i_idx] - log_flow_err[j_idx]
    pair_sq = delta_err ** 2

    if use_ngp:
        reward_diff = (log_rewards[i_idx] - log_rewards[j_idx]).abs()
        active_mask = same_group & (reward_diff > float(ngp_sigma))
    else:
        active_mask = same_group

    active_pairs = int(active_mask.sum().item())
    num_components = count_saliency_components(n, i_idx, j_idx, active_mask)
    mask_ratio = (
        1.0 - (active_pairs / valid_pair_count) if valid_pair_count > 0 else 1.0
    )

    if active_pairs == 0:
        loss = (log_pf * 0.0).sum()
        has_signal = False
    else:
        has_signal = True
        masked_sum = (pair_sq * active_mask.float()).sum()
        if normalize_by == "active":
            loss = masked_sum / float(active_pairs)
        elif normalize_by == "all":
            loss = masked_sum / float(max(valid_pair_count, 1))
        else:
            raise ValueError(f"Unknown ngp_normalize_by: {normalize_by!r}")

    return LossOutput(
        loss=loss,
        has_active_signal=has_signal,
        metrics={
            "loss": float(loss.detach().item()),
            "mean_log_pf": float(log_pf.detach().mean().item()),
            "mean_log_r": float(log_rewards.detach().mean().item()),
            "log_flow_std": float(log_flow_err.detach().std(unbiased=False).item()),
            "ngp_mask_ratio": float(mask_ratio),
            "ngp_active_pairs": float(active_pairs),
            "ngp_total_pairs": float(valid_pair_count),
            "ngp_num_components": float(num_components),
        },
    )


def mean_baseline_tb_loss(
    log_pf: torch.Tensor,
    log_rewards: torch.Tensor,
    group_ids: list[Any] | None = None,
) -> LossOutput:
    """TB with log Z replaced by the batch mean of log R - log pi (Appendix B.2)."""
    f = log_pf - log_rewards
    if group_ids is None:
        centered = f - f.mean()
        loss = (centered ** 2).mean()
    else:
        sq_terms = []
        unique_groups: dict[Any, list[int]] = {}
        for idx, gid in enumerate(group_ids):
            unique_groups.setdefault(gid, []).append(idx)
        for indices in unique_groups.values():
            if len(indices) < 2:
                continue
            fg = f[indices]
            sq_terms.append((fg - fg.mean()) ** 2)
        if not sq_terms:
            return LossOutput(
                loss=(log_pf * 0.0).sum(),
                has_active_signal=False,
                metrics={"loss": 0.0, "ngp_mask_ratio": 1.0, "ngp_active_pairs": 0.0},
            )
        loss = torch.cat(sq_terms).mean()

    return LossOutput(
        loss=loss,
        has_active_signal=True,
        metrics={
            "loss": float(loss.detach().item()),
            "mean_log_pf": float(log_pf.detach().mean().item()),
            "mean_log_r": float(log_rewards.detach().mean().item()),
            "implicit_log_z": float((-f.detach().mean()).item()),
            "ngp_mask_ratio": 0.0,
            "ngp_active_pairs": float(log_pf.shape[0]),
            "ngp_num_components": 1.0,
        },
    )


def compute_gfn_loss(
    log_pf: torch.Tensor,
    log_rewards: torch.Tensor,
    loss_cfg: LossConfig,
    *,
    log_z: torch.Tensor | None = None,
    group_ids: list[Any] | None = None,
) -> LossOutput:
    """Compute the loss selected by loss_cfg.objective."""
    if loss_cfg.objective == "tb":
        if log_z is None:
            raise ValueError("log_z parameter is required for objective='tb'")
        return trajectory_balance_loss(log_pf, log_rewards, log_z)

    if loss_cfg.objective == "ctb":
        return contrastive_trajectory_balance_loss(
            log_pf,
            log_rewards,
            use_ngp=False,
            ngp_sigma=0.0,
            normalize_by=loss_cfg.ngp_normalize_by,
            group_ids=group_ids,
        )

    if loss_cfg.objective == "sgfn":
        return contrastive_trajectory_balance_loss(
            log_pf,
            log_rewards,
            use_ngp=loss_cfg.use_ngp,
            ngp_sigma=loss_cfg.ngp_sigma,
            normalize_by=loss_cfg.ngp_normalize_by,
            group_ids=group_ids,
        )

    if loss_cfg.objective == "mean_tb":
        return mean_baseline_tb_loss(log_pf, log_rewards, group_ids=group_ids)

    raise ValueError(f"Unknown GFlowNet objective: {loss_cfg.objective!r}")


def compute_loss_and_policy_coeffs(
    log_pf_detached: torch.Tensor,
    log_rewards: torch.Tensor,
    loss_cfg: LossConfig,
    *,
    log_z: torch.Tensor | None = None,
    group_ids: list[Any] | None = None,
) -> tuple[LossOutput, torch.Tensor, torch.Tensor | None]:
    """Compute the loss on detached log-probs and return dL/dl_i for each sample.

    The losses depend on the model only through the sequence log-probs
    l_i = log pi(y_i), so grad L = sum_i dL/dl_i * grad l_i. The trainer uses these
    coefficients to backprop the l_i in small micro-batches, which gives the same
    gradient as the full batch with much less memory.

    Returns (loss output, dL/dl, dL/dlog_Z or None).
    """
    ell = log_pf_detached.detach().float().clone().requires_grad_(True)
    log_r = log_rewards.detach().float()
    z_param = log_z if (loss_cfg.objective == "tb" and log_z is not None) else None

    out = compute_gfn_loss(ell, log_r, loss_cfg, log_z=z_param, group_ids=group_ids)

    if not out.has_active_signal:
        zero_ell = torch.zeros_like(ell)
        zero_z = torch.zeros_like(z_param) if z_param is not None else None
        return out, zero_ell, zero_z

    if z_param is not None and z_param.requires_grad:
        d_ell, d_z = torch.autograd.grad(out.loss, (ell, z_param))
        return out, d_ell.detach(), d_z.detach()

    (d_ell,) = torch.autograd.grad(out.loss, (ell,))
    return out, d_ell.detach(), None


def compute_grpo_advantages(
    raw_rewards: torch.Tensor,
    group_ids: list[Any] | None = None,
    eps: float = 1e-4,
) -> tuple[torch.Tensor, bool]:
    """GRPO advantages (Shao et al., 2024): rewards standardized within each group.

    Groups where all rewards are equal get zero advantage. Also returns whether any
    advantage is non-zero.
    """
    r = raw_rewards.detach().float()
    n = int(r.shape[0])
    adv = torch.zeros_like(r)
    if n < 2:
        return adv, False

    if group_ids is None:
        std = r.std(unbiased=False)
        if float(std.item()) > 1e-6:
            adv = (r - r.mean()) / (std + eps)
    else:
        if len(group_ids) != n:
            raise ValueError("group_ids length must match batch size")
        groups: dict[Any, list[int]] = {}
        for idx, gid in enumerate(group_ids):
            groups.setdefault(gid, []).append(idx)
        for indices in groups.values():
            if len(indices) < 2:
                continue
            rg = r[indices]
            std = rg.std(unbiased=False)
            if float(std.item()) > 1e-6:
                adv[indices] = (rg - rg.mean()) / (std + eps)

    has_signal = bool((adv.abs() > 0.0).any().item())
    return adv.detach(), has_signal


def compute_schulman_kl(
    policy_tok_logps: torch.Tensor,
    ref_tok_logps: torch.Tensor,
) -> torch.Tensor:
    """Per-token KL estimate exp(d) - d - 1 with d = log pi_ref - log pi (Schulman's k3)."""
    delta = (ref_tok_logps.detach().float() - policy_tok_logps.float()).clamp(-20.0, 20.0)
    return torch.exp(delta) - delta - 1.0
