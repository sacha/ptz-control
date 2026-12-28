#!/usr/bin/env python3
"""Read, check, and stamp the ptz-controller package version.

Committed source keeps a plain X.Y.Z version in pyproject.toml and
ptz_controller.__version__. A release tag vX.Y.Z must match that version.
Merge and other non-release builds stamp a local version so they do not
report the same plain version as a published release.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

PLAIN_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
RELEASE_TAG = re.compile(r"^v([0-9]+\.[0-9]+\.[0-9]+)$")
INIT_VERSION = re.compile(r'^__version__ = "([^"]+)"$', re.MULTILINE)
PROJECT_VERSION = re.compile(r'(?m)^version = "([^"]+)"$')
LOCAL_MARKER = re.compile(r"^[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*$")


class VersionError(Exception):
    """The package version is missing, mismatched, or not allowed."""


def read_pyproject_version(root: Path) -> str:
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    try:
        version = data["project"]["version"]
    except KeyError as exc:
        raise VersionError(f"{root / 'pyproject.toml'} has no project.version") from exc
    if not isinstance(version, str) or not version:
        raise VersionError(f"{root / 'pyproject.toml'} project.version is empty")
    return version


def read_init_version(root: Path) -> str:
    path = root / "src" / "ptz_controller" / "__init__.py"
    match = INIT_VERSION.search(path.read_text(encoding="utf-8"))
    if match is None:
        raise VersionError(f"{path} has no __version__ assignment")
    return match.group(1)


def committed_version(root: Path) -> str:
    pyproject_version = read_pyproject_version(root)
    init_version = read_init_version(root)
    if pyproject_version != init_version:
        raise VersionError(
            "package version mismatch: "
            f"pyproject.toml is {pyproject_version}, "
            f"ptz_controller.__version__ is {init_version}"
        )
    if PLAIN_VERSION.fullmatch(pyproject_version) is None:
        raise VersionError(
            f"committed package version must be plain X.Y.Z, not {pyproject_version}"
        )
    return pyproject_version


def release_version_from_tag(tag: str) -> str:
    match = RELEASE_TAG.fullmatch(tag.strip())
    if match is None:
        raise VersionError(f"release tag must be vX.Y.Z, not {tag}")
    return match.group(1)


def is_release_tag(tag: str) -> bool:
    return RELEASE_TAG.fullmatch(tag.strip()) is not None


def check_release(root: Path, tag: str) -> str:
    version = committed_version(root)
    expected = release_version_from_tag(tag)
    if version != expected:
        raise VersionError(
            f"package version {version} does not match release tag {tag}"
        )
    return version


def non_release_marker(version_label: str) -> str:
    label = version_label.strip()
    if label.startswith("merge-") and len(label) > len("merge-"):
        sha = re.sub(r"[^0-9A-Za-z]", "", label.removeprefix("merge-"))
        if not sha:
            return "merge"
        return f"merge.{sha[:12]}"
    if not label or PLAIN_VERSION.fullmatch(label) is not None:
        return "dev"
    cleaned = re.sub(r"[^0-9A-Za-z]+", ".", label).strip(".")
    if not cleaned or LOCAL_MARKER.fullmatch(cleaned) is None:
        return "dev"
    return cleaned


def stamped_version(base: str, marker: str) -> str:
    if PLAIN_VERSION.fullmatch(base) is None:
        raise VersionError(f"cannot stamp non-release version from {base}")
    if LOCAL_MARKER.fullmatch(marker) is None:
        raise VersionError(f"invalid non-release marker {marker}")
    return f"{base}+{marker}"


def write_version(root: Path, version: str) -> None:
    pyproject = root / "pyproject.toml"
    pyproject_text = pyproject.read_text(encoding="utf-8")
    updated_pyproject, pyproject_count = PROJECT_VERSION.subn(
        f'version = "{version}"', pyproject_text, count=1
    )
    if pyproject_count != 1:
        raise VersionError(f"{pyproject} has no project version line to stamp")
    pyproject.write_text(updated_pyproject, encoding="utf-8")

    init_path = root / "src" / "ptz_controller" / "__init__.py"
    init_text = init_path.read_text(encoding="utf-8")
    updated_init, init_count = INIT_VERSION.subn(
        f'__version__ = "{version}"', init_text, count=1
    )
    if init_count != 1:
        raise VersionError(f"{init_path} has no __version__ assignment to stamp")
    init_path.write_text(updated_init, encoding="utf-8")


def stamp_non_release(root: Path, marker: str) -> str:
    version = stamped_version(committed_version(root), marker)
    write_version(root, version)
    return version


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository or staged source tree",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="Require matching plain X.Y.Z versions")
    release = sub.add_parser(
        "check-release",
        help="Require the package version to match a vX.Y.Z release tag",
    )
    release.add_argument("--tag", required=True)
    stamp = sub.add_parser(
        "stamp-non-release",
        help="Rewrite the package version with a non-release local marker",
    )
    stamp.add_argument("--marker", required=True)
    marker = sub.add_parser(
        "non-release-marker",
        help="Print the local marker for a merge or development VERSION label",
    )
    marker.add_argument("--label", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "check":
            print(committed_version(args.root))
        elif args.command == "check-release":
            print(check_release(args.root, args.tag))
        elif args.command == "stamp-non-release":
            print(stamp_non_release(args.root, args.marker))
        elif args.command == "non-release-marker":
            print(non_release_marker(args.label))
        else:
            raise VersionError(f"unknown command {args.command}")
    except VersionError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
