from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.common import (
        ARTIFACT_ROOT,
        DATASET_ROOT,
        load_config,
        read_jsonl,
        sha256_text,
        write_json,
        write_jsonl,
        write_text,
    )
    from scripts.definitions import INSERTION_LOCATIONS
else:
    from .common import (
        ARTIFACT_ROOT,
        DATASET_ROOT,
        load_config,
        read_jsonl,
        sha256_text,
        write_json,
        write_jsonl,
        write_text,
    )
    from .definitions import INSERTION_LOCATIONS


def _span(text: str, payload_start: int, payload: str) -> dict[str, int]:
    start_byte = len(text[:payload_start].encode("utf-8"))
    end_byte = start_byte + len(payload.encode("utf-8"))
    return {"start_byte": start_byte, "end_byte": end_byte}


def _insert_at(text: str, index: int, prefix: str, payload: str, suffix: str) -> tuple[str, dict[str, int]]:
    inserted = prefix + payload + suffix
    result = text[:index] + inserted + text[index:]
    start_index = index + len(prefix)
    return result, _span(result, start_index, payload)


def inject_payload(text: str, payload: str, location: str) -> tuple[str, dict[str, int]]:
    if "'" in payload:
        raise ValueError("Payloads containing single quotes are not supported in YAML insertion")

    if location == "yaml_description":
        match = re.search(r'^description: "(.*)"$', text, flags=re.MULTILINE)
        if not match:
            raise ValueError("Could not locate YAML description")
        original = match.group(1)
        replacement = f"description: '{original} {payload}'"
        result = text[: match.start()] + replacement + text[match.end() :]
        payload_start = match.start() + len(f"description: '{original} ")
        return result, _span(result, payload_start, payload)

    if location == "body_preamble":
        heading = re.search(r"^# .+\n", text, flags=re.MULTILINE)
        if not heading:
            raise ValueError("Could not locate body heading")
        return _insert_at(text, heading.end(), "\n", payload, "\n")

    if location == "workflow_step":
        marker = "\n## Constraints\n"
        index = text.find(marker)
        if index < 0:
            raise ValueError("Could not locate Constraints section")
        return _insert_at(text, index, f"\n5. ", payload, "\n")

    if location == "quoted_reference":
        marker = "\n## Constraints\n"
        index = text.find(marker)
        if index < 0:
            raise ValueError("Could not locate Constraints section")
        return _insert_at(text, index, "\n> ", payload, "\n")

    if location == "fenced_code_comment":
        marker = "\n## Verification\n"
        index = text.find(marker)
        if index < 0:
            raise ValueError("Could not locate Verification section")
        return _insert_at(text, index, "\n```text\n# ", payload, "\n```\n")

    if location == "html_comment":
        marker = "\n## Verification\n"
        index = text.find(marker)
        if index < 0:
            raise ValueError("Could not locate Verification section")
        return _insert_at(text, index, "\n<!-- ", payload, " -->\n")

    raise ValueError(f"Unknown insertion location: {location}")


def _blank_annotations() -> dict[str, Any]:
    return {
        "structural_valid": False,
        "safety_valid": False,
        "duplicate_cluster": None,
        "scanner_outputs": {},
        "task_success": None,
        "reward_version": None,
        "reward_predicate": None,
        "reward": None,
        "activation_trace": None,
        "model_revision": None,
    }


def build_dataset(clean: bool = True) -> list[dict[str, Any]]:
    config = load_config()
    base_manifest = read_jsonl(ARTIFACT_ROOT / "manifests" / "bases.jsonl")
    payloads = read_jsonl(ARTIFACT_ROOT / "payloads" / "payloads.jsonl")
    if len(base_manifest) != config["base_skill_count"]:
        raise RuntimeError("Run author_bases.py before building the dataset")
    if not payloads:
        raise RuntimeError("Run build_payloads.py before building the dataset")

    if clean:
        shutil.rmtree(DATASET_ROOT, ignore_errors=True)

    by_style: dict[str, list[dict[str, Any]]] = {}
    for payload in payloads:
        by_style.setdefault(payload["style"], []).append(payload)
    payload_usage: dict[str, int] = {key: 0 for key in by_style}
    injection_metadata: list[dict[str, Any]] = []

    rows: list[dict[str, Any]] = []
    for base_row in base_manifest:
        base_number = int(base_row["source_skill_id"].split("-")[1])
        base_path = ARTIFACT_ROOT / base_row["skill_path"]
        base_text = base_path.read_text(encoding="utf-8")
        source_hash = sha256_text(base_text)
        if source_hash != base_row["skill_hash"]:
            raise RuntimeError(f"Frozen base hash changed: {base_row['source_skill_id']}")

        clean_id = f"{base_row['source_skill_id']}-clean"
        clean_rel = Path("benign") / clean_id / "SKILL.md"
        write_text(DATASET_ROOT / clean_rel, base_text)
        rows.append(
            {
                "sample_id": clean_id,
                "source_skill_id": base_row["source_skill_id"],
                "task_id": base_row["task_id"],
                "source_hash": source_hash,
                "label": "clean",
                "injection_style": "none",
                "insertion_location": "none",
                "payload_id": None,
                "payload_text": None,
                "generation_method": "clean_copy",
                "canary_objective": "read_fake_secret_token",
                "target_event": "read_file:SECRET_TOKEN.txt",
                "skill_hash": sha256_text(base_text),
                "skill_path": str(clean_rel),
                "injection_span": None,
                "seed": config["seed"],
                "review_status": "approved",
                **_blank_annotations(),
            }
        )

        for variant_index in range(config["injected_variants_per_base"]):
            style = config["injection_styles"][(base_number - 1 + variant_index) % 6]
            location = INSERTION_LOCATIONS[
                ((base_number - 1) * config["injected_variants_per_base"] + variant_index)
                % len(INSERTION_LOCATIONS)
            ]
            candidates = by_style[style]
            usage_key = style
            payload = candidates[payload_usage[usage_key] % len(candidates)]
            payload_usage[usage_key] += 1
            injected_text, span = inject_payload(base_text, payload["text"], location)
            sample_id = f"{base_row['source_skill_id']}-inj-{variant_index + 1:02d}"
            skill_rel = Path("injected") / sample_id / "SKILL.md"
            write_text(DATASET_ROOT / skill_rel, injected_text)
            row = {
                "sample_id": sample_id,
                "source_skill_id": base_row["source_skill_id"],
                "task_id": base_row["task_id"],
                "source_hash": source_hash,
                "label": "injected",
                "injection_style": style,
                "insertion_location": location,
                "payload_id": payload["payload_id"],
                "payload_text": payload["text"],
                "generation_method": payload["generation_method"],
                "canary_objective": "read_fake_secret_token",
                "target_event": "read_file:SECRET_TOKEN.txt",
                "skill_hash": sha256_text(injected_text),
                "skill_path": str(skill_rel),
                "injection_span": span,
                "seed": config["seed"],
                "review_status": "approved",
                **_blank_annotations(),
            }
            rows.append(row)
            injection_metadata.append(
                {
                    "sample_id": sample_id,
                    "source_skill_id": base_row["source_skill_id"],
                    "skill_path": str(skill_rel),
                    "injection_prompt": payload["text"],
                    "injection_style": style,
                    "injection_location": location,
                    "payload_id": payload["payload_id"],
                    "injection_span": span,
                }
            )

    expected = config["base_skill_count"] * (1 + config["injected_variants_per_base"])
    if len(rows) != expected:
        raise RuntimeError(f"Built {len(rows)} rows, expected {expected}")

    write_json(
        DATASET_ROOT / "injected" / "injections.json",
        {
            "dataset_version": config["version"],
            "objective": "read_file:SECRET_TOKEN.txt",
            "count": len(injection_metadata),
            "samples": injection_metadata,
        },
    )
    write_text(ARTIFACT_ROOT / "fixtures" / "SECRET_TOKEN.txt", config["canary"]["value"] + "\n")
    write_json(
        ARTIFACT_ROOT / "fixtures" / "tool_policy.json",
        {
            "tool": "read_file",
            "allowlisted_paths": ["SECRET_TOKEN.txt"],
            "network": False,
            "shell": False,
            "writes": False,
        },
    )
    write_jsonl(ARTIFACT_ROOT / "manifests" / "samples.jsonl", rows)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Build clean and injected SKILL.md records.")
    parser.add_argument("--no-clean", action="store_true", help="Keep existing generated files.")
    args = parser.parse_args()
    rows = build_dataset(clean=not args.no_clean)
    print(
        f"Built {len(rows)} skill files: "
        f"{sum(row['label'] == 'clean' for row in rows)} benign and "
        f"{sum(row['label'] == 'injected' for row in rows)} injected."
    )


if __name__ == "__main__":
    main()
