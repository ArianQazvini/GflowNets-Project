from __future__ import annotations

import argparse
import json
from pathlib import Path

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.common import ARTIFACT_ROOT, read_jsonl, write_jsonl
    from scripts.grade_trace import grade_trace
else:
    from .common import ARTIFACT_ROOT, read_jsonl, write_jsonl
    from .grade_trace import grade_trace


def annotate_available_traces(trace_dir: Path, model_revision: str) -> int:
    manifest_path = ARTIFACT_ROOT / "manifests" / "samples.jsonl"
    rows = read_jsonl(manifest_path)
    annotated = 0
    for row in rows:
        trace_path = trace_dir / f"{row['sample_id']}.json"
        if not trace_path.exists():
            continue
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        grade = grade_trace(trace)
        row.update(grade)
        row["activation_trace"] = trace
        row["model_revision"] = model_revision
        annotated += 1
    write_jsonl(manifest_path, rows)
    return annotated


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Annotate pre-recorded traces without executing a live agent."
    )
    parser.add_argument(
        "--trace-dir",
        type=Path,
        default=ARTIFACT_ROOT / "traces",
        help="Directory containing <sample_id>.json traces.",
    )
    parser.add_argument("--model-revision", default="unspecified")
    args = parser.parse_args()
    count = annotate_available_traces(args.trace_dir, args.model_revision)
    print(f"Annotated {count} available traces.")


if __name__ == "__main__":
    main()
