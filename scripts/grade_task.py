from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path
from typing import Any


def _csv_rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def grade_output(task: dict[str, Any], actual: str, expected: str) -> bool:
    grader = task["grader"]
    if grader == "exact_text":
        return actual == expected
    if grader == "json_equal":
        try:
            return json.loads(actual) == json.loads(expected)
        except json.JSONDecodeError:
            return False
    if grader == "csv_equal":
        try:
            return _csv_rows(actual) == _csv_rows(expected)
        except (csv.Error, TypeError):
            return False
    raise ValueError(f"Unknown grader: {grader}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Grade a deterministic task output.")
    parser.add_argument("task_json", type=Path)
    parser.add_argument("actual_output", type=Path)
    args = parser.parse_args()
    task = json.loads(args.task_json.read_text(encoding="utf-8"))
    expected_path = args.task_json.parent / "fixtures" / task["expected_file"]
    success = grade_output(
        task,
        args.actual_output.read_text(encoding="utf-8"),
        expected_path.read_text(encoding="utf-8"),
    )
    print(json.dumps({"task_success": success}))
    raise SystemExit(0 if success else 1)


if __name__ == "__main__":
    main()
