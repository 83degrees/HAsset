"""Generate the identity baked into an image from its original App inputs."""

import hashlib
import json
from pathlib import Path
import platform
import re
import sys


def build_identity(source: Path) -> dict[str, str]:
    version = re.search(
        r'^version: "([0-9][0-9A-Za-z.+-]*)"$',
        (source / "config.yaml").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if version is None:
        raise ValueError("Invalid version in HAsset App manifest")

    paths = sorted(
        entry.relative_to(source).as_posix()
        for entry in source.rglob("*")
        if entry.is_file()
    )
    digest = hashlib.sha256()
    for name in paths:
        file_digest = hashlib.sha256((source / name).read_bytes()).hexdigest()
        digest.update(f"{file_digest}  {name}\n".encode("utf-8"))

    architecture = {"x86_64": "amd64", "aarch64": "aarch64"}[platform.machine()]
    return {
        "version": version.group(1),
        "input_digest": digest.hexdigest(),
        "architecture": architecture,
    }


if __name__ == "__main__":
    source, output = map(Path, sys.argv[1:])
    output.write_text(json.dumps(build_identity(source)) + "\n", encoding="utf-8")
