"""Validate the build and initialize the database before listening."""

import json
from pathlib import Path
import re
import sys

from .database import DatabaseError, initialize, prepare_database_file

BUILD_PATH = Path("/opt/hasset/build.json")


def read_build() -> dict[str, str]:
    build = json.loads(BUILD_PATH.read_text(encoding="utf-8"))
    if not (
        isinstance(build, dict)
        and set(build) == {"version", "input_digest", "architecture"}
        and all(isinstance(value, str) for value in build.values())
        and re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", build["version"])
        and re.fullmatch(r"[0-9a-f]{64}", build["input_digest"])
        and build["architecture"] in ("amd64", "aarch64")
    ):
        raise ValueError("Invalid HAsset build identity")
    return build


def main() -> int:
    try:
        build = read_build()
    except (OSError, ValueError):
        print("HAsset could not verify its build identity", file=sys.stderr)
        return 1
    try:
        prepare_database_file()
        schema = initialize()
    except DatabaseError as error:
        print(f"HAsset startup stopped: {error}", file=sys.stderr)
        return 1

    print(
        f"HAsset {build['version']} ({build['architecture']}) "
        f"inputs sha256:{build['input_digest']}, schema {schema}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
