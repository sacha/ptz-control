import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from ptz_controller.config import load_config, loads_config_mapping
from ptz_controller.joystick import joystick_choices
from ptz_controller.runtime import LiveState
from ptz_controller.serial_port import serial_port_choices
from ptz_controller.web import _handler

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


def _serve(live: LiveState):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(live))
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.2), daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


def _get(port: int, path: str = "/") -> tuple[bytes, str]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as response:
        return response.read(), response.headers.get_content_type()


def _page_assets(port: int) -> tuple[str, str, str]:
    page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
    css = urllib.request.urlopen(f"http://127.0.0.1:{port}/app.css").read().decode()
    script = urllib.request.urlopen(f"http://127.0.0.1:{port}/app.js").read().decode()
    return page, css, script


def test_debug_page_saves_yaml_and_center(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    live.set_axes({"pan": 400, "tilt": None, "zoom": None}, {"pan": 0.0, "tilt": 0.0, "zoom": 0.0})
    httpd, port = _serve(live)
    try:
        page, _css, script = _page_assets(port)
        assert "Calibrated" in page
        assert "Who owns the output" in page
        assert 'data-tab="joystick"' in page
        assert 'data-tab="serial"' in page
        assert 'id="tab-serial"' in page
        assert 'id="serial-limit"' in page
        assert "Joystick" in page
        serial = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial"))
        assert serial["owns_serial"] is True
        assert serial["events"] == []
        assert serial["limit"] == 50
        assert "Advanced: edit YAML" in page
        assert "Save config" in page
        assert "Backup configuration" in page
        assert "Restore configuration" in page
        assert 'id="backup-config"' in page
        assert 'id="restore-config"' in page
        assert 'id="restore-file"' in page
        assert 'id="config-form"' in page
        assert '"preset_save"' in page
        assert '"preset_actions": ["preset_clear", "preset_recall", "preset_store"]' in page
        assert '"pan_up"' in page
        assert '"step_actions"' in page
        assert '"zoom_down"' in page
        assert "coarse code" in script
        assert "fine code" in script
        assert "fine_code" in script
        assert "fine speed" in script
        assert "fine_speed" in script
        assert "Match by name" in script
        assert "/api/joysticks" in script
        assert "Scroll wheel Click" in page
        assert "Red button on the stick" in page
        assert "codeControl" in script
        assert "mappedPanelControl" in script
        assert "plain-code" in script
        assert "Stick ABS_X (blue indicator)" in page
        assert '"value": "ABS_X"' in page
        assert '"value": "304"' in page
        joysticks = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/joysticks"))
        assert "choices" in joysticks
        assert joysticks["panel"] is True
        state = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        assert state["joystick"]["panel"] is True
        assert state["joystick"]["labels"]["304"] == "Button 1"
        ports = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial-ports"))
        match = next(item for item in ports if item["path"] == "/dev/ttyUSB0")
        if match["available"] is False:
            assert "unavailable" in match["label"]
        state = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        assert state["selected_camera"] == "astra"
        assert state["owns_serial"] is True
        assert state["serial_port"] == 47000
        assert state["axes"]["pan"]["raw"] == 400
        original = path.read_text(encoding="utf-8")
        bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=b"joystick: [\n",
            method="PUT",
        )
        try:
            urllib.request.urlopen(bad)
            raise AssertionError("invalid config was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        assert path.read_text(encoding="utf-8") == original
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/center",
            data=json.dumps({"axis": "pan"}).encode(),
            method="POST",
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = path.read_text(encoding="utf-8")
        assert saved.startswith("# ptz-controller")
        assert "center: 400" in saved
        assert load_config(path).joystick.pan.center == 400
        assert live.get_config().joystick.pan.center == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_config_backup_download_and_restore(tmp_path):
    path = tmp_path / "config.yaml"
    original = EXAMPLE.read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config/backup") as response:
            backup = response.read().decode()
            disposition = response.headers.get("Content-Disposition", "")
            assert response.status == 200
            assert response.headers.get_content_type() == "text/yaml"
        assert "password:" not in backup
        assert "secret:" not in backup
        assert "change-me-web" not in backup
        assert "change-me-station" not in backup
        assert "repeat_hz: 10" in backup
        assert "attachment" in disposition
        assert "ptz-controller-config.yaml" in disposition
        changed = original.replace("repeat_hz: 10", "repeat_hz: 12")
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=changed.encode(),
            method="PUT",
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        assert "repeat_hz: 12" in path.read_text(encoding="utf-8")
        restore = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=backup.encode(),
            method="PUT",
        )
        with urllib.request.urlopen(restore) as response:
            assert response.status == 204
        restored = path.read_text(encoding="utf-8")
        assert restored == original
        assert load_config(path).web.password == "change-me-web"
        assert load_config(path).station is not None
        assert load_config(path).station.secret == "change-me-station"
        assert load_config(path).joystick.repeat_hz == 10
        bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=b"joystick: [\n",
            method="PUT",
        )
        try:
            urllib.request.urlopen(bad)
            raise AssertionError("invalid restore was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            assert exc.read().decode()
        assert path.read_text(encoding="utf-8") == original
        page, _css, script = _page_assets(port)
        assert "backupConfig" in script
        assert "restoreConfig" in script
        assert "/api/config/backup" in script
        assert "Backup configuration" in page
        assert "Could not restore" in script
        assert "msg-error" in script
        assert "msg-error" in _css
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_config_backup_downloads_invalid_file(tmp_path):
    path = tmp_path / "config.yaml"
    original = "joystick: [\nweb:\n  password: change-me-web\n"
    path.write_text(original, encoding="utf-8")
    live = LiveState(load_config(EXAMPLE), path, config_error="config is not valid YAML")
    httpd, port = _serve(live)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config/backup") as response:
            backup = response.read().decode()
            disposition = response.headers.get("Content-Disposition", "")
            assert response.status == 200
        assert "password:" not in backup
        assert "change-me-web" not in backup
        assert "joystick: [" in backup
        assert "attachment" in disposition
        assert path.read_text(encoding="utf-8") == original
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_save_writes_service_config(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert mapping["station"]["serial_owner"] == "pi-1"
        assert mapping["cameras"][0]["id"] == "astra"
        assert mapping["joystick"]["pan"]["fine_code"] is None
        assert mapping["joystick"]["fine_speed"] == 0.5
        mapping["joystick"]["fine_speed"] = 0.25
        mapping["joystick"]["pan"]["deadzone"] = 0.12
        mapping["joystick"]["pan"]["center"] = 512
        mapping["joystick"]["pan"]["code"] = "ABS_X"
        mapping["joystick"]["pan"]["fine_code"] = "ABS_RX"
        mapping["joystick"]["tilt"]["code"] = 1
        mapping["joystick"]["tilt"]["fine_code"] = "ABS_RY"
        mapping["station"]["id"] = "pi-2"
        mapping["station"]["serial_owner"] = "pi-1"
        mapping["default_camera"] = "cam2"
        mapping["serial"][0]["baud"] = 9600
        mapping["web"]["port"] = 8081
        mapping["companion"]["timeout_seconds"] = 3
        mapping["companion"]["actions"]["example"]["column"] = 4
        mapping["buttons"][0]["code"] = 288
        mapping["buttons"][0]["camera"] = "astra"
        original = path.read_text(encoding="utf-8")
        bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps({"joystick": []}).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(bad)
            raise AssertionError("invalid form config was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        assert path.read_text(encoding="utf-8") == original
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert saved.joystick.fine_speed == 0.25
        assert saved.joystick.pan.deadzone == 0.12
        assert saved.joystick.pan.center == 512
        assert saved.joystick.pan.code == 0
        assert saved.joystick.pan.fine_code == 3
        assert saved.joystick.tilt.code == 1
        assert saved.joystick.tilt.fine_code == 4
        assert saved.station is not None
        assert saved.station.id == "pi-2"
        assert saved.station.serial_owner == "pi-1"
        assert saved.default_camera == "cam2"
        assert saved.cameras[1].baud == 9600
        assert saved.serial_ports[0].baud == 9600
        assert "baud" not in mapping["cameras"][1]
        assert saved.web.port == 8081
        assert saved.companion.timeout_seconds == 3
        assert saved.companion.actions["example"].column == 4
        assert saved.buttons[0].code == 288
        assert saved.buttons[0].camera == "astra"
        assert live.get_config().default_camera == "cam2"
        assert live.get_config().joystick.pan.deadzone == 0.12
        assert live.get_config().joystick.fine_speed == 0.25
        reloaded = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert reloaded["joystick"]["fine_speed"] == 0.25
        assert reloaded["station"]["id"] == "pi-2"
        assert loads_config_mapping(path.read_text(encoding="utf-8"))["web"]["port"] == 8081
        yaml_text = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config").read().decode()
        assert "deadzone: 0.12" in yaml_text
        assert "serial_owner: pi-1" in yaml_text
        assert "baud: 9600" in yaml_text
        assert "password" not in yaml_text
        assert "secret" not in yaml_text
        assert saved.web.password == "change-me-web"
        assert saved.station.secret == "change-me-station"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_load_normalizes_legacy_camera_baud(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0.08, expo: 0.3}
  tilt: {code: null, deadzone: 0.08, expo: 0.3}
  zoom: {code: null, deadzone: 0.1, expo: 0.2}
cameras:
  - {id: cam2, protocol: pelco_d, address: 2, port: /dev/ttyUSB0, baud: 2400}
web:
  password: change-me-web
""",
        encoding="utf-8",
    )
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert mapping["serial"] == [{"port": "/dev/ttyUSB0", "baud": 2400}]
        assert "baud" not in mapping["cameras"][0]
        mapping["serial"][0]["baud"] = 9600
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert saved.cameras[0].baud == 9600
        assert saved.serial_ports[0].baud == 9600
        text = path.read_text(encoding="utf-8")
        assert "baud: 9600" in text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_serial_tab_limit_persists_and_keeps_latest_commands(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    for index in range(12):
        live.serial_monitor.note_tx("/dev/ttyUSB0", bytes.fromhex("ff010000000001"))
        live.serial_monitor.snapshot()[-1]["decoded"] = f"cmd-{index}"
    httpd, port = _serve(live)
    try:
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert 'id="tab-joystick"' in page
        assert 'id="tab-serial" class="tab-panel hidden"' in page
        assert 'id="tab-config" class="tab-panel hidden"' in page
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert mapping["web"]["serial_limit"] == 50
        serial = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial"))
        assert serial["limit"] == 50
        assert len(serial["events"]) == 12
        mapping["web"]["serial_limit"] = 10
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert saved.web.serial_limit == 10
        assert live.get_config().web.serial_limit == 10
        assert live.serial_monitor.limit == 10
        serial = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial"))
        assert serial["limit"] == 10
        assert len(serial["events"]) == 10
        assert serial["events"][0]["decoded"] == "cmd-2"
        assert serial["events"][-1]["decoded"] == "cmd-11"
        mapping["web"]["serial_limit"] = 20
        bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(bad)
            raise AssertionError("invalid serial limit was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        assert load_config(path).web.serial_limit == 10
        yaml_text = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config").read().decode()
        assert "serial_limit: 10" in yaml_text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_keeps_named_coarse_and_fine_codes(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: ABS_X, fine_code: ABS_RX, deadzone: 0.08, expo: 0.3}
  tilt: {code: ABS_Y, fine_code: ABS_RY, deadzone: 0.08, expo: 0.3}
  zoom: {code: ABS_Z, fine_code: ABS_RZ, deadzone: 0.1, expo: 0.2}
web:
  password: change-me-web
""",
        encoding="utf-8",
    )
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert mapping["joystick"]["pan"]["code"] == "ABS_X"
        assert mapping["joystick"]["pan"]["fine_code"] == "ABS_RX"
        assert mapping["joystick"]["tilt"]["fine_code"] == "ABS_RY"
        assert mapping["joystick"]["zoom"]["fine_code"] == "ABS_RZ"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_unplugged_configured_serial_port_stays_listed():
    choices = serial_port_choices(["/dev/serial/by-id/missing-adapter"])
    missing = next(item for item in choices if item["path"] == "/dev/serial/by-id/missing-adapter")
    assert missing["available"] is False
    assert "unavailable" in str(missing["label"])


def test_unplugged_configured_joystick_stays_in_form_choices_and_config(tmp_path):
    path = tmp_path / "config.yaml"
    missing = "/dev/input/by-id/usb-unplugged-panel-event-joystick"
    text = EXAMPLE.read_text(encoding="utf-8").replace("  path: null\n", f"  path: {missing}\n", 1)
    path.write_text(text, encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        payload = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/joysticks"))
        match = next(item for item in payload["choices"] if item["path"] == missing)
        assert match["available"] is False
        assert "unavailable" in match["label"]
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert mapping["joystick"]["path"] == missing
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert saved.joystick.path == missing
        listed = joystick_choices(missing)
        kept = next(item for item in listed if item["path"] == missing)
        assert kept["available"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_typed_event_path_alone_does_not_enable_panel_labels(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: ""
  path: /dev/input/event4
  pan: {code: 0, fine_code: 3, deadzone: 0.08, expo: 0.3}
  tilt: {code: 1, fine_code: 4, deadzone: 0.08, expo: 0.3}
  zoom: {code: 2, fine_code: 5, deadzone: 0.1, expo: 0.2}
cameras: []
buttons:
  - {name: one, code: 304, edge: press, action: ptz:home}
web:
  password: change-me-web
""",
        encoding="utf-8",
    )
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        payload = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/joysticks"))
        assert payload["panel"] is False
        state = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        assert state["joystick"]["panel"] is False
        assert state["joystick"]["labels"] == {}
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        mapping["joystick"]["name_contains"] = "Side Panel"
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        labeled = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/joysticks"))
        assert labeled["panel"] is True
        match = next(item for item in payload["choices"] if item["path"] == "/dev/input/event4")
        assert match["available"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_save_accepts_button_code_709(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        _page, _css, script = _page_assets(port)
        assert r"/^-?\d+$/" in script
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        mapping["buttons"][0]["code"] = "709"
        mapping["buttons"][0]["camera"] = "astra"
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert saved.buttons[0].code == 709
        reloaded = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert str(reloaded["buttons"][0]["code"]) == "709"
        yaml_text = path.read_text(encoding="utf-8")
        yaml_int = yaml_text.replace("code: '709'", "code: 709", 1)
        yaml_int = yaml_int.replace('code: "709"', "code: 709", 1)
        yaml_save = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=yaml_int.encode(),
            method="PUT",
        )
        with urllib.request.urlopen(yaml_save) as response:
            assert response.status == 204
        assert load_config(path).buttons[0].code == 709
        named = path.read_text(encoding="utf-8").replace("code: 709", "code: BTN_SOUTH", 1)
        yaml_named = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=named.encode(),
            method="PUT",
        )
        with urllib.request.urlopen(yaml_named) as response:
            assert response.status == 204
        assert load_config(path).buttons[0].code == 304
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_page_keeps_unknown_joystick_code_fields_and_unmapped_plain_codes(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        _page, _css, script = _page_assets(port)
        assert "if (!joystickPanel)" in script
        assert "return textInput(value, {dataset: {field: fieldName}});" in script
        assert "This code is not in the joystick map. Change it in advanced YAML." in script
        assert "codeFieldText" in script
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        mapping["joystick"]["pan"]["code"] = "ABS_X"
        mapping["joystick"]["pan"]["fine_code"] = 99
        mapping["buttons"][0]["code"] = 304
        mapping["buttons"][1]["code"] = 288
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert saved.joystick.pan.code == 0
        assert saved.joystick.pan.fine_code == 99
        assert saved.buttons[0].code == 304
        assert saved.buttons[1].code == 288
        reloaded = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert reloaded["joystick"]["pan"]["fine_code"] == 99
        assert reloaded["buttons"][1]["code"] == 288
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_page_includes_binding_reorder_and_delete(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        page, css, script = _page_assets(port)
        assert "Drag to reorder this binding" in script
        assert "Delete this binding" in script
        assert "placeDraggedBinding" in script
        assert "wireBindingDrag" in script
        assert "binding-ghost" in script
        assert "binding-ghost" in css
        assert "binding-placeholder" in script
        assert "binding-placeholder" in css
        assert "moveBindingPlaceholder" in script
        assert 'window.addEventListener("pointerup"' in script
        assert "The order is only for reading the form" in script
        assert 'href="/app.css"' in page
        assert 'src="/app.js"' in page
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_save_persists_reordered_and_deleted_bindings(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        original_names = [item["name"] for item in mapping["buttons"]]
        assert original_names[0] == "camera-astra"
        assert "camera-2" in original_names
        reordered = list(mapping["buttons"])
        moved = reordered.pop(0)
        reordered.append(moved)
        mapping["buttons"] = reordered
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        saved_names = [binding.name for binding in saved.buttons]
        assert saved_names[0] == original_names[1]
        assert saved_names[-1] == "camera-astra"
        assert live.get_config().buttons[-1].name == "camera-astra"
        reloaded = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert [item["name"] for item in reloaded["buttons"]] == saved_names
        yaml_text = path.read_text(encoding="utf-8")
        assert yaml_text.index("name: camera-2") < yaml_text.index("name: camera-astra")

        remaining = [item for item in reloaded["buttons"] if item["name"] != "camera-2"]
        reloaded["buttons"] = remaining
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(reloaded).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        after_delete = load_config(path)
        assert all(binding.name != "camera-2" for binding in after_delete.buttons)
        assert after_delete.buttons[-1].name == "camera-astra"
        assert live.get_config().buttons[-1].name == "camera-astra"
        deleted = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert all(item["name"] != "camera-2" for item in deleted["buttons"])
        assert "name: camera-2" not in path.read_text(encoding="utf-8")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_debug_page_serves_favicon(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert 'href="/favicon.ico"' in page
        assert 'href="/favicon.svg"' in page
        assert 'href="/favicon-32.png"' in page
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico") as response:
            icon = response.read()
            assert response.status == 200
            assert response.headers.get_content_type() == "image/x-icon"
        assert icon[:4] == b"\x00\x00\x01\x00"
        assert int.from_bytes(icon[4:6], "little") >= 2
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.svg") as response:
            svg = response.read()
            assert response.status == 200
            assert response.headers.get_content_type() == "image/svg+xml"
        assert b"<svg" in svg
        assert b"PTZ camera" in svg
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon-32.png") as response:
            png = response.read()
            assert response.status == 200
            assert response.headers.get_content_type() == "image/png"
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        assert png[16:24] == b"\x00\x00\x00 \x00\x00\x00 "
    finally:
        httpd.shutdown()
        httpd.server_close()


FORM_HELP_KEYS = (
    "section_config",
    "backup_config",
    "restore_config",
    "advanced",
    "yaml_editor",
    "save_form",
    "reload_form",
    "save_yaml",
    "reload_yaml",
    "section_joystick",
    "joy_name",
    "joy_path",
    "joy_repeat",
    "joy_fine_speed",
    "section_axes",
    "axis_pan",
    "axis_tilt",
    "axis_zoom",
    "axis_coarse",
    "axis_fine",
    "axis_invert",
    "axis_center",
    "axis_deadzone",
    "axis_expo",
    "section_serial",
    "serial_port",
    "serial_baud",
    "section_cameras",
    "default_camera",
    "camera_id",
    "camera_manufacturer",
    "camera_model",
    "camera_protocol",
    "camera_address",
    "camera_host",
    "camera_serial_port",
    "camera_udp_port",
    "camera_pan_speed",
    "camera_tilt_speed",
    "camera_zoom_speed",
    "camera_focus_speed",
    "section_station",
    "station_enabled",
    "station_id",
    "station_owner",
    "station_host",
    "station_port",
    "station_listen",
    "station_hold",
    "station_secret",
    "section_web",
    "web_enabled",
    "web_host",
    "web_port",
    "web_serial_limit",
    "web_password",
    "section_companion",
    "companion_timeout",
    "section_connections",
    "companion_connection_name",
    "companion_host",
    "companion_port",
    "companion_scheme",
    "companion_authorization",
    "companion_new_connection",
    "section_actions",
    "companion_action_name",
    "companion_action_connection",
    "companion_page",
    "companion_row",
    "companion_column",
    "companion_endpoint",
    "companion_new_action",
    "section_macros",
    "macro_name",
    "macro_delete",
    "macro_step_camera",
    "macro_step_action",
    "macro_step_preset",
    "macro_step_pulse",
    "macro_step_step",
    "macro_step_delete",
    "macro_add_step",
    "macro_add",
    "section_buttons",
    "button_drag",
    "button_delete",
    "button_name",
    "button_code",
    "button_edge",
    "button_kind",
    "button_ptz",
    "button_companion",
    "button_macro",
    "button_camera",
    "button_preset",
    "button_pulse",
    "button_step",
)
FORM_FIELD_HELP = (
    ('field("name contains", nameContains, "joy_name")', "joy_name"),
    ('field("joystick", path, "joy_path")', "joy_path"),
    ('field("repeat Hz", repeat, "joy_repeat")', "joy_repeat"),
    ('field("fine speed", fineSpeed, "joy_fine_speed")', "joy_fine_speed"),
    ('appendCodeField(box, "coarse code", code, "axis_coarse")', "axis_coarse"),
    ('appendCodeField(box, "fine code", fineCode, "axis_fine")', "axis_fine"),
    ('field("invert", invert, "axis_invert")', "axis_invert"),
    ('field("center", center, "axis_center")', "axis_center"),
    ('field("deadzone", deadzone, "axis_deadzone")', "axis_deadzone"),
    ('field("expo", expo, "axis_expo")', "axis_expo"),
    ('field("port", port, "serial_port")', "serial_port"),
    ('field("baud", baud, "serial_baud")', "serial_baud"),
    ('field("default camera", defaultCamera, "default_camera")', "default_camera"),
    ('field("id", id, "camera_id")', "camera_id"),
    ('field("manufacturer", manufacturer, "camera_manufacturer")', "camera_manufacturer"),
    ('field("model", model, "camera_model")', "camera_model"),
    ('field("protocol", protocol, "camera_protocol")', "camera_protocol"),
    ('field("address", address, "camera_address")', "camera_address"),
    ('field("host", host, "camera_host")', "camera_host"),
    ('serial ? "camera_serial_port" : "camera_udp_port"', "camera_serial_port"),
    ('field("pan speed max", pan, "camera_pan_speed")', "camera_pan_speed"),
    ('field("tilt speed max", tilt, "camera_tilt_speed")', "camera_tilt_speed"),
    ('field("zoom speed max", zoom, "camera_zoom_speed")', "camera_zoom_speed"),
    ('field("focus speed", focus, "camera_focus_speed")', "camera_focus_speed"),
    ('field("multi-station", stationOn, "station_enabled")', "station_enabled"),
    ('field("this Pi id", sid, "station_id")', "station_id"),
    ('field("serial owner", owner, "station_owner")', "station_owner"),
    ('field("serial host", host, "station_host")', "station_host"),
    ('field("serial UDP port", sport, "station_port")', "station_port"),
    ('field("listen host", listen, "station_listen")', "station_listen"),
    ('field("hold seconds", hold, "station_hold")', "station_hold"),
    ('field("station secret", stationSecret, "station_secret")', "station_secret"),
    ('field("enabled", webOn, "web_enabled")', "web_enabled"),
    ('field("host", webHost, "web_host")', "web_host"),
    ('field("port", webPort, "web_port")', "web_port"),
    ('field("serial commands shown", serialLimit, "web_serial_limit")', "web_serial_limit"),
    ('field("password", webPassword, "web_password")', "web_password"),
    ('field("timeout seconds", timeout, "companion_timeout")', "companion_timeout"),
    ('field("host", host, "companion_host")', "companion_host"),
    ('field("port", port, "companion_port")', "companion_port"),
    ('field("scheme", scheme, "companion_scheme")', "companion_scheme"),
    ('field("authorization", authorization, "companion_authorization")', "companion_authorization"),
    ('field("new connection", newConn, "companion_new_connection")', "companion_new_connection"),
    (
        'field("connection", connection, "companion_action_connection")',
        "companion_action_connection",
    ),
    ('field("page", page, "companion_page")', "companion_page"),
    ('field("row", row, "companion_row")', "companion_row"),
    ('field("column", column, "companion_column")', "companion_column"),
    ('field("endpoint", endpoint, "companion_endpoint")', "companion_endpoint"),
    ('field("new action", newAction, "companion_new_action")', "companion_new_action"),
    ('field("name", name, "button_name")', "button_name"),
    ('field("code", code, "button_code")', "button_code"),
    ('field("edge", edge, "button_edge")', "button_edge"),
    ('field("kind", kindSelect, "button_kind")', "button_kind"),
    ('field("PTZ action", ptzTarget, "button_ptz")', "button_ptz"),
    ('field("Companion action", companionTarget, "button_companion")', "button_companion"),
    ('field("macro", macroTarget, "button_macro")', "button_macro"),
    ('field("camera", camera, "button_camera")', "button_camera"),
    ('field("camera", camera, "macro_step_camera")', "macro_step_camera"),
    ('field("PTZ action", action, "macro_step_action")', "macro_step_action"),
    ('field("preset", preset, "macro_step_preset")', "macro_step_preset"),
    ('field("pulse ms", pulse, "macro_step_pulse")', "macro_step_pulse"),
    ('field("step", stepAmount, "macro_step_step")', "macro_step_step"),
    ('field("name", name, "macro_name")', "macro_name"),
    ('field("preset", preset, "button_preset")', "button_preset"),
    ('field("pulse ms", pulse, "button_pulse")', "button_pulse"),
    ('field("step", step, "button_step")', "button_step"),
)


def test_config_form_tooltips_cover_every_field_and_section(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        page, css, script = _page_assets(port)
        assert 'id="help-bubble"' in page
        assert 'role="tooltip"' in page
        assert 'data-help="section_config"' in page
        assert 'data-help="backup_config"' in page
        assert 'data-help="restore_config"' in page
        assert 'data-help="advanced"' in page
        assert 'data-help="yaml_editor"' in page
        assert 'data-help="save_form"' in page
        assert 'data-help="reload_form"' in page
        assert 'data-help="save_yaml"' in page
        assert 'data-help="reload_yaml"' in page
        assert "help-tip" in css
        assert "help-bubble" in css
        assert "position: fixed" in css
        assert "@media (max-width: 720px)" in css
        assert "wireHelpTips" in script
        assert "placeHelpBubble" in script
        assert 'event.key === "Escape"' in script
        assert "function field(label, input, helpKey)" in script
        for key in FORM_HELP_KEYS:
            assert f"{key}:" in script
            assert f'data-help="{key}"' in page or f'"{key}"' in script
        for snippet, key in FORM_FIELD_HELP:
            assert snippet in script
            assert f"{key}:" in script
        assert 'setLegend(joy, "Joystick", "section_joystick")' in script
        assert 'setLegend(serialBox, "Serial ports", "section_serial")' in script
        assert 'setLegend(cameras, "Cameras and outputs", "section_cameras")' in script
        assert 'setLegend(stationBox, "Station and serial owner", "section_station")' in script
        assert 'setLegend(webBox, "Web", "section_web")' in script
        assert 'setLegend(companionBox, "Companion", "section_companion")' in script
        assert 'setLegend(macrosBox, "Macros", "section_macros")' in script
        assert 'setLegend(buttonsBox, "Button bindings", "section_buttons")' in script
        assert 'helpButton("section_axes", "Axes")' in script
        assert 'pan: "axis_pan"' in script
        assert 'tilt: "axis_tilt"' in script
        assert 'zoom: "axis_zoom"' in script
        combined = page + css + script
        for needle in ("cdn.", "unpkg.com", "jsdelivr", "googleapis.com", "cdnjs."):
            assert needle not in combined
        assert "https://" not in combined
        assert "http://" not in combined
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_debug_page_serves_local_stylesheet_and_script_without_cdn(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        page, css, script = _page_assets(port)
        css_bytes, css_type = _get(port, "/app.css")
        js_bytes, js_type = _get(port, "/app.js")
        assert css_type == "text/css"
        assert js_type == "text/javascript"
        assert css_bytes.decode() == css
        assert js_bytes.decode() == script
        assert 'href="/app.css"' in page
        assert 'src="/app.js"' in page
        assert "window.PTZ_META" in page
        assert "app-header" in page
        assert "status-strip" in page
        assert "--amber:" in css
        assert "--teal:" in css
        assert "nav button.tab.active" in css
        assert "@media (max-width: 720px)" in css
        combined = page + css + script
        for needle in (
            "cdn.",
            "unpkg.com",
            "jsdelivr",
            "googleapis.com",
            "cdnjs.",
            "https://",
            "http://",
        ):
            assert needle not in combined
        assert "const META = window.PTZ_META;" in script
        assert "setInterval" not in script
        assert "async function poll()" not in script
        assert "window.setTimeout(poll, 250);" not in script
        assert 'fetch("/api/state")' not in script
        assert 'fetch("/api/serial")' not in script
        assert "new WebSocket" in script
        assert 'location.host + "/ws"' in script
        assert "function startLive()" in script
        assert "if (liveStarted) return;" in script
        assert "function showTab(name)" in script
        show_tab = script.split("function showTab(name)", 1)[1].split(
            "function serialPortChoices", 1
        )[0]
        assert "WebSocket" not in show_tab
        assert "startLive" not in show_tab
        assert "setTimeout" not in show_tab
        assert 'id="joystick-presence"' in page
        assert 'data-tab="config"' in page
        assert "Advanced: edit YAML" in page
        assert "Save config" in page
        assert "Backup configuration" in page
        assert "Restore configuration" in page
        assert 'id="yaml"' in page
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_form_save_writes_macros(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert mapping["macros"][0]["name"] == "scene-wide"
        mapping["macros"][0]["steps"].append(
            {"camera": "astra", "action": "ptz:home"}
        )
        mapping["macros"].append(
            {
                "name": "stage-left",
                "steps": [
                    {"camera": "cam2", "action": "ptz:preset_recall", "preset": 4},
                    {"camera": "astra", "action": "ptz:preset_recall", "preset": 2},
                ],
            }
        )
        mapping["buttons"].append(
            {"name": "stage-left", "code": None, "edge": "press", "action": "macro:stage-left"}
        )
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert [macro.name for macro in saved.macros] == ["scene-wide", "stage-left"]
        assert saved.macros[0].steps[-1].action == "ptz:home"
        assert saved.macros[1].steps[0].camera == "cam2"
        assert any(binding.action == "macro:stage-left" for binding in saved.buttons)
        bad = dict(mapping)
        bad["macros"] = [
            {"name": "broken", "steps": [{"camera": "missing", "action": "ptz:home"}]}
        ]
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(bad).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(request)
            raise AssertionError("unknown macro camera was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            assert "unknown camera" in exc.read().decode()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_state_and_serial_polls_are_not_logged(tmp_path, caplog):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        with caplog.at_level("INFO"):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read()
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial").read()
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config").read()
        assert "GET /api/state" not in caplog.text
        assert "GET /api/serial" not in caplog.text
        assert "GET /api/config" in caplog.text
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_state_and_serial_polls_do_not_scan_devices(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    live.serial_monitor.note_tx("/dev/ttyUSB0", bytes.fromhex("ff010000000001"))

    def boom(*_args, **_kwargs):
        raise AssertionError("poll scanned devices")

    monkeypatch.setattr("ptz_controller.joystick.list_joysticks", boom)
    monkeypatch.setattr("ptz_controller.joystick.joystick_choices", boom)
    monkeypatch.setattr("ptz_controller.web.joystick_choices", boom)
    monkeypatch.setattr("ptz_controller.serial_port.list_serial_ports", boom)
    monkeypatch.setattr("ptz_controller.serial_port.serial_port_choices", boom)
    monkeypatch.setattr("ptz_controller.web.serial_port_choices", boom)
    httpd, port = _serve(live)
    try:
        started = time.monotonic()
        for _ in range(25):
            state = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
            serial = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial"))
        elapsed = time.monotonic() - started
        assert state["joystick"]["panel"] is True
        assert state["joystick"]["present"] is False
        assert serial["events"]
        assert serial["events"][-1]["direction"] == "tx"
        assert elapsed < 1.0
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_state_uses_open_joystick_identity_without_scanning(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)

    def boom(*_args, **_kwargs):
        raise AssertionError("poll scanned devices")

    monkeypatch.setattr("ptz_controller.joystick.list_joysticks", boom)
    httpd, port = _serve(live)
    try:
        live.set_joystick(
            present=True,
            name="Microsoft X-Box pad",
            vendor=0x045E,
            product=0x028E,
        )
        other = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        assert other["joystick"]["present"] is True
        assert other["joystick"]["name"] == "Microsoft X-Box pad"
        assert other["joystick"]["panel"] is False
        assert other["joystick"]["labels"] == {}
        live.set_joystick(
            present=True,
            name="Mad Catz Saitek Side Panel Control Deck",
            vendor=0x0738,
            product=0x2218,
        )
        panel = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        assert panel["joystick"]["present"] is True
        assert panel["joystick"]["panel"] is True
        assert panel["joystick"]["labels"]["304"] == "Button 1"
        live.set_joystick(present=False)
        missing = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        assert missing["joystick"]["present"] is False
        assert missing["joystick"]["panel"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_slow_device_scan_does_not_delay_state_or_serial(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)

    def slow_scan(*_args, **_kwargs):
        time.sleep(0.4)
        return []

    monkeypatch.setattr("ptz_controller.joystick.list_joysticks", slow_scan)
    monkeypatch.setattr("ptz_controller.serial_port.list_serial_ports", slow_scan)
    httpd, port = _serve(live)
    try:
        started = time.perf_counter()
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read()
        state_s = time.perf_counter() - started
        started = time.perf_counter()
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial").read()
        serial_s = time.perf_counter() - started
        assert state_s < 0.2
        assert serial_s < 0.2
    finally:
        httpd.shutdown()
        httpd.server_close()

