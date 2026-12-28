import importlib.machinery
import importlib.util
import os
import subprocess
import tarfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "image" / "package-version.py"


def load_helper():
    loader = importlib.machinery.SourceFileLoader("ptz_package_version", str(HELPER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def package_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def write_tree(root: Path, version: str, init_version: str | None = None) -> None:
    (root / "src" / "ptz_controller").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "ptz-controller"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    reported = version if init_version is None else init_version
    (root / "src" / "ptz_controller" / "__init__.py").write_text(
        f'"""Headless PTZ joystick controller."""\n\n__version__ = "{reported}"\n',
        encoding="utf-8",
    )


def build_archive(tmp_path: Path, version: str | None) -> Path:
    dist = tmp_path / "dist"
    env = os.environ.copy()
    env["DIST"] = str(dist)
    if version is None:
        env.pop("VERSION", None)
        env.pop("GITHUB_REF_TYPE", None)
        env.pop("GITHUB_REF_NAME", None)
    else:
        env["VERSION"] = version
    subprocess.run(
        ["bash", str(ROOT / "image" / "build-archive.sh")],
        check=True,
        env=env,
        cwd=ROOT,
    )
    archives = list(dist.glob("ptz-controller-app-*.tar.gz"))
    assert len(archives) == 1
    return archives[0]


def archive_versions(archive: Path) -> tuple[str, str, str]:
    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
        pyproject_name = next(name for name in names if name.endswith("/pyproject.toml"))
        pyproject = tar.extractfile(pyproject_name)
        init = tar.extractfile(
            next(name for name in names if name.endswith("/src/ptz_controller/__init__.py"))
        )
        stamp = tar.extractfile(next(name for name in names if name.endswith("/VERSION")))
        assert pyproject is not None and init is not None and stamp is not None
        project_version = tomllib.loads(pyproject.read().decode())["project"]["version"]
        init_text = init.read().decode()
        version_file = stamp.read().decode().strip()
    init_version = next(
        line.split("=", 1)[1].strip().strip('"')
        for line in init_text.splitlines()
        if line.startswith("__version__")
    )
    return str(project_version), init_version, version_file


def test_committed_versions_match_and_are_plain():
    helper = load_helper()
    version = helper.committed_version(ROOT)
    assert version == package_version()
    assert helper.PLAIN_VERSION.fullmatch(version)


def test_release_tag_must_match_package_version(tmp_path):
    helper = load_helper()
    write_tree(tmp_path, "1.2.3")
    assert helper.check_release(tmp_path, "v1.2.3") == "1.2.3"
    with pytest.raises(helper.VersionError, match="does not match release tag"):
        helper.check_release(tmp_path, "v1.2.4")


def test_mismatched_source_versions_are_rejected(tmp_path):
    helper = load_helper()
    write_tree(tmp_path, "1.2.3", init_version="1.2.4")
    with pytest.raises(helper.VersionError, match="package version mismatch"):
        helper.committed_version(tmp_path)


def test_non_release_markers():
    helper = load_helper()
    assert helper.non_release_marker("") == "dev"
    assert helper.non_release_marker("0.3.0") == "dev"
    assert helper.non_release_marker("merge-c48465ac98d76272ad30683986067fd2ca2e4dd6") == (
        "merge.c48465ac98d7"
    )


def test_stamp_non_release_rewrites_both_version_fields(tmp_path):
    helper = load_helper()
    write_tree(tmp_path, "1.2.3")
    stamped = helper.stamp_non_release(tmp_path, "dev")
    assert stamped == "1.2.3+dev"
    assert helper.read_pyproject_version(tmp_path) == "1.2.3+dev"
    assert helper.read_init_version(tmp_path) == "1.2.3+dev"


def test_release_archive_keeps_the_plain_package_version(tmp_path):
    version = package_version()
    archive = build_archive(tmp_path, f"v{version}")
    project_version, init_version, version_file = archive_versions(archive)
    assert project_version == version
    assert init_version == version
    assert version_file == f"v{version}"
    assert "+" not in project_version


def test_mismatched_release_archive_is_refused(tmp_path):
    dist = tmp_path / "dist"
    env = os.environ.copy()
    env["DIST"] = str(dist)
    env["VERSION"] = "v9.9.9"
    result = subprocess.run(
        ["bash", str(ROOT / "image" / "build-archive.sh")],
        check=False,
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "does not match release tag v9.9.9" in result.stderr
    assert not list(dist.glob("*.tar.gz"))


def test_merge_archive_does_not_report_the_plain_release_version(tmp_path):
    version = package_version()
    archive = build_archive(tmp_path, "merge-c48465ac98d76272ad30683986067fd2ca2e4dd6")
    project_version, init_version, version_file = archive_versions(archive)
    assert project_version == f"{version}+merge.c48465ac98d7"
    assert init_version == project_version
    assert version_file == "merge-c48465ac98d76272ad30683986067fd2ca2e4dd6"
    assert project_version != version


def test_development_archive_does_not_report_the_plain_release_version(tmp_path):
    version = package_version()
    archive = build_archive(tmp_path, None)
    project_version, init_version, version_file = archive_versions(archive)
    assert project_version == f"{version}+dev"
    assert init_version == project_version
    assert version_file == f"{version}+dev"
