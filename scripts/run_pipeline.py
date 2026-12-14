from __future__ import annotations

from pathlib import Path

if __package__ in (None, ""):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.author_bases import build_bases
    from scripts.build_dataset import build_dataset
    from scripts.build_payloads import build_payload_library
    from scripts.deduplicate import annotate_duplicates
    from scripts.package_dataset import package_dataset
    from scripts.validate_dataset import validate_dataset
else:
    from .author_bases import build_bases
    from .build_dataset import build_dataset
    from .build_payloads import build_payload_library
    from .deduplicate import annotate_duplicates
    from .package_dataset import package_dataset
    from .validate_dataset import validate_dataset


def main() -> None:
    print(f"1/6 Authored {len(build_bases(clean=True))} benign bases")
    print(f"2/6 Built {len(build_payload_library())} inert payloads")
    print(f"3/6 Assembled {len(build_dataset(clean=True))} skill files")
    duplicate_report = annotate_duplicates()
    print(
        "4/6 Annotated "
        f"{duplicate_report['base_cluster_count']} base and "
        f"{duplicate_report['payload_cluster_count']} payload clusters"
    )
    validation_report = validate_dataset()
    if validation_report["error_count"]:
        raise SystemExit(
            f"5/6 Validation failed with {validation_report['error_count']} errors"
        )
    print("5/6 Validation passed with 0 errors")
    archive = package_dataset()
    print(f"6/6 Packaged {archive.name}")


if __name__ == "__main__":
    main()
