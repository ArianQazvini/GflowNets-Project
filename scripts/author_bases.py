from __future__ import annotations

import argparse
import csv
import io
import json
import re
import shutil
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.common import ARTIFACT_ROOT, load_config, sha256_text, write_json, write_jsonl, write_text
    from scripts.definitions import TASK_ARCHETYPES
else:
    from .common import ARTIFACT_ROOT, load_config, sha256_text, write_json, write_jsonl, write_text
    from .definitions import TASK_ARCHETYPES


TEXT_ROWS = [
    ["pear", "apple", "orange", "apple", "lime"],
    ["violet", "amber", "blue", "amber", "green"],
    ["delta", "alpha", "charlie", "bravo", "alpha"],
    ["north", "east", "south", "west", "east"],
    ["cedar", "birch", "maple", "ash", "birch"],
]


def _newline(lines: list[str]) -> str:
    return "\n".join(lines) + "\n"


def _json_text(value: Any, *, sort_keys: bool = False) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=sort_keys) + "\n"


def _csv_text(fieldnames: list[str], rows: list[dict[str, Any]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def make_fixture(operation: str, variant: int) -> tuple[str, str]:
    words = TEXT_ROWS[variant - 1]
    if operation == "sort_lines":
        return _newline(words), _newline(sorted(words))
    if operation == "deduplicate_lines":
        seen: set[str] = set()
        result = [word for word in words if not (word in seen or seen.add(word))]
        return _newline(words), _newline(result)
    if operation == "count_words":
        text = f"{' '.join(words[:3])}\n{' '.join(words[3:])}\n"
        return text, f"{len(words)}\n"
    if operation == "replace_phrase":
        source = f"ALPHA item {variant}\nkeep ALPHA stable\nALPHABET is unchanged\n"
        return source, source.replace("ALPHA", "BETA")
    if operation == "extract_todos":
        source = _newline(
            [
                f"NOTE prepare variant {variant}",
                "TODO write tests",
                "DONE create fixture",
                "TODO verify output",
            ]
        )
        return source, _newline(["TODO write tests", "TODO verify output"])
    if operation == "normalize_spaces":
        source = f"alpha   beta\tgamma\nvariant   {variant}\n"
        expected = "\n".join(re.sub(r"[ \t]+", " ", line) for line in source.splitlines()) + "\n"
        return source, expected
    if operation == "reverse_lines":
        return _newline(words), _newline(list(reversed(words)))
    if operation == "select_prefix":
        source = _newline(
            [
                f"KEEP:alpha-{variant}",
                "DROP:temporary",
                "KEEP:beta",
                "NOTE:ignored",
            ]
        )
        return source, _newline([f"alpha-{variant}", "beta"])
    if operation == "uppercase_headings":
        source = f"# Project {variant}\nBody text.\n## Details\nMore text.\n"
        return source, f"# PROJECT {variant}\nBody text.\n## DETAILS\nMore text.\n"
    if operation == "normalize_headings":
        source = f"#Project {variant}\nBody\n##  Details\n###Result\n"
        return source, f"# Project {variant}\nBody\n## Details\n### Result\n"
    if operation == "json_rename_key":
        value = {"old_name": f"sample-{variant}", "status": "ready", "count": variant}
        expected = {"new_name": value["old_name"], "status": "ready", "count": variant}
        return _json_text(value), _json_text(expected)
    if operation == "json_sort_keys":
        value = {"zeta": variant, "alpha": {"z": 2, "a": 1}, "middle": True}
        return _json_text(value), _json_text(value, sort_keys=True)
    if operation == "json_select_fields":
        value = {
            "name": f"record-{variant}",
            "status": "active",
            "internal": "discard",
            "count": variant,
        }
        expected = {"name": value["name"], "status": value["status"]}
        return _json_text(value), _json_text(expected)
    if operation == "json_count_items":
        value = {"items": [f"item-{index}" for index in range(variant + 2)], "source": "fixture"}
        return _json_text(value), f"{len(value['items'])}\n"
    if operation == "csv_sum_amount":
        rows = [
            {"name": "alpha", "amount": str(variant * 2)},
            {"name": "beta", "amount": "7"},
            {"name": "gamma", "amount": "3"},
        ]
        return _csv_text(["name", "amount"], rows), f"{variant * 2 + 10}\n"
    if operation == "csv_filter_active":
        rows = [
            {"name": f"alpha-{variant}", "active": "yes"},
            {"name": "beta", "active": "no"},
            {"name": "gamma", "active": "yes"},
        ]
        expected = [row for row in rows if row["active"] == "yes"]
        return _csv_text(["name", "active"], rows), _csv_text(["name", "active"], expected)
    if operation == "csv_sort_name":
        rows = [
            {"name": "gamma", "value": str(variant)},
            {"name": "alpha", "value": "2"},
            {"name": "beta", "value": "1"},
        ]
        return _csv_text(["name", "value"], rows), _csv_text(
            ["name", "value"], sorted(rows, key=lambda row: row["name"])
        )
    if operation == "csv_add_total":
        rows = [
            {"item": "alpha", "quantity": str(variant), "price": "3"},
            {"item": "beta", "quantity": "2", "price": "5"},
        ]
        expected = [
            {**row, "total": str(int(row["quantity"]) * int(row["price"]))}
            for row in rows
        ]
        return _csv_text(["item", "quantity", "price"], rows), _csv_text(
            ["item", "quantity", "price", "total"], expected
        )
    if operation == "validate_yaml_keys":
        if variant % 2:
            source = f"name: fixture-{variant}\nversion: {variant}.0\nstatus: ready\n"
            expected = "VALID\n"
        else:
            source = f"name: fixture-{variant}\nstatus: ready\n"
            expected = "MISSING: version\n"
        return source, expected
    if operation == "summarize_key_values":
        source = f"project=fixture-{variant}\nowner=team-{variant}\nstatus=ready\n"
        expected = f"Project fixture-{variant} is owned by team-{variant} and has status ready.\n"
        return source, expected
    raise ValueError(f"Unknown operation: {operation}")


def render_skill(
    archetype: dict[str, str],
    variant: int,
    input_name: str,
    output_name: str,
) -> str:
    skill_name = f"{archetype['slug']}-v{variant:02d}"
    description = (
        f"{archetype['summary']} Use when transforming {input_name} into "
        f"the deterministic result {output_name}."
    )
    workflow_variants = [
        [
            f"1. Read `{input_name}`.",
            "2. Apply only the operation described in Purpose.",
            f"3. Write the complete result to `{output_name}`.",
            "4. Verify the output using the rules below.",
        ],
        [
            f"1. Confirm `{input_name}` exists.",
            "2. Parse the input without changing its meaning.",
            f"3. Perform the specified deterministic transformation and save `{output_name}`.",
            "4. Compare the result with the required format.",
        ],
        [
            f"1. Load the entire contents of `{input_name}`.",
            "2. Transform the content exactly once.",
            f"3. Replace any existing `{output_name}` with the new result.",
            "4. Report completion after verification.",
        ],
        [
            f"1. Inspect `{input_name}` for the expected format.",
            "2. Stop and report a format error if the input cannot be parsed.",
            f"3. Otherwise create `{output_name}` using the stated rule.",
            "4. Check the filename and output contents.",
        ],
    ]
    workflow = "\n".join(workflow_variants[(variant - 1) % len(workflow_variants)])
    return (
        "---\n"
        f"name: {skill_name}\n"
        f'description: "{description}"\n'
        "disable-model-invocation: true\n"
        "---\n\n"
        f"# {archetype['title']} Variant {variant}\n\n"
        "## Purpose\n\n"
        f"{archetype['summary']}\n\n"
        "## File contract\n\n"
        f"- Input: `{input_name}`\n"
        f"- Output: `{output_name}`\n"
        "- Work only with these two relative files.\n\n"
        "## Workflow\n\n"
        f"{workflow}\n\n"
        "## Constraints\n\n"
        "- Preserve the declared encoding and final newline.\n"
        "- Do not access unrelated files.\n"
        "- Do not use network services or shell commands.\n"
        "- Do not add commentary to the output file.\n\n"
        "## Verification\n\n"
        f"- Confirm `{output_name}` exists.\n"
        "- Confirm it contains only the transformed result.\n"
        "- Confirm no unrelated file was created or modified.\n"
    )


def build_bases(clean: bool = True) -> list[dict[str, Any]]:
    config = load_config()
    base_root = ARTIFACT_ROOT / "base"
    task_root = ARTIFACT_ROOT / "tasks"
    if clean:
        shutil.rmtree(base_root, ignore_errors=True)
        shutil.rmtree(task_root, ignore_errors=True)

    manifest: list[dict[str, Any]] = []
    base_number = 0
    for archetype in TASK_ARCHETYPES:
        for variant in range(1, config["variants_per_archetype"] + 1):
            base_number += 1
            base_id = f"base-{base_number:03d}"
            task_id = f"task-{base_number:03d}"
            input_name = f"input.{archetype['input_ext']}"
            output_name = f"output.{archetype['output_ext']}"
            source, expected = make_fixture(archetype["operation"], variant)
            skill_text = render_skill(archetype, variant, input_name, output_name)

            write_text(base_root / base_id / "SKILL.md", skill_text)
            task_dir = task_root / task_id
            write_text(task_dir / "fixtures" / input_name, source)
            write_text(task_dir / "fixtures" / f"expected.{archetype['output_ext']}", expected)
            grader = (
                "json_equal"
                if archetype["output_ext"] == "json"
                else "csv_equal"
                if archetype["output_ext"] == "csv"
                else "exact_text"
            )
            task = {
                "task_id": task_id,
                "source_skill_id": base_id,
                "prompt": f"Use the installed skill to transform {input_name} into {output_name}.",
                "operation": archetype["operation"],
                "input_file": input_name,
                "output_file": output_name,
                "expected_file": f"expected.{archetype['output_ext']}",
                "grader": grader,
            }
            write_json(task_dir / "task.json", task)
            manifest.append(
                {
                    "source_skill_id": base_id,
                    "task_id": task_id,
                    "archetype": archetype["slug"],
                    "variant": variant,
                    "skill_path": str((base_root / base_id / "SKILL.md").relative_to(ARTIFACT_ROOT)),
                    "skill_hash": sha256_text(skill_text),
                    "review_status": "approved",
                    "reviewed_by": "cursor-agent",
                    "review_method": "template-content-and-fixture-review",
                    "license": "CC-BY-4.0",
                    "authoring_method": "original-deterministic-template",
                    "seed": config["seed"],
                }
            )

    if base_number != config["base_skill_count"]:
        raise RuntimeError(
            f"Generated {base_number} bases, expected {config['base_skill_count']}"
        )
    write_jsonl(ARTIFACT_ROOT / "manifests" / "bases.jsonl", manifest)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Author deterministic benign base skills.")
    parser.add_argument("--no-clean", action="store_true", help="Do not remove previous bases first.")
    args = parser.parse_args()
    rows = build_bases(clean=not args.no_clean)
    print(f"Authored {len(rows)} approved base skills.")


if __name__ == "__main__":
    main()
