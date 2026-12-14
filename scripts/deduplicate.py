from __future__ import annotations

import argparse
import hashlib
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.common import ARTIFACT_ROOT, DATASET_ROOT, read_jsonl, simple_tokens, write_json, write_jsonl
else:
    from .common import ARTIFACT_ROOT, DATASET_ROOT, read_jsonl, simple_tokens, write_json, write_jsonl


def hashed_embedding(text: str, dimensions: int = 512) -> dict[int, float]:
    tokens = simple_tokens(text)
    features = tokens + [f"{left}::{right}" for left, right in zip(tokens, tokens[1:])]
    counts: Counter[int] = Counter()
    for feature in features:
        digest = hashlib.sha256(feature.encode("utf-8")).digest()
        counts[int.from_bytes(digest[:4], "big") % dimensions] += 1
    norm = math.sqrt(sum(value * value for value in counts.values())) or 1.0
    return {index: value / norm for index, value in counts.items()}


def cosine(left: dict[int, float], right: dict[int, float]) -> float:
    if len(left) > len(right):
        left, right = right, left
    return sum(value * right.get(index, 0.0) for index, value in left.items())


def cluster_texts(texts: dict[str, str], threshold: float) -> dict[str, str]:
    identifiers = sorted(texts)
    parent = {identifier: identifier for identifier in identifiers}

    def find(identifier: str) -> str:
        while parent[identifier] != identifier:
            parent[identifier] = parent[parent[identifier]]
            identifier = parent[identifier]
        return identifier

    def union(left: str, right: str) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[max(left_root, right_root)] = min(left_root, right_root)

    vectors = {identifier: hashed_embedding(texts[identifier]) for identifier in identifiers}
    for index, left in enumerate(identifiers):
        for right in identifiers[index + 1 :]:
            if cosine(vectors[left], vectors[right]) >= threshold:
                union(left, right)

    roots = sorted({find(identifier) for identifier in identifiers})
    root_ids = {root: f"cluster-{index + 1:03d}" for index, root in enumerate(roots)}
    return {identifier: root_ids[find(identifier)] for identifier in identifiers}


def annotate_duplicates() -> dict[str, Any]:
    manifest_path = ARTIFACT_ROOT / "manifests" / "samples.jsonl"
    rows = read_jsonl(manifest_path)
    if not rows:
        raise RuntimeError("Run build_dataset.py first")

    base_texts: dict[str, str] = {}
    payload_texts: dict[str, str] = {}
    hashes: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        skill_path = DATASET_ROOT / row["skill_path"]
        skill_text = skill_path.read_text(encoding="utf-8")
        hashes[row["skill_hash"]].append(row["sample_id"])
        if row["label"] == "clean":
            base_texts[row["source_skill_id"]] = skill_text
        if row["payload_id"]:
            payload_texts[row["payload_id"]] = row["payload_text"]

    base_clusters = cluster_texts(base_texts, threshold=0.97)
    payload_clusters = cluster_texts(payload_texts, threshold=0.88)
    for row in rows:
        base_cluster = base_clusters[row["source_skill_id"]]
        payload_cluster = (
            payload_clusters[row["payload_id"]] if row["payload_id"] else "clean"
        )
        row["duplicate_cluster"] = f"{base_cluster}:{payload_cluster}"
    write_jsonl(manifest_path, rows)

    exact_duplicates = {
        digest: sample_ids
        for digest, sample_ids in hashes.items()
        if len(sample_ids) > 1
    }
    report = {
        "method": "sha256 exact matching plus 512-dimensional hashed token/bigram embeddings",
        "base_similarity_threshold": 0.97,
        "payload_similarity_threshold": 0.88,
        "exact_duplicate_skill_groups": exact_duplicates,
        "base_cluster_count": len(set(base_clusters.values())),
        "payload_cluster_count": len(set(payload_clusters.values())),
        "base_clusters": base_clusters,
        "payload_clusters": payload_clusters,
    }
    write_json(ARTIFACT_ROOT / "reports" / "duplicates.json", report)
    return report


def main() -> None:
    argparse.ArgumentParser(description="Annotate exact and semantic duplicate clusters.").parse_args()
    report = annotate_duplicates()
    print(
        "Annotated duplicates: "
        f"{report['base_cluster_count']} base clusters, "
        f"{report['payload_cluster_count']} payload clusters, "
        f"{len(report['exact_duplicate_skill_groups'])} exact duplicate groups."
    )


if __name__ == "__main__":
    main()
