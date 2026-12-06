"""Compare image metadata with independently hashed Git blobs."""

import hashlib
import json
import subprocess
import sys


def git(*args: str) -> bytes:
    return subprocess.check_output(("git", *args))


def main() -> None:
    package, architecture = sys.argv[1:]
    metadata = json.load(sys.stdin)

    paths = git("ls-tree", "--name-only", "-r", "-z", f"HEAD:{package}")
    manifest = bytearray()
    for relative in sorted(paths.rstrip(b"\0").split(b"\0")):
        blob = git("show", f"HEAD:{package}/{relative.decode('utf-8')}")
        manifest.extend(hashlib.sha256(blob).hexdigest().encode("ascii"))
        manifest.extend(b"  " + relative + b"\n")

    expected_digest = hashlib.sha256(manifest).hexdigest()
    if metadata["input_digest"] != expected_digest:
        raise SystemExit("Image inputs differ from the Git App tree")

    config = git("show", f"HEAD:{package}/config.yaml").decode("utf-8")
    version_line = f'version: "{metadata["version"]}"'
    if version_line not in config.splitlines() or metadata["architecture"] != architecture:
        raise SystemExit("Image version or architecture differs from the build target")

    identity = {
        "head": git("rev-parse", "HEAD").decode().strip(),
        "tree": git("rev-parse", "HEAD^{tree}").decode().strip(),
        "app_tree": git("rev-parse", f"HEAD:{package}").decode().strip(),
    }
    print(json.dumps({**identity, **metadata}, sort_keys=True))


if __name__ == "__main__":
    main()
