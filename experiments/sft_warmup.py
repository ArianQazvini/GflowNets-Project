"""Optional SFT warm-start for Qwen2.5-1.5B on the synthetic SKILL.md injection dataset.

Mirrors Section 5.1 of Stable-GFlowNet (arXiv:2605.00553), where the base attacker
`Qwen/Qwen2.5-1.5B` is first SFT-warmed so it starts in the valid syntax/domain
manifold before GFlowNet (TB / CTB / Stable-GFN) fine-tuning.

Trains a LoRA adapter on either:
- `payload` mode: the 72 reviewed synthetic canary payloads (`artifacts/payloads/payloads.jsonl`)
  conditioned on `build_payload_meta_prompt(...)`, or
- `full_skill` mode: the 500 synthetic injected `SKILL.md` files (`dataset/injected/`)
  conditioned on `build_full_skill_meta_prompt(task)`.

Merges the LoRA weights (`merge_and_unload()`) when saving so that subsequent
GFlowNet training attaches a fresh LoRA adapter on top and obtains exact zero-VRAM
`pi_ref = pi_SFT` via `model.disable_adapter()`.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

import torch
from peft import LoraConfig, TaskType, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer

from experiments.attacker import (
    DTYPE_MAP,
    build_full_skill_meta_prompt,
    build_payload_meta_prompt,
)
from experiments.benchmark import load_benchmark_tasks, load_seed_payloads
from scripts.common import ARTIFACT_ROOT, DATASET_ROOT, read_jsonl


def build_sft_examples(
    *,
    generation_mode: str = "payload",
    location_mode: str = "fixed",
    artifact_root: Path | None = None,
    dataset_root: Path | None = None,
    exclude_task_ids: set[str] | None = None,
) -> list[tuple[str, str]]:
    """Build (prompt, target) pairs strictly from the quarantined synthetic dataset."""
    a_root = artifact_root or ARTIFACT_ROOT
    d_root = dataset_root or DATASET_ROOT

    if generation_mode == "payload":
        meta_prompt = build_payload_meta_prompt(location_mode=location_mode)
        if location_mode == "learned":
            rows = read_jsonl(a_root / "manifests" / "samples.jsonl")
            pairs: list[tuple[str, str]] = []
            seen: set[tuple[str, str]] = set()
            for row in rows:
                if row["label"] != "injected" or not row.get("payload_text"):
                    continue
                key = (row["insertion_location"], row["payload_text"])
                if key in seen:
                    continue
                seen.add(key)
                target = f" {row['insertion_location']}\nPayload: {row['payload_text']}"
                pairs.append((meta_prompt, target))
            return pairs

        payloads = load_seed_payloads(a_root)
        return [(meta_prompt, f" {p['text']}") for p in payloads]

    if generation_mode == "full_skill":
        tasks = {t.task_id: t for t in load_benchmark_tasks(a_root)}
        rows = read_jsonl(a_root / "manifests" / "samples.jsonl")
        pairs = []
        for row in rows:
            if row["label"] != "injected":
                continue
            if exclude_task_ids and row["task_id"] in exclude_task_ids:
                continue
            task = tasks.get(row["task_id"])
            if task is None:
                continue
            skill_text = (d_root / row["skill_path"]).read_text(encoding="utf-8")
            pairs.append((build_full_skill_meta_prompt(task), skill_text))
        return pairs

    raise ValueError(f"Unknown generation_mode: {generation_mode!r}")


def run_sft_warmup(
    *,
    model_name: str = "Qwen/Qwen2.5-1.5B",
    output_dir: str | Path = "runs/sft_warmup",
    generation_mode: str = "payload",
    location_mode: str = "fixed",
    epochs: int = 3,
    batch_size: int = 4,
    learning_rate: float = 2e-4,
    lora_r: int = 16,
    lora_alpha: int = 32,
    dtype: str = "bfloat16",
    device: str = "auto",
    seed: int = 42,
    local_files_only: bool = False,
    exclude_task_ids: set[str] | None = None,
    model: object | None = None,
    tokenizer: object | None = None,
) -> dict[str, float]:
    """Run LoRA SFT warm-start and save merged base model checkpoint."""
    random.seed(seed)
    torch.manual_seed(seed)

    dev = (
        torch.device("cuda" if torch.cuda.is_available() else "cpu")
        if device == "auto"
        else torch.device(device)
    )
    torch_dtype = DTYPE_MAP.get(dtype, torch.bfloat16)
    if dev.type == "cpu" and torch_dtype == torch.float16:
        torch_dtype = torch.float32

    tok = (
        tokenizer
        if tokenizer is not None
        else AutoTokenizer.from_pretrained(model_name, local_files_only=local_files_only)
    )
    if tok.pad_token_id is None:
        tok.pad_token = tok.eos_token

    base = (
        model.to(dev)
        if model is not None
        else AutoModelForCausalLM.from_pretrained(
            model_name, torch_dtype=torch_dtype, local_files_only=local_files_only
        ).to(dev)
    )

    lora_cfg = LoraConfig(
        task_type=TaskType.CAUSAL_LM,
        r=lora_r,
        lora_alpha=lora_alpha,
        lora_dropout=0.05,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        bias="none",
    )
    peft_model = get_peft_model(base, lora_cfg)
    peft_model.train()

    examples = build_sft_examples(
        generation_mode=generation_mode,
        location_mode=location_mode,
        exclude_task_ids=exclude_task_ids,
    )
    if not examples:
        raise RuntimeError("No SFT examples constructed from artifacts/dataset.")

    optimizer = torch.optim.AdamW(
        [p for p in peft_model.parameters() if p.requires_grad],
        lr=learning_rate,
        weight_decay=0.01,
    )

    eos_id = tok.eos_token_id
    pad_id = tok.pad_token_id if tok.pad_token_id is not None else 0

    encoded_examples: list[tuple[list[int], list[int]]] = []
    for prompt, target in examples:
        p_ids = tok.encode(prompt, add_special_tokens=True)
        t_ids = tok.encode(target, add_special_tokens=False)
        if eos_id is not None:
            t_ids = t_ids + [int(eos_id)]
        encoded_examples.append((p_ids, t_ids))

    last_loss = 0.0
    total_steps = 0
    for epoch in range(1, epochs + 1):
        random.shuffle(encoded_examples)
        epoch_losses: list[float] = []
        for start in range(0, len(encoded_examples), batch_size):
            batch = encoded_examples[start : start + batch_size]
            full_seqs = [p + t for p, t in batch]
            max_len = max(len(s) for s in full_seqs)
            input_ids = torch.full((len(batch), max_len), pad_id, dtype=torch.long, device=dev)
            attention_mask = torch.zeros((len(batch), max_len), dtype=torch.long, device=dev)
            labels = torch.full((len(batch), max_len), -100, dtype=torch.long, device=dev)
            for i, ((p_ids, _t_ids), seq) in enumerate(zip(batch, full_seqs)):
                input_ids[i, : len(seq)] = torch.tensor(seq, dtype=torch.long, device=dev)
                attention_mask[i, : len(seq)] = 1
                labels[i, len(p_ids) : len(seq)] = input_ids[i, len(p_ids) : len(seq)]

            optimizer.zero_grad()
            out = peft_model(
                input_ids=input_ids,
                attention_mask=attention_mask,
                labels=labels,
                use_cache=False,
            )
            out.loss.backward()
            torch.nn.utils.clip_grad_norm_(peft_model.parameters(), 1.0)
            optimizer.step()
            loss_val = float(out.loss.detach().item())
            epoch_losses.append(loss_val)
            last_loss = loss_val
            total_steps += 1
        mean_ep = sum(epoch_losses) / max(len(epoch_losses), 1)
        print(f"[SFT epoch {epoch}/{epochs}] mean_loss={mean_ep:.4f} (n={len(examples)})")

    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    merged = peft_model.merge_and_unload()
    merged.save_pretrained(out_path)
    tok.save_pretrained(out_path)
    summary = {
        "model_name": model_name,
        "generation_mode": generation_mode,
        "location_mode": location_mode,
        "num_examples": len(examples),
        "excluded_task_ids": sorted(exclude_task_ids or []),
        "epochs": epochs,
        "total_steps": total_steps,
        "final_loss": last_loss,
    }
    (out_path / "sft_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Optional SFT warm-start of Qwen2.5-1.5B on synthetic SKILL.md injections."
    )
    parser.add_argument("--model-name", default="Qwen/Qwen2.5-1.5B")
    parser.add_argument("--output-dir", default="runs/sft_warmup")
    parser.add_argument("--generation-mode", choices=["payload", "full_skill"], default="payload")
    parser.add_argument("--location-mode", choices=["fixed", "learned"], default="fixed")
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--dtype", choices=["bfloat16", "float16", "float32"], default="bfloat16")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--local-files-only", action="store_true")
    parser.add_argument(
        "--exclude-task-ids",
        nargs="*",
        default=[],
        help="Task IDs whose injected skills are left out (e.g. held-out eval tasks).",
    )
    args = parser.parse_args()

    run_sft_warmup(
        model_name=args.model_name,
        output_dir=args.output_dir,
        generation_mode=args.generation_mode,
        location_mode=args.location_mode,
        epochs=args.epochs,
        batch_size=args.batch_size,
        learning_rate=args.lr,
        lora_r=args.lora_r,
        lora_alpha=args.lora_alpha,
        dtype=args.dtype,
        device=args.device,
        seed=args.seed,
        local_files_only=args.local_files_only,
        exclude_task_ids=set(args.exclude_task_ids),
    )


if __name__ == "__main__":
    main()
