import json
import threading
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
        assert 'id="config-form"' in page
        assert '"preset_save"' in page
        assert '"preset_actions": ["preset_clear", "preset_recall", "preset_store"]' in page
        assert '"pan_up"' in page
        assert '"step_actions"' in page
        assert '"zoom_down"' in page
        assert "coarse code" in script
        assert "fine code" in script
        assert "fine_code" in script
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
        reloaded = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        assert reloaded["station"]["id"] == "pi-2"
        assert loads_config_mapping(path.read_text(encoding="utf-8"))["web"]["port"] == 8081
        yaml_text = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config").read().decode()
        assert "deadzone: 0.12" in yaml_text
        assert "serial_owner: pi-1" in yaml_text
        assert "baud: 9600" in yaml_text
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
        assert "setInterval(tick, 250);" in script
        assert 'data-tab="config"' in page
        assert "Advanced: edit YAML" in page
        assert "Save config" in page
        assert 'id="yaml"' in page
    finally:
        httpd.shutdown()
        httpd.server_close()

