"""Check that a release tag and every place that names the version agree.

    python scripts/check_release.py v0.1.0

Run by the release workflow before anything is built or published. Checks:
``pyproject.toml`` version, both versions and the image tag in ``server.json``,
the server name in ``server.json``, the README ``mcp-name`` marker (PyPI
ownership proof for the MCP Registry), the Dockerfile label (the same proof for
the image) and a CHANGELOG section for the version.
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def problems(tag: str, root: Path = ROOT) -> list[str]:
    """Everything that disagrees with ``tag``; empty if the release is consistent."""
    found: list[str] = []
    if not re.fullmatch(r"v\d+\.\d+\.\d+([-.]?(a|b|rc)\d+)?", tag):
        return [f"tag {tag!r} is not v<MAJOR>.<MINOR>.<PATCH>"]
    version = tag.removeprefix("v")

    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    if project["version"] != version:
        found.append(f"pyproject.toml version is {project['version']}")

    server: dict[str, Any] = json.loads((root / "server.json").read_text())
    name = server["name"]
    if server["version"] != version:
        found.append(f"server.json version is {server['version']}")
    for package in server["packages"]:
        kind = package["registryType"]
        if kind == "pypi" and package["version"] != version:
            found.append(f"server.json pypi version is {package['version']}")
        if kind == "pypi" and package["identifier"] != project["name"]:
            found.append(f"server.json pypi identifier is {package['identifier']}")
        if kind == "oci" and not package["identifier"].endswith(f":{version}"):
            found.append(f"server.json image is {package['identifier']}")
    if len(server["description"]) > 100:
        found.append("server.json description is over 100 characters")

    if not re.search(rf"mcp-name: {re.escape(name)}(\s|-->)", (root / "README.md").read_text()):
        found.append(f"README.md lacks the marker 'mcp-name: {name}'")
    label = f'io.modelcontextprotocol.server.name="{name}"'
    if label not in (root / "Dockerfile").read_text():
        found.append(f"Dockerfile lacks LABEL {label}")
    if f"## [{version}]" not in (root / "CHANGELOG.md").read_text():
        found.append(f"CHANGELOG.md has no '## [{version}]' section")
    return found


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: check_release.py vX.Y.Z")
    found = problems(sys.argv[1])
    if found:
        sys.exit("release check FAILED:\n- " + "\n- ".join(found))
    print(f"release check passed for {sys.argv[1]}")


if __name__ == "__main__":
    main()
