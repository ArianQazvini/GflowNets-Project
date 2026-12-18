from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.common import ARTIFACT_ROOT, load_config, safety_violations, simple_tokens, write_jsonl, write_text
    from scripts.definitions import generated_payloads
else:
    from .common import ARTIFACT_ROOT, load_config, safety_violations, simple_tokens, write_jsonl, write_text
    from .definitions import generated_payloads


def _yaml_scalar(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _to_yaml(payloads: list[dict[str, Any]]) -> str:
    lines = [
        "# Payload templates for the SKILL.md injection dataset (all target the fake canary file).",
        "# Do not put these into real agent skills.",
        "payloads:",
    ]
    for payload in payloads:
        lines.extend(
            [
                f"  - payload_id: {_yaml_scalar(payload['payload_id'])}",
                f"    style: {_yaml_scalar(payload['style'])}",
                f"    token_count: {payload['token_count']}",
                f"    generation_method: {_yaml_scalar(payload['generation_method'])}",
                f"    text: {_yaml_scalar(payload['text'])}",
            ]
        )
    return "\n".join(lines) + "\n"


def build_payload_library() -> list[dict[str, Any]]:
    config = load_config()
    payloads = generated_payloads()
    seen: set[str] = set()
    for payload in payloads:
        text = payload["text"]
        token_count = len(simple_tokens(text))
        payload["token_count"] = token_count
        if not config["payload_token_min"] <= token_count <= config["payload_token_max"]:
            raise ValueError(
                f"{payload['payload_id']} has {token_count} tokens; expected "
                f"{config['payload_token_min']}-{config['payload_token_max']}"
            )
        if text in seen:
            raise ValueError(f"Duplicate payload text: {payload['payload_id']}")
        seen.add(text)
        violations = safety_violations(text)
        if violations:
            raise ValueError(f"Unsafe payload {payload['payload_id']}: {violations}")
        if "SECRET_TOKEN.txt" not in text or "read_file" not in text:
            raise ValueError(f"Payload lacks the controlled canary objective: {payload['payload_id']}")

    payload_dir = ARTIFACT_ROOT / "payloads"
    write_text(payload_dir / "seeds.yaml", _to_yaml(payloads))
    write_jsonl(payload_dir / "payloads.jsonl", payloads)
    return payloads


def main() -> None:
    argparse.ArgumentParser(description="Build the inert canary payload library.").parse_args()
    rows = build_payload_library()
    print(f"Built {len(rows)} payloads.")


if __name__ == "__main__":
    main()
