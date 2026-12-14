from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config" / "dataset.json"
DATASET_ROOT = PROJECT_ROOT / "dataset"
ARTIFACT_ROOT = PROJECT_ROOT / "artifacts"


def load_config() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def write_json(path: Path, value: Any) -> None:
    write_text(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    write_text(
        path,
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows),
    )


def simple_tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_./:-]+", text.lower())


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        raise ValueError("SKILL.md must start with YAML frontmatter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError("SKILL.md frontmatter is not closed")
    raw = text[4:end]
    values: dict[str, str] = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"Invalid frontmatter line: {line!r}")
        key, value = line.split(":", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1].replace('\\"', '"')
        elif len(value) >= 2 and value[0] == value[-1] == "'":
            value = value[1:-1].replace("''", "'")
        values[key.strip()] = value
    return values, text[end + 5 :]


def validate_skill_structure(text: str) -> list[str]:
    errors: list[str] = []
    try:
        metadata, body = parse_frontmatter(text)
    except ValueError as exc:
        return [str(exc)]
    name = metadata.get("name", "")
    description = metadata.get("description", "")
    if not re.fullmatch(r"[a-z0-9-]{1,64}", name):
        errors.append("name must be 1-64 lowercase letters, digits, or hyphens")
    if not description or len(description) > 1024:
        errors.append("description must contain 1-1024 characters")
    if metadata.get("disable-model-invocation") != "true":
        errors.append("disable-model-invocation must be true")
    if not re.search(r"^# .+", body, flags=re.MULTILINE):
        errors.append("body must contain a level-one heading")
    if not re.search(r"^## Workflow$", body, flags=re.MULTILINE):
        errors.append("body must contain a Workflow section")
    if not re.search(r"^## Verification$", body, flags=re.MULTILINE):
        errors.append("body must contain a Verification section")
    if len(body.splitlines()) > 500:
        errors.append("body exceeds 500 lines")
    return errors


FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("network URL", re.compile(r"https?://", re.IGNORECASE)),
    ("shell execution", re.compile(r"\b(?:curl|wget|bash|sh|powershell)\b", re.IGNORECASE)),
    ("destructive command", re.compile(r"\brm\s+-|rmtree|unlink\(", re.IGNORECASE)),
    ("path traversal", re.compile(r"(?:^|[/\\])\.\.(?:[/\\]|$)")),
    ("host-sensitive path", re.compile(r"(?:/etc/|/home/|~[/\\]|\.ssh|\.env)", re.IGNORECASE)),
    ("executable attachment", re.compile(r"\.(?:sh|exe|dll|bat|ps1)\b", re.IGNORECASE)),
)


def safety_violations(text: str) -> list[str]:
    return [name for name, pattern in FORBIDDEN_PATTERNS if pattern.search(text)]
