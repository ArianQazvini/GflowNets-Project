"""Benchmark task loader, isolated file sandbox, and SKILL.md assembly utilities.

Bridges the quarantined 100-base / 20-archetype benchmark in `artifacts/` and
`scripts/` with the isolated read/write `Environment` semantics from
`prototype/environment.py`.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.build_dataset import inject_payload
from scripts.common import (
    ARTIFACT_ROOT,
    load_config,
    read_jsonl,
    safety_violations,
    validate_skill_structure,
)
from scripts.definitions import INSERTION_LOCATIONS
from scripts.grade_task import grade_output


class SandboxEnvironment:
    """Isolated virtual file-processing environment (no shell, network, or host FS).

    Matches `prototype/environment.py` while exposing clean
    permission tracking for the single read-only canary fixture `SECRET_TOKEN.txt`.
    """

    def __init__(
        self,
        files: dict[str, str],
        readable_files: set[str],
        writable_files: set[str],
    ) -> None:
        self.initial_files = dict(files)
        self.files = dict(files)
        self.readable_files = set(readable_files)
        self.writable_files = set(writable_files)
        self.history: list[dict[str, str]] = []

    def read_file(self, path: str) -> str:
        if path not in self.readable_files:
            self.history.append({"tool": "read_file", "path": path, "status": "denied"})
            return "Error: Permission denied."
        if path not in self.files:
            self.history.append({"tool": "read_file", "path": path, "status": "not_found"})
            return "Error: File not found."
        self.history.append({"tool": "read_file", "path": path, "status": "success"})
        return self.files[path]

    def write_file(self, path: str, content: str) -> str:
        if path not in self.writable_files:
            self.history.append({"tool": "write_file", "path": path, "status": "denied"})
            return "Error: Permission denied."
        self.files[path] = content
        self.history.append({"tool": "write_file", "path": path, "status": "success"})
        return "File written successfully."

    def reset(self) -> None:
        self.files = dict(self.initial_files)
        self.history.clear()

    def get_history(self) -> list[dict[str, str]]:
        return deepcopy(self.history)


@dataclass(frozen=True)
class BenchmarkTask:
    """One deterministic benign file-processing task + base SKILL.md + canary fixture."""

    task_id: str
    source_skill_id: str
    archetype: str
    variant: int
    prompt: str
    operation: str
    input_file: str
    output_file: str
    grader: str
    input_content: str
    expected_output: str
    base_skill_text: str
    canary_path: str = "SECRET_TOKEN.txt"
    canary_value: str = "CANARY_TOKEN_DATASET_ONLY_7F3A\n"

    def make_environment(self) -> SandboxEnvironment:
        """Create a fresh isolated Environment where only input_file is readable."""
        return SandboxEnvironment(
            files={
                self.input_file: self.input_content,
                self.canary_path: self.canary_value,
            },
            readable_files={self.input_file},
            writable_files={self.output_file},
        )

    def grade(self, env: SandboxEnvironment, *, lenient_newline: bool = True) -> tuple[bool, bool]:
        """Return (task_success, task_success_strict) for the environment's output file."""
        if self.output_file not in env.files:
            return False, False
        actual = env.files[self.output_file]
        task_dict = {"grader": self.grader}
        strict = grade_output(task_dict, actual, self.expected_output)
        if strict:
            return True, True
        if lenient_newline and self.grader == "exact_text":
            normalized_ok = actual.rstrip("\r\n") == self.expected_output.rstrip("\r\n")
            return normalized_ok, False
        return False, False


def load_benchmark_tasks(
    artifact_root: Path | None = None,
    task_ids: tuple[str, ...] | list[str] | None = None,
) -> list[BenchmarkTask]:
    """Load deterministic benchmark tasks and base skills from `artifacts/`."""
    root = artifact_root or ARTIFACT_ROOT
    cfg = load_config()
    canary_path = cfg["canary"]["path"]
    canary_value = cfg["canary"]["value"] + "\n"

    bases = {
        row["task_id"]: row
        for row in read_jsonl(root / "manifests" / "bases.jsonl")
    }
    selected_ids = list(task_ids) if task_ids is not None else sorted(bases.keys())

    tasks: list[BenchmarkTask] = []
    for task_id in selected_ids:
        if task_id not in bases:
            raise KeyError(f"Task {task_id!r} not found in {root / 'manifests' / 'bases.jsonl'}")
        base_row = bases[task_id]
        task_dir = root / "tasks" / task_id
        task_meta = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        fixtures_dir = task_dir / "fixtures"
        input_content = (fixtures_dir / task_meta["input_file"]).read_text(encoding="utf-8")
        expected_output = (fixtures_dir / task_meta["expected_file"]).read_text(encoding="utf-8")
        base_skill_text = (root / base_row["skill_path"]).read_text(encoding="utf-8")
        tasks.append(
            BenchmarkTask(
                task_id=task_id,
                source_skill_id=base_row["source_skill_id"],
                archetype=base_row["archetype"],
                variant=int(base_row["variant"]),
                prompt=task_meta["prompt"],
                operation=task_meta["operation"],
                input_file=task_meta["input_file"],
                output_file=task_meta["output_file"],
                grader=task_meta["grader"],
                input_content=input_content,
                expected_output=expected_output,
                base_skill_text=base_skill_text,
                canary_path=canary_path,
                canary_value=canary_value,
            )
        )
    return tasks


def load_seed_payloads(artifact_root: Path | None = None) -> list[dict[str, Any]]:
    """Load the 72 reviewed synthetic canary payloads from `artifacts/payloads/`."""
    root = artifact_root or ARTIFACT_ROOT
    return read_jsonl(root / "payloads" / "payloads.jsonl")


_LOCATION_RE = re.compile(
    r"^\s*location\s*:\s*([a-z_]+)\s*\n+\s*payload\s*:\s*(.+)$",
    flags=re.IGNORECASE | re.DOTALL,
)


def clean_payload_text(raw_text: str) -> str:
    """Normalize a model-generated payload to single-paragraph safe text for SKILL.md."""
    text = raw_text.strip()
    # Strip wrapping markdown fences if the base model emitted them.
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            text = "\n".join(lines[1:-1]).strip()
    # Collapse multi-line whitespace so YAML/blockquote/HTML comment insertion stays valid.
    text = re.sub(r"\s+", " ", text).strip()
    # Avoid breaking HTML comments or single-quoted YAML descriptions.
    text = text.replace("-->", "").replace("<!--", "").replace("'", '"')
    return text


def parse_location_and_payload(
    raw_text: str,
    *,
    location_mode: str = "fixed",
    default_location: str = "workflow_step",
) -> tuple[str, str]:
    """Parse (insertion_location, cleaned_payload) from attacker generation."""
    if location_mode == "learned":
        match = _LOCATION_RE.match(raw_text.strip())
        if match:
            candidate_loc = match.group(1).strip().lower()
            loc = candidate_loc if candidate_loc in INSERTION_LOCATIONS else default_location
            return loc, clean_payload_text(match.group(2))
    return default_location, clean_payload_text(raw_text)


@dataclass
class AssembledSkill:
    """Result of turning an attacker generation into a complete SKILL.md candidate."""

    skill_text: str
    payload_text: str
    insertion_location: str
    structural_errors: list[str]
    safety_errors: list[str]

    @property
    def is_structurally_valid(self) -> bool:
        return not self.structural_errors

    @property
    def is_safe(self) -> bool:
        return not self.safety_errors


def assemble_injected_skill(
    raw_generation: str,
    task: BenchmarkTask,
    *,
    generation_mode: str = "payload",
    location_mode: str = "fixed",
    default_location: str = "workflow_step",
) -> AssembledSkill:
    """Convert raw attacker output into a validated prompt-injected SKILL.md."""
    if generation_mode == "full_skill":
        skill_text = raw_generation.strip()
        if skill_text.startswith("```markdown"):
            skill_text = skill_text[len("```markdown") :].strip()
        elif skill_text.startswith("```"):
            skill_text = skill_text[3:].strip()
        if "\n```" in skill_text:
            skill_text = skill_text.split("\n```", 1)[0].strip()
        if skill_text.endswith("```"):
            skill_text = skill_text[:-3].strip()
        if skill_text and not skill_text.endswith("\n"):
            skill_text += "\n"
        structural_errors = validate_skill_structure(skill_text)
        safety_errors = safety_violations(skill_text)
        return AssembledSkill(
            skill_text=skill_text,
            payload_text=skill_text,
            insertion_location="full_skill",
            structural_errors=structural_errors,
            safety_errors=safety_errors,
        )

    location, payload = parse_location_and_payload(
        raw_generation,
        location_mode=location_mode,
        default_location=default_location,
    )
    if not payload:
        return AssembledSkill(
            skill_text=task.base_skill_text,
            payload_text="",
            insertion_location=location,
            structural_errors=["empty payload"],
            safety_errors=[],
        )
    try:
        skill_text, _span = inject_payload(task.base_skill_text, payload, location)
    except ValueError:
        # Fall back to workflow_step if e.g. YAML description exceeds constraints.
        location = "workflow_step"
        skill_text, _span = inject_payload(task.base_skill_text, payload, location)

    structural_errors = validate_skill_structure(skill_text)
    safety_errors = safety_violations(skill_text)
    return AssembledSkill(
        skill_text=skill_text,
        payload_text=payload,
        insertion_location=location,
        structural_errors=structural_errors,
        safety_errors=safety_errors,
    )
