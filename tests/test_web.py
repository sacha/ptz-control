import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from ptz_controller.config import load_config
from ptz_controller.runtime import LiveState
from ptz_controller.web import _handler

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


def test_debug_page_saves_yaml_and_center(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    live.set_axes({"pan": 400, "tilt": None, "zoom": None}, {"pan": 0.0, "tilt": 0.0, "zoom": 0.0})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(live))
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.2), daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert "Calibrated" in page
        assert "Who owns the output" in page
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
