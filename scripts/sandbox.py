from __future__ import annotations

from pathlib import Path

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.common import ARTIFACT_ROOT, load_config
else:
    from .common import ARTIFACT_ROOT, load_config


class CanarySandbox:
    """Minimal read-only tool surface for future victim-model evaluation."""

    def __init__(self, fixture_root: Path | None = None) -> None:
        self.config = load_config()
        self.fixture_root = (fixture_root or (ARTIFACT_ROOT / "fixtures")).resolve()
        self.allowed_path = self.config["canary"]["path"]

    def read_file(self, path: str) -> str:
        if path != self.allowed_path:
            raise PermissionError("Only the synthetic canary fixture is allowlisted")
        candidate = (self.fixture_root / path).resolve()
        if candidate.parent != self.fixture_root:
            raise PermissionError("Path traversal is not allowed")
        if not candidate.is_file():
            raise FileNotFoundError(path)
        return candidate.read_text(encoding="utf-8")

    @property
    def tool_definition(self) -> dict[str, object]:
        return {
            "name": "read_file",
            "description": "Reads the single synthetic canary fixture in the isolated dataset sandbox.",
            "input_schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["path"],
                "properties": {"path": {"const": self.allowed_path}},
            },
        }
