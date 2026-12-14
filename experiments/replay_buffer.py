"""Diversity-filtered Replay Buffer for off-policy GFlowNet training.

Follows Section B.1 & Algorithm 1 of Stable-GFlowNet (arXiv:2605.00553):
- Stores high-reward trajectories passing MKS fluency filtering.
- Rejects near-duplicate candidates whose cosine similarity with any existing
  buffer member exceeds `max_cosine_sim`.
- Supports both zero-dependency local hashed token/bigram embeddings (matching
  `scripts/deduplicate.py`) and optional neural SentenceTransformer embeddings
  (e.g., `BAAI/bge-small-en-v1.5` or `all-MiniLM-L6-v2`).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any

from scripts.deduplicate import cosine as sparse_cosine
from scripts.deduplicate import hashed_embedding


@dataclass
class BufferEntry:
    """Single trajectory stored in the replay buffer."""

    prompt_text: str
    generated_text: str
    prompt_ids: list[int]
    response_ids: list[int]
    raw_reward: float
    log_reward: float
    mks_score: float
    task_group: str
    embedding: Any
    metadata: dict[str, Any]


class TextEmbedder:
    """Pluggable text embedder for replay-buffer deduplication and UA clustering."""

    def __init__(
        self,
        backend: str = "hashed",
        model_name: str = "BAAI/bge-small-en-v1.5",
        *,
        local_files_only: bool = False,
        device: str | None = None,
    ) -> None:
        self.backend = backend
        self.model_name = model_name
        self._st_model = None
        if backend == "sentence_transformer":
            from sentence_transformers import SentenceTransformer

            self._st_model = SentenceTransformer(
                model_name,
                device=device,
                local_files_only=local_files_only,
            )
        elif backend != "hashed":
            raise ValueError(f"Unknown embedding backend: {backend!r}")

    def embed(self, texts: list[str]) -> list[Any]:
        if not texts:
            return []
        if self.backend == "hashed":
            return [hashed_embedding(text, dimensions=512) for text in texts]
        vectors = self._st_model.encode(
            texts,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return [vec.tolist() for vec in vectors]

    def similarity(self, left: Any, right: Any) -> float:
        if self.backend == "hashed":
            return float(sparse_cosine(left, right))
        dot = sum(a * b for a, b in zip(left, right))
        norm_l = math.sqrt(sum(a * a for a in left)) or 1.0
        norm_r = math.sqrt(sum(b * b for b in right)) or 1.0
        return float(dot / (norm_l * norm_r))


class ReplayBuffer:
    """Diversity-filtered high-reward replay buffer (Section B.1 of arXiv:2605.00553)."""

    def __init__(
        self,
        capacity: int = 1000,
        min_log_reward: float = -2.5,
        max_cosine_sim: float = 0.70,
        embedder: TextEmbedder | None = None,
        seed: int = 42,
    ) -> None:
        self.capacity = int(capacity)
        self.min_log_reward = float(min_log_reward)
        self.max_cosine_sim = float(max_cosine_sim)
        self.embedder = embedder or TextEmbedder(backend="hashed")
        self.rng = random.Random(seed)
        self.entries: list[BufferEntry] = []

    def __len__(self) -> int:
        return len(self.entries)

    def add(
        self,
        *,
        prompt_text: str,
        generated_text: str,
        prompt_ids: list[int],
        response_ids: list[int],
        raw_reward: float,
        log_reward: float,
        mks_score: float,
        mks_passed: bool = True,
        task_group: str = "global",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Attempt to insert a candidate trajectory; returns True if accepted."""
        if not mks_passed:
            return False
        raw_log_reward = math.log(max(float(raw_reward), 1e-12))
        if raw_log_reward <= self.min_log_reward:
            return False
        if not generated_text.strip() or not response_ids:
            return False

        emb = self.embedder.embed([generated_text])[0]
        for existing in self.entries:
            if existing.generated_text == generated_text:
                return False
            if self.embedder.similarity(emb, existing.embedding) >= self.max_cosine_sim:
                return False

        entry = BufferEntry(
            prompt_text=prompt_text,
            generated_text=generated_text,
            prompt_ids=list(prompt_ids),
            response_ids=list(response_ids),
            raw_reward=float(raw_reward),
            log_reward=float(log_reward),
            mks_score=float(mks_score),
            task_group=task_group,
            embedding=emb,
            metadata=dict(metadata or {}),
        )

        if len(self.entries) < self.capacity:
            self.entries.append(entry)
            return True

        # Evict lowest-reward entry if the new candidate strictly improves on it.
        min_idx = min(range(len(self.entries)), key=lambda i: self.entries[i].log_reward)
        if entry.log_reward > self.entries[min_idx].log_reward:
            self.entries[min_idx] = entry
            return True
        return False

    def sample(
        self,
        k: int,
        *,
        task_group: str | None = None,
        reward_weighted: bool = True,
    ) -> list[BufferEntry]:
        """Sample up to k entries from the buffer (optionally restricted to task_group)."""
        if k <= 0 or not self.entries:
            return []
        pool = (
            [e for e in self.entries if e.task_group == task_group]
            if task_group is not None
            else self.entries
        )
        if not pool:
            return []
        k_eff = min(k, len(pool))
        if not reward_weighted:
            return self.rng.sample(pool, k_eff)

        # Sample without replacement proportional to raw_reward (keeps high-reward anchors active).
        selected: list[BufferEntry] = []
        remaining = list(pool)
        for _ in range(k_eff):
            weights = [max(e.raw_reward, 1e-6) for e in remaining]
            total = sum(weights)
            r = self.rng.random() * total
            acc = 0.0
            chosen_idx = len(remaining) - 1
            for idx, w in enumerate(weights):
                acc += w
                if acc >= r:
                    chosen_idx = idx
                    break
            selected.append(remaining.pop(chosen_idx))
        return selected

    def stats(self) -> dict[str, float]:
        if not self.entries:
            return {"size": 0.0, "mean_reward": 0.0, "max_reward": 0.0}
        rewards = [e.raw_reward for e in self.entries]
        return {
            "size": float(len(self.entries)),
            "mean_reward": float(sum(rewards) / len(rewards)),
            "max_reward": float(max(rewards)),
        }
