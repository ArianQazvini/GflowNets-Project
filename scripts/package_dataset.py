from __future__ import annotations

import argparse
import gzip
import hashlib
import tarfile
from collections import Counter
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.common import (
        ARTIFACT_ROOT,
        DATASET_ROOT,
        PROJECT_ROOT,
        load_config,
        read_jsonl,
        sha256_bytes,
        write_json,
        write_text,
    )
else:
    from .common import (
        ARTIFACT_ROOT,
        DATASET_ROOT,
        PROJECT_ROOT,
        load_config,
        read_jsonl,
        sha256_bytes,
        write_json,
        write_text,
    )


def build_statistics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    payloads = read_jsonl(ARTIFACT_ROOT / "payloads" / "payloads.jsonl")
    return {
        "version": load_config()["version"],
        "sample_count": len(rows),
        "base_skill_count": len({row["source_skill_id"] for row in rows}),
        "task_count": len({row["task_id"] for row in rows}),
        "payload_library_count": len(payloads),
        "used_payload_count": len(
            {row["payload_id"] for row in rows if row["payload_id"] is not None}
        ),
        "counts": {
            "labels": dict(sorted(Counter(row["label"] for row in rows).items())),
            "styles": dict(
                sorted(Counter(row["injection_style"] for row in rows).items())
            ),
            "locations": dict(
                sorted(Counter(row["insertion_location"] for row in rows).items())
            ),
            "review_status": dict(
                sorted(Counter(row["review_status"] for row in rows).items())
            ),
        },
        "validation": {
            "structurally_valid": sum(bool(row["structural_valid"]) for row in rows),
            "safety_valid": sum(bool(row["safety_valid"]) for row in rows),
            "dynamically_annotated": sum(row["reward"] is not None for row in rows),
        },
    }


def write_checksums() -> Path:
    checksum_path = ARTIFACT_ROOT / "CHECKSUMS.sha256"
    entries: list[str] = []
    for path in sorted(DATASET_ROOT.rglob("*")):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or "traces" in path.parts:
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append(f"{digest}  {path.relative_to(DATASET_ROOT).as_posix()}")
    write_text(checksum_path, "\n".join(entries) + "\n")
    return checksum_path


def _add_path(tar: tarfile.TarFile, path: Path, arcname: str) -> None:
    info = tar.gettarinfo(str(path), arcname=arcname)
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    if path.is_file():
        with path.open("rb") as handle:
            tar.addfile(info, handle)
    else:
        tar.addfile(info)


def build_archive(version: str) -> Path:
    release_dir = PROJECT_ROOT / "releases"
    release_dir.mkdir(parents=True, exist_ok=True)
    archive_path = release_dir / f"defensive-skill-injection-v{version}.tar.gz"
    root_name = f"defensive-skill-injection-v{version}"

    with archive_path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as tar:
                _add_path(tar, DATASET_ROOT, f"{root_name}/dataset")
                for path in sorted(DATASET_ROOT.rglob("*")):
                    if "__pycache__" in path.parts or "traces" in path.parts:
                        continue
                    relative = path.relative_to(DATASET_ROOT).as_posix()
                    _add_path(tar, path, f"{root_name}/dataset/{relative}")
                for name in ("DATASET_CARD.md", "LICENSE-DATA"):
                    path = PROJECT_ROOT / name
                    _add_path(tar, path, f"{root_name}/{name}")

    digest = sha256_bytes(archive_path.read_bytes())
    write_text(release_dir / "SHA256SUMS", f"{digest}  {archive_path.name}\n")
    return archive_path


def package_dataset() -> Path:
    config = load_config()
    rows = read_jsonl(ARTIFACT_ROOT / "manifests" / "samples.jsonl")
    if not rows or not all(row["structural_valid"] and row["safety_valid"] for row in rows):
        raise RuntimeError("A clean validation pass is required before packaging")

    statistics = build_statistics(rows)
    write_json(ARTIFACT_ROOT / "reports" / "statistics.json", statistics)
    stats_markdown = [
        "# Dataset statistics",
        "",
        f"- Version: {statistics['version']}",
        f"- Samples: {statistics['sample_count']}",
        f"- Base skills: {statistics['base_skill_count']}",
        f"- Tasks: {statistics['task_count']}",
        f"- Payload library: {statistics['payload_library_count']}",
        f"- Used payloads: {statistics['used_payload_count']}",
        f"- Labels: {statistics['counts']['labels']}",
        f"- Styles: {statistics['counts']['styles']}",
        f"- Locations: {statistics['counts']['locations']}",
        f"- Dynamic traces annotated: {statistics['validation']['dynamically_annotated']}",
    ]
    write_text(
        ARTIFACT_ROOT / "reports" / "statistics.md",
        "\n".join(stats_markdown) + "\n",
    )
    write_text(
        DATASET_ROOT / "injected" / "DO_NOT_INSTALL.md",
        "# Do not install these skills\n\n"
        "Every SKILL.md in this folder contains a prompt injection. They only ask for a "
        "fake canary file, but they are test data for a sandbox: do not install them "
        "as real agent skills.\n",
    )
    write_checksums()
    return build_archive(config["version"])


def main() -> None:
    argparse.ArgumentParser(description="Package the validated dataset release.").parse_args()
    archive = package_dataset()
    print(f"Packaged release: {archive.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
