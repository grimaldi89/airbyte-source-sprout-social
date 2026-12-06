"""
Enforce the versioning rules in CONTRIBUTING.md on a pull request.

Usage:
    check_version.py <base git ref>

Rules:
1. dockerImageTag must be a semantic version (MAJOR.MINOR.PATCH).
2. It can never go down compared to the base branch.
3. If a file that changes the connector's behavior changed (manifest.yaml,
   components.py, metadata.yaml), the version must go up.
4. A new version must not have been released already (git tag v<version>).
5. The newest row of the changelog in the user docs must be the current version.

Exits with status 1 and prints GitHub Actions error annotations on failure.
"""

import re
import subprocess
import sys

CONNECTOR_DIR = "source-sprout-social"
METADATA = f"{CONNECTOR_DIR}/metadata.yaml"
DOC = "docs/integrations/sources/sprout-social.md"
# Files that are built into the image, so any change to them is a new connector version.
RUNTIME_FILES = {
    f"{CONNECTOR_DIR}/manifest.yaml",
    f"{CONNECTOR_DIR}/components.py",
    METADATA,
}
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")

failures = []


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def error(message, file=None):
    location = f" file={file}" if file else ""
    print(f"::error{location}::{message}")
    failures.append(message)


def version_in(metadata_text):
    match = re.search(r"^\s+dockerImageTag:\s*\"?([^\"\s]+)\"?\s*$", metadata_text, re.MULTILINE)
    return match.group(1) if match else None


def parse(version):
    match = SEMVER.match(version or "")
    return tuple(int(part) for part in match.groups()) if match else None


def main(base_ref):
    head_version = version_in(open(METADATA).read())
    try:
        base_version = version_in(git("show", f"{base_ref}:{METADATA}"))
    except subprocess.CalledProcessError:
        base_version = None  # the connector doesn't exist on the base branch yet

    print(f"Base version: {base_version}")
    print(f"Head version: {head_version}")

    head = parse(head_version)
    if head is None:
        error(f"dockerImageTag '{head_version}' is not a MAJOR.MINOR.PATCH version", METADATA)
        return

    changed = set(git("diff", "--name-only", f"{base_ref}...HEAD").split())
    runtime_changed = sorted(changed & RUNTIME_FILES)
    print("Runtime files changed: " + (", ".join(runtime_changed) or "none"))

    base = parse(base_version) if base_version else None
    if base is not None:
        if head < base:
            error(f"dockerImageTag went down from {base_version} to {head_version}", METADATA)
        elif runtime_changed and head == base:
            error(
                f"{', '.join(runtime_changed)} changed, so dockerImageTag must be bumped from {base_version}. "
                "See the versioning rules in CONTRIBUTING.md.",
                METADATA,
            )

    if head_version != base_version and git("tag", "--list", f"v{head_version}").strip():
        error(f"Version {head_version} was already released (tag v{head_version} exists). Pick a new version.", METADATA)

    rows = re.findall(r"^\|\s*(\d+\.\d+\.\d+)\s*\|", open(DOC).read(), re.MULTILINE)
    if not rows:
        error("The changelog has no version rows", DOC)
    elif rows[0] != head_version:
        error(f"The newest changelog row is {rows[0]}, expected {head_version}. Add a row at the top of the changelog.", DOC)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    main(sys.argv[1])
    if failures:
        sys.exit(1)
    print("Version check OK")
