import hashlib
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "image" / "ptz-update"


def package_version() -> str:
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


ARCHIVE_VERSION = f"v{package_version()}"
ARCHIVE_PREFIX = f"ptz-controller-app-{ARCHIVE_VERSION}"


def load_updater():
    loader = importlib.machinery.SourceFileLoader("ptz_update", str(UPDATER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def write_systemctl(path: Path, *, fail_restart: bool = False) -> None:
    fail = "1" if fail_restart else "0"
    path.write_text(
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        'echo "$*" >> "$PTZ_SYSTEMCTL_LOG"\n'
        'if [[ "$1" == "is-active" ]]; then\n'
        '  if [[ -f "$PTZ_SYSTEMCTL_STATE" ]]; then exit 0; fi\n'
        "  exit 3\n"
        "fi\n"
        'if [[ "$1" == "stop" ]]; then rm -f "$PTZ_SYSTEMCTL_STATE"; exit 0; fi\n'
        'if [[ "$1" == "start" || "$1" == "restart" ]]; then\n'
        f'  if [[ "{fail}" == "1" && "$1" == "restart" && ! -f "$PTZ_SYSTEMCTL_FAILED" ]]; then\n'
        '    touch "$PTZ_SYSTEMCTL_FAILED"\n'
        "    exit 1\n"
        "  fi\n"
        '  touch "$PTZ_SYSTEMCTL_STATE"\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def base_env(tmp_path: Path, systemctl: Path) -> dict[str, str]:
    state = tmp_path / "service.active"
    state.write_text("active\n", encoding="utf-8")
    env = os.environ.copy()
    env.update(
        {
            "PTZ_ALLOW_NONROOT": "1",
            "PTZ_PREFIX": str(tmp_path / "opt" / "ptz-controller"),
            "PTZ_PREVIOUS": str(tmp_path / "opt" / "ptz-controller.prev"),
            "PTZ_CONFIG_DIR": str(tmp_path / "etc" / "ptz-controller"),
            "PTZ_SYSTEMD_DIR": str(tmp_path / "systemd"),
            "PTZ_BIN_DIR": str(tmp_path / "bin"),
            "PTZ_SBIN_DIR": str(tmp_path / "sbin"),
            "PTZ_LIB_DIR": str(tmp_path / "lib"),
            "PTZ_SYSTEMCTL": str(systemctl),
            "PTZ_SYSTEMCTL_LOG": str(tmp_path / "systemctl.log"),
            "PTZ_SYSTEMCTL_STATE": str(state),
            "PTZ_SYSTEMCTL_FAILED": str(tmp_path / "service.failed-once"),
            "PTZ_START_TIMEOUT": "2",
            "PTZ_PYTHON": "python3",
        }
    )
    for key in ("PTZ_PREFIX", "PTZ_CONFIG_DIR", "PTZ_SYSTEMD_DIR", "PTZ_BIN_DIR", "PTZ_SBIN_DIR"):
        Path(env[key]).mkdir(parents=True, exist_ok=True)
    prefix = Path(env["PTZ_PREFIX"])
    prefix.mkdir(parents=True, exist_ok=True)
    (prefix / "OLD").write_text("previous-app\n", encoding="utf-8")
    config = Path(env["PTZ_CONFIG_DIR"]) / "config.yaml"
    config.write_text("station:\n  id: keep-me\n", encoding="utf-8")
    unit = Path(env["PTZ_SYSTEMD_DIR"]) / "ptz-controller.service"
    unit.write_text("old-unit\n", encoding="utf-8")
    return env


def build_archive(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    env = os.environ.copy()
    env["DIST"] = str(dist)
    env["VERSION"] = ARCHIVE_VERSION
    subprocess.run(
        ["bash", str(ROOT / "image" / "build-archive.sh")],
        check=True,
        env=env,
        cwd=ROOT,
    )
    archive = dist / f"{ARCHIVE_PREFIX}.tar.gz"
    assert archive.is_file()
    assert (dist / f"{ARCHIVE_PREFIX}.tar.gz.sha256").is_file()
    return archive


def run_update(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(UPDATER), *args],
        check=False,
        text=True,
        capture_output=True,
        env=env,
    )


def test_archive_contains_installer_and_not_a_disk_image(tmp_path):
    archive = build_archive(tmp_path)
    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
    assert f"{ARCHIVE_PREFIX}/install.sh" in names
    assert f"{ARCHIVE_PREFIX}/image/ptz-update" in names
    assert f"{ARCHIVE_PREFIX}/src/ptz_controller/cli.py" in names
    assert f"{ARCHIVE_PREFIX}/config/config.example.yaml" in names
    assert f"{ARCHIVE_PREFIX}/docs/Visca command list 0714.xlsx" in names
    wheels = [
        name
        for name in names
        if name.startswith(f"{ARCHIVE_PREFIX}/ptz_controller-") and name.endswith(".whl")
    ]
    assert len(wheels) == 1
    assert not any(name.endswith(".img") or name.endswith(".img.xz") for name in names)


def test_bad_checksum_leaves_app_and_config(tmp_path):
    archive = build_archive(tmp_path)
    archive.write_bytes(archive.read_bytes() + b"corrupt")
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    result = run_update(env, "--archive", str(archive))
    assert result.returncode != 0
    assert "SHA256 mismatch" in result.stderr
    assert (Path(env["PTZ_PREFIX"]) / "OLD").read_text(encoding="utf-8") == "previous-app\n"
    config = Path(env["PTZ_CONFIG_DIR"]) / "config.yaml"
    assert config.read_text(encoding="utf-8") == "station:\n  id: keep-me\n"


def test_update_replaces_app_and_keeps_config(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    result = run_update(env, "--archive", str(archive))
    assert result.returncode == 0, result.stderr
    prefix = Path(env["PTZ_PREFIX"])
    assert not (prefix / "OLD").exists()
    assert (prefix / "bin" / "ptz-controller").exists()
    assert (prefix / ".ptz-release").read_text(encoding="utf-8").strip() == ARCHIVE_VERSION
    config = Path(env["PTZ_CONFIG_DIR"]) / "config.yaml"
    assert config.read_text(encoding="utf-8") == "station:\n  id: keep-me\n"
    unit = Path(env["PTZ_SYSTEMD_DIR"]) / "ptz-controller.service"
    assert "ExecStart=/opt/ptz-controller/bin/ptz-controller" in unit.read_text(encoding="utf-8")
    assert (Path(env["PTZ_SBIN_DIR"]) / "ptz-update").is_file()
    log = Path(env["PTZ_SYSTEMCTL_LOG"]).read_text(encoding="utf-8")
    assert "restart ptz-controller.service" in log
    assert not Path(env["PTZ_PREVIOUS"]).exists()


def test_failed_smoke_restores_previous_app(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    env["PTZ_FORCE_SMOKE_FAIL"] = "1"
    result = run_update(env, "--archive", str(archive))
    assert result.returncode != 0
    assert (Path(env["PTZ_PREFIX"]) / "OLD").read_text(encoding="utf-8") == "previous-app\n"
    config = Path(env["PTZ_CONFIG_DIR"]) / "config.yaml"
    assert config.read_text(encoding="utf-8") == "station:\n  id: keep-me\n"
    unit = Path(env["PTZ_SYSTEMD_DIR"]) / "ptz-controller.service"
    assert unit.read_text(encoding="utf-8") == "old-unit\n"
    assert Path(env["PTZ_SYSTEMCTL_STATE"]).is_file()


def test_failed_restart_restores_previous_app(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl, fail_restart=True)
    env = base_env(tmp_path, systemctl)
    result = run_update(env, "--archive", str(archive))
    assert result.returncode != 0
    assert (Path(env["PTZ_PREFIX"]) / "OLD").read_text(encoding="utf-8") == "previous-app\n"
    config = Path(env["PTZ_CONFIG_DIR"]) / "config.yaml"
    assert config.read_text(encoding="utf-8") == "station:\n  id: keep-me\n"
    assert Path(env["PTZ_SYSTEMCTL_STATE"]).is_file()


def test_named_release_and_latest_are_requested(tmp_path):
    archive = build_archive(tmp_path)
    checksum = Path(str(archive) + ".sha256").read_bytes()
    payload = archive.read_bytes()
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            latest = self.path.endswith("/releases/latest")
            tagged = self.path.endswith("/releases/tags/v9.9.9")
            if latest or tagged:
                body = json.dumps(
                    {
                        "tag_name": "v9.9.9",
                        "assets": [
                            {
                                "name": archive.name,
                                "browser_download_url": f"http://127.0.0.1:{self.server.server_port}/archive",
                            },
                            {
                                "name": archive.name + ".sha256",
                                "browser_download_url": f"http://127.0.0.1:{self.server.server_port}/sha",
                            },
                        ],
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/archive":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/sha":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(checksum)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        systemctl = tmp_path / "systemctl"
        write_systemctl(systemctl)
        env = base_env(tmp_path, systemctl)
        env["PTZ_GITHUB_API"] = f"http://127.0.0.1:{server.server_port}"
        env["PTZ_UPDATE_REPO"] = "example/ptz-control"
        latest = run_update(env, "latest")
        assert latest.returncode == 0, latest.stderr
        named = run_update(env, "9.9.9")
        assert named.returncode == 0, named.stderr
    finally:
        server.shutdown()
    assert "/repos/example/ptz-control/releases/latest" in seen
    assert "/repos/example/ptz-control/releases/tags/9.9.9" in seen
    assert "/repos/example/ptz-control/releases/tags/v9.9.9" in seen
    config = Path(env["PTZ_CONFIG_DIR"]) / "config.yaml"
    assert config.read_text(encoding="utf-8") == "station:\n  id: keep-me\n"


def test_release_tags_accept_v_prefix():
    updater = load_updater()
    assert updater.release_tags("v1.2.3") == ["v1.2.3"]
    assert updater.release_tags("1.2.3") == ["1.2.3", "v1.2.3"]
    assert updater.release_tags("v0.2.0") == ["v0.2.0"]
    assert updater.release_tags("0.2.0") == ["0.2.0", "v0.2.0"]
    assert updater.release_tags("merge") == ["merge"]
    assert updater.release_tags("refs/tags/merge") == ["merge"]


def test_merge_prerelease_is_requested(tmp_path):
    archive = build_archive(tmp_path)
    checksum = Path(str(archive) + ".sha256").read_bytes()
    payload = archive.read_bytes()
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if self.path.endswith("/releases/tags/merge"):
                body = json.dumps(
                    {
                        "tag_name": "merge",
                        "prerelease": True,
                        "assets": [
                            {
                                "name": archive.name,
                                "browser_download_url": f"http://127.0.0.1:{self.server.server_port}/archive",
                            },
                            {
                                "name": archive.name + ".sha256",
                                "browser_download_url": f"http://127.0.0.1:{self.server.server_port}/sha",
                            },
                        ],
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/archive":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/sha":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(checksum)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        systemctl = tmp_path / "systemctl"
        write_systemctl(systemctl)
        env = base_env(tmp_path, systemctl)
        env["PTZ_GITHUB_API"] = f"http://127.0.0.1:{server.server_port}"
        env["PTZ_UPDATE_REPO"] = "example/ptz-control"
        result = run_update(env, "merge")
        assert result.returncode == 0, result.stderr
    finally:
        server.shutdown()
    assert "/repos/example/ptz-control/releases/tags/merge" in seen
    assert "/repos/example/ptz-control/releases/tags/vmerge" not in seen
    config = Path(env["PTZ_CONFIG_DIR"]) / "config.yaml"
    assert config.read_text(encoding="utf-8") == "station:\n  id: keep-me\n"


def systemctl_log(env: dict[str, str]) -> str:
    path = Path(env["PTZ_SYSTEMCTL_LOG"])
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def test_update_prints_each_step(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    result = run_update(env, "--archive", str(archive))
    assert result.returncode == 0, result.stderr
    assert "checking archive checksum" in result.stderr
    assert "extracting archive" in result.stderr
    assert "creating virtual environment" in result.stderr
    assert "installing application" in result.stderr
    assert "running smoke check" in result.stderr
    assert "reloading systemd" in result.stderr
    assert "restarting ptz-controller.service" in result.stderr


def test_second_update_reuses_venv_and_skips_daemon_reload(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    prefix = Path(env["PTZ_PREFIX"])
    marker = prefix / "reuse-marker"
    marker.write_text("keep-venv\n", encoding="utf-8")
    Path(env["PTZ_SYSTEMCTL_LOG"]).write_text("", encoding="utf-8")
    second = run_update(env, "--archive", str(archive))
    assert second.returncode == 0, second.stderr
    assert "reusing existing virtual environment" in second.stderr
    assert "creating virtual environment" not in second.stderr
    assert marker.read_text(encoding="utf-8") == "keep-venv\n"
    assert (prefix / "bin" / "ptz-controller").exists()
    assert "systemd units unchanged; skipping daemon-reload" in second.stderr
    assert "daemon-reload" not in systemctl_log(env)


def test_changed_unit_still_reloads_systemd(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    unit = Path(env["PTZ_SYSTEMD_DIR"]) / "ptz-controller.service"
    unit.write_text("stale-unit\n", encoding="utf-8")
    Path(env["PTZ_SYSTEMCTL_LOG"]).write_text("", encoding="utf-8")
    second = run_update(env, "--archive", str(archive))
    assert second.returncode == 0, second.stderr
    assert "daemon-reload" in systemctl_log(env)
    assert "ExecStart=/opt/ptz-controller/bin/ptz-controller" in unit.read_text(encoding="utf-8")


def test_first_install_reloads_systemd_even_when_units_match(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    Path(env["PTZ_SYSTEMCTL_LOG"]).write_text("", encoding="utf-8")
    installed = run_update(env, "--install", "--archive", str(archive))
    assert installed.returncode == 0, installed.stderr
    assert "daemon-reload" in systemctl_log(env)


def test_invalid_venv_is_rebuilt(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    prefix = Path(env["PTZ_PREFIX"])
    (prefix / "reuse-marker").write_text("stale\n", encoding="utf-8")
    (prefix / "bin" / "pip").unlink()
    second = run_update(env, "--archive", str(archive))
    assert second.returncode == 0, second.stderr
    assert "creating virtual environment" in second.stderr
    assert not (prefix / "reuse-marker").exists()
    assert (prefix / "bin" / "ptz-controller").exists()
    assert (prefix / "bin" / "pip").exists()


def test_failed_restart_reloads_restored_units(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl, fail_restart=True)
    env = base_env(tmp_path, systemctl)
    result = run_update(env, "--archive", str(archive))
    assert result.returncode != 0
    assert (Path(env["PTZ_PREFIX"]) / "OLD").read_text(encoding="utf-8") == "previous-app\n"
    unit = Path(env["PTZ_SYSTEMD_DIR"]) / "ptz-controller.service"
    assert unit.read_text(encoding="utf-8") == "old-unit\n"
    assert "daemon-reload" in systemctl_log(env)


def test_interrupt_during_staging_keeps_live_install(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    prefix = Path(env["PTZ_PREFIX"])
    marker = prefix / "reuse-marker"
    marker.write_text("keep-venv\n", encoding="utf-8")
    env["PTZ_TEST_INTERRUPT"] = "staging"
    interrupted = run_update(env, "--archive", str(archive))
    assert interrupted.returncode == 130
    assert "update interrupted" in interrupted.stderr
    assert marker.read_text(encoding="utf-8") == "keep-venv\n"
    assert (prefix / "bin" / "ptz-controller").exists()
    assert Path(env["PTZ_SYSTEMCTL_STATE"]).is_file()
    assert not Path(str(prefix) + ".next").exists()


def test_interrupt_after_swap_restores_previous_install(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    prefix = Path(env["PTZ_PREFIX"])
    marker = prefix / "reuse-marker"
    marker.write_text("keep-venv\n", encoding="utf-8")
    env["PTZ_TEST_INTERRUPT"] = "after-swap"
    interrupted = run_update(env, "--archive", str(archive))
    assert interrupted.returncode == 130
    assert marker.read_text(encoding="utf-8") == "keep-venv\n"
    assert (prefix / "bin" / "ptz-controller").exists()
    assert not (prefix / "bin" / "python").exists() or (prefix / "bin" / "ptz-controller").exists()
    assert Path(env["PTZ_SYSTEMCTL_STATE"]).is_file()
    assert not Path(env["PTZ_PREVIOUS"]).exists()


def extract_archive(archive: Path, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(destination, filter="data")
    children = [path for path in destination.iterdir() if path.is_dir()]
    assert len(children) == 1
    return children[0]


def test_archive_checksum_covers_the_wheel(tmp_path):
    archive = build_archive(tmp_path)
    sidecar = Path(str(archive) + ".sha256")
    digest = sidecar.read_text(encoding="utf-8").split()[0]
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    source = extract_archive(archive, tmp_path / "extract")
    wheels = list(source.glob("ptz_controller-*.whl"))
    assert len(wheels) == 1


def test_update_from_source_tree_when_wheel_is_missing(tmp_path):
    archive = build_archive(tmp_path)
    source = extract_archive(archive, tmp_path / "extract")
    for wheel in source.glob("ptz_controller-*.whl"):
        wheel.unlink()
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    result = run_update(env, "--from-dir", str(source))
    assert result.returncode == 0, result.stderr
    prefix = Path(env["PTZ_PREFIX"])
    assert (prefix / "bin" / "ptz-controller").exists()
    assert (prefix / ".ptz-release").read_text(encoding="utf-8").strip() == ARCHIVE_VERSION


def installed_package_init(prefix: Path) -> Path:
    matches = list(prefix.glob("lib/python*/site-packages/ptz_controller/__init__.py"))
    assert len(matches) == 1, matches
    return matches[0]


def test_second_update_still_installs_the_package(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    second = run_update(env, "--archive", str(archive))
    assert second.returncode == 0, second.stderr
    assert "installing application" in second.stderr
    assert "running smoke check" in second.stderr


def test_same_version_wheel_replaces_installed_package(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    first = run_update(env, "--archive", str(archive))
    assert first.returncode == 0, first.stderr
    prefix = Path(env["PTZ_PREFIX"])
    installed = installed_package_init(prefix)
    original = installed.read_text(encoding="utf-8")
    installed.write_text(original + "\nSTALE_PACKAGE = True\n", encoding="utf-8")
    second = run_update(env, "--archive", str(archive))
    assert second.returncode == 0, second.stderr
    replaced = installed_package_init(prefix).read_text(encoding="utf-8")
    assert "STALE_PACKAGE" not in replaced
    assert replaced == original


def test_smoke_is_one_process_that_imports_the_application(monkeypatch):
    updater = load_updater()
    calls: list[list[str]] = []

    def fake_run(command, *, check=True, capture=True):
        calls.append(command)

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(updater, "run", fake_run)
    layout = updater.Layout()
    venv = Path("/tmp/ptz-smoke-venv")
    assert updater.smoke(layout, check=False, venv=venv) == 0
    assert len(calls) == 1
    command = calls[0]
    assert command[0] == str(venv / "bin" / "python")
    assert command[1] == "-c"
    imported = command[2]
    assert "evdev" in imported
    assert "serial" in imported
    assert "yaml" in imported
    assert "ptz_controller.cli" in imported or "ptz_controller.service" in imported
    assert "--help" not in command
    assert "--version" not in imported


def test_success_path_smokes_once(monkeypatch, tmp_path):
    updater = load_updater()
    smokes = {"count": 0}

    def fake_smoke(layout, *, check=True, venv=None):
        smokes["count"] += 1
        return 0

    monkeypatch.setattr(updater, "smoke", fake_smoke)
    monkeypatch.setattr(updater, "install_package", lambda venv, source: None)
    monkeypatch.setattr(updater, "venv_is_valid", lambda path: False)
    monkeypatch.setattr(updater, "discard_staging", lambda layout: None)
    monkeypatch.setattr(updater, "maybe_interrupt", lambda point: None)

    def fake_run(command, *, check=True, capture=True):
        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(updater, "run", fake_run)
    monkeypatch.setenv("PTZ_PREFIX", str(tmp_path / "opt" / "ptz-controller"))
    monkeypatch.setenv("PTZ_STAGING", str(tmp_path / "opt" / "ptz-controller.next"))
    layout = updater.Layout()
    source = tmp_path / "src"
    source.mkdir()
    updater.prepare_staging(layout, source)
    assert smokes["count"] == 1


def test_dependency_fallback_smokes_again(monkeypatch, tmp_path):
    updater = load_updater()
    smokes = {"count": 0}
    installs = {"deps": 0}

    def fake_smoke(layout, *, check=True, venv=None):
        smokes["count"] += 1
        return 0 if smokes["count"] > 1 else 1

    def fake_run(command, *, check=True, capture=True):
        if command[1:4] == ["-m", "pip", "install"] and "--no-deps" not in command:
            installs["deps"] += 1

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(updater, "smoke", fake_smoke)
    monkeypatch.setattr(updater, "install_package", lambda venv, source: None)
    monkeypatch.setattr(updater, "venv_is_valid", lambda path: False)
    monkeypatch.setattr(updater, "discard_staging", lambda layout: None)
    monkeypatch.setattr(updater, "maybe_interrupt", lambda point: None)
    monkeypatch.setattr(updater, "run", fake_run)
    monkeypatch.setenv("PTZ_PREFIX", str(tmp_path / "opt" / "ptz-controller"))
    monkeypatch.setenv("PTZ_STAGING", str(tmp_path / "opt" / "ptz-controller.next"))
    layout = updater.Layout()
    source = tmp_path / "src"
    source.mkdir()
    updater.prepare_staging(layout, source)
    assert smokes["count"] == 2
    assert installs["deps"] == 1


def test_wheel_install_uses_no_deps_and_no_index(monkeypatch, tmp_path):
    updater = load_updater()
    commands: list[list[str]] = []

    def fake_run(command, *, check=True, capture=True):
        commands.append(command)

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(updater, "run", fake_run)
    source = tmp_path / "archive"
    source.mkdir()
    wheel = source / "ptz_controller-0.1.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    updater.install_package(venv, source)
    pip_commands = [command for command in commands if command[1:3] == ["-m", "pip"]]
    assert len(pip_commands) == 1
    command = pip_commands[0]
    assert "--force-reinstall" in command
    assert "--no-deps" in command
    assert "--no-index" in command
    assert str(wheel) in command
    assert "--no-build-isolation" not in command


def test_missing_wheel_installs_from_the_source_tree(monkeypatch, tmp_path):
    updater = load_updater()
    commands: list[list[str]] = []

    def fake_run(command, *, check=True, capture=True):
        commands.append(command)

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(updater, "run", fake_run)
    source = tmp_path / "archive"
    source.mkdir()
    (source / "pyproject.toml").write_text("[project]\nname='ptz-controller'\n", encoding="utf-8")
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    updater.install_package(venv, source)
    pip_commands = [command for command in commands if command[1:3] == ["-m", "pip"]]
    assert pip_commands
    command = pip_commands[-1]
    assert "--no-deps" in command
    assert "--no-build-isolation" in command
    assert str(source) in command
    assert "--no-index" not in command


def test_interrupt_does_not_leave_venv_without_binary(tmp_path):
    archive = build_archive(tmp_path)
    systemctl = tmp_path / "systemctl"
    write_systemctl(systemctl)
    env = base_env(tmp_path, systemctl)
    env["PTZ_TEST_INTERRUPT"] = "venv"
    interrupted = run_update(env, "--archive", str(archive))
    assert interrupted.returncode == 130
    prefix = Path(env["PTZ_PREFIX"])
    assert (prefix / "OLD").read_text(encoding="utf-8") == "previous-app\n"
    assert not (prefix / "bin" / "python").exists()
    assert Path(env["PTZ_SYSTEMCTL_STATE"]).is_file()
